package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

const externalAgreementSQL = `COALESCE(convert_from(comparison.record_bytes,'UTF8')::jsonb->>'agreement','UNABLE_TO_EVALUATE')`

const externalProbabilitySQL = `(CASE WHEN jsonb_typeof(convert_from(comparison.record_bytes,'UTF8')::jsonb->'matchforge_probability')='number' THEN (convert_from(comparison.record_bytes,'UTF8')::jsonb->>'matchforge_probability')::double precision END)`

const externalNativeOnlySQL = `coalesce(raw_ep.provider_metadata->>'provenance','PROVIDER_NATIVE')<>'SCORELINE_DERIVED'`

// A contextual association counts prospectively only when it was made by the
// outcome-blind policy, or reviewed before kickoff.
const externalEligibleSQL = `(pf.identity_status='VERIFIED' AND (ep.effective_match_status='MATCHED'
        OR (ep.effective_match_status='CONTEXTUAL'
            AND (context.basis='POLICY' OR context.decided_at<pf.kickoff_at)
            AND context.evidence->>'historical_recovery' IS DISTINCT FROM 'true'))
    AND ep.date_status IN ('VERIFIED','NOT_APPLICABLE') AND NOT ep.source_revision_conflict
    AND ep.collected_at<pf.kickoff_at AND ep.revision_started_at<pf.kickoff_at
    AND ep.last_observed_at<=statement_timestamp()
    AND (binding.evidence->>'method' IS DISTINCT FROM 'REVIEWED_VERIFIED_PROVIDER_ID'
         OR binding.decided_at<pf.kickoff_at))`

// A retained result belongs to the fixture that qualified it. An unresolved
// association can serve a result qualified by independent native evidence.
// A later canonical binding can use the result for the same native match.
const externalResultFixtureSQL = `(result.settlement_state='PENDING' OR
    CASE
        WHEN ep.effective_fixture_id IS NULL THEN
            ep.effective_match_status='UNMATCHED'
            AND result.evidence->>'fixture_association'='VERIFIED_PROVIDER_ONLY'
        WHEN result.evidence->>'result_fixture_id' IS NULL
          AND result.evidence->>'context_match_id' IS NULL
          AND result.evidence->>'binding_id' IS NULL
          AND result.evidence->>'native_match_id' IS NOT NULL THEN EXISTS (
            SELECT 1 FROM football.match_provider_mappings mapping
            JOIN football.providers provider ON provider.id=mapping.provider_id
            WHERE mapping.id=binding.mapping_id AND mapping.match_id=ep.effective_fixture_id
              AND mapping.mapping_confidence=1 AND provider.code=result.provider_code
              AND mapping.provider_match_id=result.evidence->>'native_match_id'
        )
        ELSE football.external_settlement_accepted_fixture(
            ep.prediction_id,result.evidence,result.settled_at,ep.fixture_id
        )=ep.effective_fixture_id::text
    END)`

// OFFSET 0 keeps the source subquery from being flattened into the report scan:
// the comparison source is computed once per prediction and its fingerprint is an
// index key, instead of being recomputed for every stored report row (V3 R12).
const externalComparisonFromSQL = `
    CROSS JOIN LATERAL (
        SELECT value,encode(sha256(convert_to(value::text,'UTF8')),'hex') AS fingerprint
        FROM (SELECT football.public_comparison_source(ep.prediction_id) AS value OFFSET 0) computed
    ) source
    LEFT JOIN LATERAL (
        SELECT r.record_bytes,r.record_sha256 FROM football.product_read_reports r
        WHERE r.report_kind='COMPARISON' AND r.scope_id=ep.prediction_id AND r.horizon='LATEST'
          AND r.source_fingerprint=source.fingerprint
        ORDER BY r.source_observed_at DESC,r.registered_at DESC,r.input_sha256 LIMIT 1
    ) comparison ON true
    LEFT JOIN football.product_report_refresh_work report_work
      ON report_work.report_kind='COMPARISON' AND report_work.scope_id=ep.prediction_id
      AND report_work.horizon='LATEST'
`

// OFFSET 0 reads each prediction's result by key. Joined directly, the view is
// computed for every stored result revision first.
const externalResultFromSQL = `
    LEFT JOIN LATERAL (
        SELECT * FROM football.external_prediction_current_results current_result
        WHERE current_result.prediction_id=ep.prediction_id OFFSET 0
    ) result ON true`

const externalCandidateProjectionFromSQL = `
    LEFT JOIN LATERAL (
        SELECT count(*) AS candidate_count,jsonb_agg(candidate ORDER BY first_ordinal) AS candidates
        FROM (
            SELECT DISTINCT ON (effective.id) candidate,
                min(ordinal) OVER (PARTITION BY effective.id) AS first_ordinal
            FROM jsonb_array_elements(
                CASE WHEN jsonb_typeof(context.evidence->'candidates')='array'
                     THEN context.evidence->'candidates' ELSE '[]'::jsonb END
            ) WITH ORDINALITY retained(candidate,ordinal)
            CROSS JOIN LATERAL (
                SELECT coalesce(nullif(candidate->>'effective_fixture_id',''),
                                candidate->>'fixture_id') AS id
            ) effective
            ORDER BY effective.id,(candidate->>'fixture_id'=effective.id) DESC NULLS LAST,ordinal
        ) distinct_candidates
    ) candidate_projection ON jsonb_typeof(context.evidence->'candidates')='array'`

const externalPredictionLightFromSQL = `
    FROM football.external_prediction_current ep
    JOIN football.external_prediction_sources eps ON eps.source_code=ep.source_code
    LEFT JOIN football.external_predictions raw_ep ON raw_ep.prediction_id=ep.prediction_id
    LEFT JOIN football.external_prediction_bindings binding ON binding.binding_id=ep.binding_id
    LEFT JOIN football.external_prediction_context_current context
      ON context.prediction_id=ep.prediction_id AND ep.effective_match_status<>'MATCHED'
    LEFT JOIN football.product_fixtures pf ON pf.fixture_id=ep.effective_fixture_id
    LEFT JOIN football.product_competitions pc ON pc.competition_id=pf.competition_id
    LEFT JOIN football.product_teams home ON home.team_id=pf.home_team_id
    LEFT JOIN football.product_teams away ON away.team_id=pf.away_team_id
    WHERE true`

const externalPredictionFromSQL = `
    FROM football.external_prediction_current ep
    JOIN football.external_prediction_sources eps ON eps.source_code=ep.source_code
    LEFT JOIN football.external_predictions raw_ep ON raw_ep.prediction_id=ep.prediction_id
    LEFT JOIN football.external_prediction_bindings binding ON binding.binding_id=ep.binding_id
    LEFT JOIN football.external_prediction_context_current context
      ON context.prediction_id=ep.prediction_id AND ep.effective_match_status<>'MATCHED'
    ` + externalCandidateProjectionFromSQL + `
    LEFT JOIN football.product_fixtures pf ON pf.fixture_id=ep.effective_fixture_id
    LEFT JOIN football.product_competitions pc ON pc.competition_id=pf.competition_id
    LEFT JOIN football.product_teams home ON home.team_id=pf.home_team_id
    LEFT JOIN football.product_teams away ON away.team_id=pf.away_team_id
    LEFT JOIN football.external_prediction_refresh_work validation ON validation.prediction_id=ep.prediction_id
    ` + externalComparisonFromSQL + externalResultFromSQL + `
    ` + rivalryJoin + `
    WHERE true`

// Only predictions that can share the row's fixture are compared, so the cost does
// not grow with the source's history.
const externalFixturePeersSQL = `ANY(ARRAY(SELECT football.external_fixture_prediction_ids(ep.effective_fixture_id)))`

const externalArchiveRevisionConflictSQL = `(ep.effective_fixture_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM football.external_prediction_effective other
        WHERE other.prediction_id=` + externalFixturePeersSQL + `
          AND other.source_code=ep.source_code
          AND other.effective_fixture_id=ep.effective_fixture_id
          AND other.market=ep.market
          AND football.external_market_slot(other.market,other.selection)=football.external_market_slot(ep.market,ep.selection)
          AND other.last_observed_at=ep.last_observed_at
          AND other.selection<>ep.selection
    ) AND NOT EXISTS (
        SELECT 1 FROM football.external_prediction_effective newer
        WHERE newer.prediction_id=` + externalFixturePeersSQL + `
          AND newer.source_code=ep.source_code
          AND newer.effective_fixture_id=ep.effective_fixture_id
          AND newer.market=ep.market
          AND football.external_market_slot(newer.market,newer.selection)=football.external_market_slot(ep.market,ep.selection)
          AND (newer.last_observed_at,newer.prediction_id)>(ep.last_observed_at,ep.prediction_id)
    ))`

const externalAssociationColumns = `CASE WHEN ep.effective_match_status='MATCHED' THEN 'VERIFIED'
            WHEN ep.effective_match_status='AMBIGUOUS' AND context.classification IS NULL THEN 'NEEDS_REVIEW'
            ELSE COALESCE(context.classification,'UNMATCHED') END,
        CASE WHEN ep.effective_match_status='MATCHED' THEN 'VERIFIED_PROVIDER_ID'
            WHEN ep.effective_match_status='AMBIGUOUS' AND context.reason IS NULL THEN 'SOURCE_EVIDENCE_CONFLICT'
            ELSE COALESCE(context.reason,'NOT_EVALUATED') END,
        context.basis,context.policy_version,context.decided_at,
        COALESCE(candidate_projection.candidate_count,cardinality(context.candidate_fixture_ids),0),
        CASE WHEN context.classification IN ('UNMATCHED','NEEDS_REVIEW')
             THEN candidate_projection.candidates END,
        COALESCE(validation.generation>validation.completed_generation,false),
        home.name,away.name,pc.name,
        COALESCE(result.evidence->>'fixture_association' IN
            ('VERIFIED_CANONICAL','VERIFIED_PROVIDER_ONLY','CONTEXTUAL_MATCH'),false),
        result.evidence->>'blocker',result.evidence->>'evaluation',
        result.result_revision_id::text,result.settled_at,
        CASE WHEN result.settlement_state IN ('WON','LOST','VOID') THEN coalesce(
            validation.verification_reason,
            CASE WHEN validation.failure_count>0 THEN 'VERIFICATION_RETRY_PENDING' END,
            CASE WHEN (` + externalResultFixtureSQL + `) IS NOT TRUE THEN 'SETTLEMENT_FIXTURE_CHANGED' END
        ) END`

const (
	externalCurrentFromSQL = "FROM football.external_prediction_current ep"
	externalArchiveFromSQL = "FROM football.external_prediction_effective ep"
)

func externalScopedFromSQL(scope string) string {
	return "FROM football.external_prediction_current_scoped(" + scope + ") ep"
}

// externalCurrentScope selects the predictions a fixture or date filter can match,
// so only those are ranked. Without either filter it returns "" and the read covers
// every prediction.
func externalCurrentScope(filters ExternalPredictionFilters, args *[]any) string {
	if canonicalIDPattern.MatchString(filters.FixtureID) {
		*args = append(*args, filters.FixtureID)
		return fmt.Sprintf("ARRAY(SELECT football.external_fixture_prediction_ids($%d::uuid))", len(*args))
	}
	dateScope := ""
	correctedScope := ""
	for _, bound := range []struct {
		operator string
		day      time.Time
	}{{"=", filters.Date}, {">=", filters.DateFrom}, {"<=", filters.DateTo}} {
		if !bound.day.IsZero() {
			*args = append(*args, bound.day)
			dateScope += fmt.Sprintf(" AND dated.prediction_date%s$%d::date", bound.operator, len(*args))
			correctedScope += fmt.Sprintf(" AND dc.corrected_prediction_date%s$%d::date", bound.operator, len(*args))
		}
	}
	if dateScope == "" {
		return ""
	}
	// Revisions are ranked per source, so other sources cannot change the result.
	sourceScope := ""
	if filters.Source != "" {
		*args = append(*args, filters.Source)
		sourceScope += fmt.Sprintf(" AND dated.source_code=$%d", len(*args))
	}
	if len(filters.ExcludeSources) > 0 {
		*args = append(*args, filters.ExcludeSources)
		sourceScope += fmt.Sprintf(" AND NOT (dated.source_code=ANY($%d::text[]))", len(*args))
	}
	return "ARRAY(SELECT dated.prediction_id FROM football.external_predictions dated WHERE true" + dateScope + sourceScope +
		" UNION SELECT dc.prediction_id FROM football.external_prediction_date_corrections dc JOIN football.external_predictions dated ON dated.prediction_id=dc.prediction_id WHERE true" + correctedScope + sourceScope + ")"
}

func filteredExternalPredictions(filters ExternalPredictionFilters) (string, []any) {
	return buildFilteredExternalPredictions(externalPredictionFromSQL, filters, true)
}

// filteredExternalPredictionsLight omits candidate_projection, and reads the rivalry,
// comparison and result only when a filter needs them.
func filteredExternalPredictionsLight(filters ExternalPredictionFilters) (string, []any) {
	base := externalPredictionLightFromSQL
	if filters.Settlement != "" {
		base = strings.Replace(base, "    WHERE true", externalResultFromSQL+"\n    WHERE true", 1)
	}
	if filters.Agreement != "" || filters.MinProbability != nil {
		base = strings.Replace(base, "    WHERE true", externalComparisonFromSQL+"    WHERE true", 1)
	}
	if filters.Rivalry != "" {
		base = strings.Replace(base, "    WHERE true", rivalryJoin+"\n    WHERE true", 1)
	}
	return buildFilteredExternalPredictions(base, filters, false)
}

// filteredExternalPredictionsComparison includes comparison laterals for
// consensus and aggregate queries, while omitting unused candidate_projection
// and (unless filtering by rivalry) rivalryJoin.
func filteredExternalPredictionsComparison(filters ExternalPredictionFilters) (string, []any) {
	base := strings.Replace(externalPredictionLightFromSQL, "    WHERE true", externalComparisonFromSQL+externalResultFromSQL+"\n    WHERE true", 1)
	if filters.Rivalry != "" {
		base = strings.Replace(base, "    WHERE true", rivalryJoin+"\n    WHERE true", 1)
	}
	return buildFilteredExternalPredictions(base, filters, false)
}

func buildFilteredExternalPredictions(base string, filters ExternalPredictionFilters, _ bool) (string, []any) {
	query, args := base, []any{}
	if filters.Archive {
		query = strings.Replace(query, externalCurrentFromSQL, externalArchiveFromSQL, 1)
	} else if scope := externalCurrentScope(filters, &args); scope != "" {
		query = strings.Replace(query, externalCurrentFromSQL, externalScopedFromSQL(scope), 1)
	}
	if filters.PublicRegistry {
		query += ` AND NOT EXISTS (
			SELECT 1 FROM football.external_source_settings settings
			WHERE settings.source_code=eps.source_code AND settings.engine='DECLARATIVE'
			AND NOT eps.public_predictions)`
	}
	if !filters.Date.IsZero() {
		args = append(args, filters.Date)
		query += fmt.Sprintf(" AND ep.prediction_date=$%d", len(args))
	}
	query = addPredictionDateRange(query, &args, filters)
	for _, filter := range []struct{ column, value string }{
		{"ep.source_code", filters.Source}, {"pc.continent", filters.Continent},
		{"COALESCE(pc.geographic_scope,pc.country)", filters.Country},
		{"ep.competition_text", filters.Competition}, {"ep.market", filters.Market},
		{"ep.effective_fixture_id::text", filters.FixtureID}, {externalAgreementSQL, filters.Agreement},
		{"COALESCE(result.settlement_state,'PENDING')", filters.Settlement},
	} {
		query = addFilter(query, &args, filter.column, filter.value)
	}
	if len(filters.ExcludeSources) > 0 {
		args = append(args, filters.ExcludeSources)
		query += fmt.Sprintf(" AND NOT (ep.source_code=ANY($%d::text[]))", len(args))
	}
	// externalFilters has already validated the value.
	if filters.MinProbability != nil {
		args = append(args, *filters.MinProbability)
		query += fmt.Sprintf(" AND %s>=$%d", externalProbabilitySQL, len(args))
	}
	rivalryFilter, _ := rivalryFilterSQL(filters.Rivalry)
	query += rivalryFilter
	if filters.Search != "" {
		args = append(args, filters.Search)
		query += fmt.Sprintf(" AND strpos(lower(concat_ws(' ',ep.home_team_text,ep.away_team_text,ep.competition_text,eps.name,ep.selection)),lower($%d))>0", len(args))
	}
	return query, args
}

// Cardinality and snapshot time do not need report bytes unless the agreement
// or min_probability filter makes the stored comparison part of the selected population.
func externalPredictionCountScope(query string, filters ExternalPredictionFilters) string {
	if filters.Agreement != "" || filters.MinProbability != nil {
		return query
	}
	return strings.Replace(query, externalComparisonFromSQL, "", 1)
}

func externalPagination(total, page, size int) Pagination {
	if page < 1 {
		page = 1
	}
	if size != 20 && size != 50 && size != 100 {
		size = 20
	}
	pages := total / size
	if total%size != 0 {
		pages++
	}
	if pages == 0 {
		page = 1
	} else if page > pages {
		page = pages
	}
	return Pagination{Page: page, PageSize: size, TotalItems: total, TotalPages: pages}
}

func (store *PostgresProductStore) ExternalPredictions(ctx context.Context, filters ExternalPredictionFilters) (ExternalPredictionPage, error) {
	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		return ExternalPredictionPage{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	if filters.Archive {
		return readExternalArchive(ctx, tx, filters)
	}
	lightQuery, args := filteredExternalPredictionsLight(filters)
	var total int
	if err := tx.QueryRow(ctx, "SELECT count(*)"+lightQuery, args...).Scan(&total); err != nil {
		return ExternalPredictionPage{}, err
	}
	pagination := externalPagination(total, filters.Page, filters.PageSize)
	items, err := externalPredictionRows(ctx, tx, lightQuery, args, &pagination, 0, false)
	if err != nil {
		return ExternalPredictionPage{}, err
	}
	consensusQuery, consensusArgs := filteredExternalPredictionsComparison(filters)
	consensus, err := externalConsensus(ctx, tx, consensusQuery, consensusArgs)
	if err != nil {
		return ExternalPredictionPage{}, err
	}
	return ExternalPredictionPage{Predictions: items, Pagination: pagination, Consensus: consensus}, tx.Commit(ctx)
}

func readExternalArchive(ctx context.Context, tx pgx.Tx, filters ExternalPredictionFilters) (ExternalPredictionPage, error) {
	if filters.Chunk != nil {
		return readExternalArchiveChunk(ctx, tx, filters)
	}
	query, args := filteredExternalPredictions(filters)
	items, err := externalPredictionRows(ctx, tx, query, args, nil, 0, true)
	if err != nil {
		return ExternalPredictionPage{}, err
	}
	filters.Archive = false
	query, args = filteredExternalPredictionsComparison(filters)
	consensus, err := externalConsensus(ctx, tx, query, args)
	if err != nil {
		return ExternalPredictionPage{}, err
	}
	return ExternalPredictionPage{Predictions: items, Consensus: consensus}, tx.Commit(ctx)
}

// externalPredictionRows reads rows in archive order: one page, or with page nil
// archive rows bounded by limit when it is positive.
func externalPredictionRows(ctx context.Context, tx pgx.Tx, query string, args []any, page *Pagination, limit int, archive bool) ([]ExternalPrediction, error) {
	columns := `SELECT ep.prediction_id::text,eps.name,ep.source_page,ep.prediction_date::text,
        ep.original_date_text,ep.collected_at,ep.effective_fixture_id::text,pf.kickoff_at,
        ep.competition_text,ep.home_team_text,ep.away_team_text,ep.market,ep.selection,
        ep.effective_match_status,comparison.record_bytes,comparison.record_sha256,
        source.value->>'forecast_id',COALESCE(result.settlement_state,'PENDING'),
        result.home_score,result.away_score,result.score_basis,result.provider_code,
        result.provider_updated_at,report_work.last_error,source.value->>'unavailable_reason',ep.source_code,pf.identity_status,
        result.evidence->>'fixture_association',
        ep.date_status,` + externalAssociationColumns + `,`
	columns += rivalryColumns + ","
	if page == nil && archive {
		columns += externalArchiveRevisionConflictSQL
	} else {
		columns += "ep.source_revision_conflict"
	}
	columns += ",raw_ep.source_odds::double precision,raw_ep.source_bookmaker,raw_ep.source_published_at,raw_ep.provider_metadata"
	bound := ""
	var boundArgs []any
	switch {
	case page != nil:
		bound, boundArgs = " LIMIT $%d OFFSET $%d", []any{page.PageSize, (page.Page - 1) * page.PageSize}
	case limit > 0:
		bound, boundArgs = " LIMIT $%d", []any{limit}
	}
	if bound != "" {
		// Choose the bounded rows first without the per-row comparison/rivalry/candidate laterals,
		// then read the expensive columns for those bounded rows only (V3 R12).
		ids, err := externalBoundedIDs(ctx, tx, query, args, bound, boundArgs)
		if err != nil {
			return nil, err
		}
		if len(ids) == 0 {
			return []ExternalPrediction{}, nil
		}
		projQuery := externalPredictionFromSQL
		if archive {
			projQuery = strings.Replace(projQuery, externalCurrentFromSQL, externalArchiveFromSQL, 1)
		} else {
			projQuery = strings.Replace(projQuery, externalCurrentFromSQL, externalScopedFromSQL("$1::uuid[]"), 1)
		}
		query = projQuery + " AND ep.prediction_id=ANY($1::uuid[])"
		args = []any{ids}
	}
	query += externalRowOrder
	rows, err := tx.Query(ctx, columns+query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return pgx.CollectRows(rows, scanExternalPrediction)
}

const externalRowOrder = " ORDER BY ep.prediction_date DESC,ep.collected_at DESC,ep.prediction_id DESC"

// externalBoundedIDs returns the prediction IDs of one bounded slice in row order.
// The comparison laterals are dropped unless a filter reads the stored comparison.
func externalBoundedIDs(ctx context.Context, tx pgx.Tx, query string, args []any, bound string, boundArgs []any) ([]string, error) {
	scope := strings.Replace(query, externalComparisonFromSQL, "", 1)
	if strings.Contains(scope, "comparison.") || strings.Contains(scope, "source.value") {
		scope = query
	}
	args = append(append([]any{}, args...), boundArgs...)
	placeholders := make([]any, len(boundArgs))
	for index := range boundArgs {
		placeholders[index] = len(args) - len(boundArgs) + index + 1
	}
	statement := "SELECT ep.prediction_id::text" + scope + externalRowOrder + fmt.Sprintf(bound, placeholders...)
	rows, err := tx.Query(ctx, statement, args...)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, pgx.RowTo[string])
}

func scanExternalPrediction(row pgx.CollectableRow) (ExternalPrediction, error) {
	var item ExternalPrediction
	var comparison []byte
	var digest, forecastID, comparisonError *string
	var rivalry rivalryRow
	if err := row.Scan(&item.ID, &item.Source, &item.SourcePage, &item.PredictionDate,
		&item.OriginalDateText, &item.CollectedAt, &item.FixtureID, &item.KickoffAt,
		&item.Competition, &item.HomeTeam, &item.AwayTeam, &item.Market, &item.Selection,
		&item.MatchStatus, &comparison, &digest, &forecastID, &item.SettlementState,
		&item.ActualHomeScore, &item.ActualAwayScore, &item.ResultScoreBasis, &item.ResultProvider,
		&item.ResultUpdatedAt, &comparisonError, &item.ComparisonReason, &item.SourceCode, &item.FixtureIdentityStatus,
		&item.FixtureAssociation, &item.SourceDateStatus, &item.Association.Classification,
		&item.Association.Reason, &item.Association.Basis, &item.Association.PolicyVersion,
		&item.Association.DecidedAt, &item.Association.CandidateCount, &item.Association.Candidates,
		&item.Association.RefreshPending, &item.Association.FixtureHomeTeam,
		&item.Association.FixtureAwayTeam, &item.Association.FixtureCompetition,
		&item.Association.SettlementEligible, &item.Association.SettlementBlocker,
		&item.Association.Evaluation, &item.SettlementRevisionID, &item.SettlementRecordedAt,
		&item.SettlementVerificationReason, &rivalry.ID, &rivalry.Name, &rivalry.Kind, &rivalry.Types,
		&rivalry.Summary, &item.SourceRevisionConflict,
		&item.SourceOdds, &item.SourceBookmaker, &item.SourcePublishedAt, &item.ProviderMetadata); err != nil {
		return item, err
	}
	item.Rivalry = rivalry.value()
	if err := attachComparison(&item, forecastID, comparison, digest); err != nil {
		return item, err
	}
	if item.ComparisonStatus == "PENDING" {
		reason := "COMPARISON_QUEUED"
		if comparisonError != nil {
			item.ComparisonStatus = "FAILED"
			reason = "COMPARISON_RETRY_PENDING"
		}
		item.ComparisonReason = &reason
	}
	if item.ComparisonStatus == "UNSUPPORTED" {
		reason := "MARKET_PROBABILITY_UNAVAILABLE"
		item.ComparisonReason = &reason
	}
	if item.SourceDateStatus == "MISMATCH" || item.SourceDateStatus == "UNKNOWN" {
		item.ComparisonStatus = "QUARANTINED"
	}
	return item, nil
}

const (
	externalConsensusTimeout = 5 * time.Second
	queryCanceledCode        = "57014"
)

// readOptionalConsensus reads the consensus without letting it delay or fail the
// prediction rows: past its time limit it reports false instead of an error.
func readOptionalConsensus(ctx context.Context, tx pgx.Tx, filters ExternalPredictionFilters, limit time.Duration) ([]ExternalConsensus, bool, error) {
	savepoint, err := tx.Begin(ctx)
	if err != nil {
		return nil, false, err
	}
	defer func() { _ = savepoint.Rollback(ctx) }()
	if _, err = savepoint.Exec(ctx, fmt.Sprintf("SET LOCAL statement_timeout=%d", limit.Milliseconds())); err != nil {
		return nil, false, err
	}
	query, args := filteredExternalPredictionsComparison(filters)
	consensus, err := externalConsensus(ctx, savepoint, query, args)
	var databaseError *pgconn.PgError
	if errors.As(err, &databaseError) && databaseError.Code == queryCanceledCode && ctx.Err() == nil {
		return []ExternalConsensus{}, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	return consensus, true, savepoint.Commit(ctx)
}

func externalConsensus(ctx context.Context, tx pgx.Tx, query string, args []any) ([]ExternalConsensus, error) {
	votes := `WITH selections AS (SELECT ep.effective_fixture_id AS fixture_id,ep.market,
        football.external_market_slot(ep.market,ep.selection) AS line,
        ep.selection,ep.source_code,pf.kickoff_at,home.name||' vs '||away.name AS fixture,
        ` + externalAgreementSQL + ` AS agreement ` + query + `
        AND ` + externalEligibleSQL + ` AND eps.public_predictions
        AND ep.effective_fixture_id IS NOT NULL AND ep.market<>'UNMAPPED'
        AND ` + externalNativeOnlySQL + `
    ), source_picks AS (
        SELECT fixture_id,market,line,source_code,min(selection) AS selection,
            count(DISTINCT selection) AS picks,
            min(kickoff_at) AS kickoff,min(fixture) AS fixture,
            CASE WHEN count(DISTINCT agreement) FILTER (WHERE agreement<>'UNABLE_TO_EVALUATE')=1
                 THEN min(agreement) FILTER (WHERE agreement<>'UNABLE_TO_EVALUATE') END AS agreement
        FROM selections GROUP BY fixture_id,market,line,source_code
    ), source_votes AS (
        SELECT * FROM source_picks WHERE picks=1
    ), conflicts AS (
        -- Sources that published contradictory picks do not vote; they are counted, not hidden.
        SELECT fixture_id,market,line,count(*) AS conflicting FROM source_picks WHERE picks>1
        GROUP BY fixture_id,market,line
    ), counts AS (
        SELECT fixture_id,market,line,selection,count(*) AS votes,
            min(kickoff) AS kickoff,min(fixture) AS fixture,
            CASE WHEN count(DISTINCT agreement)=1 THEN min(agreement)
                 ELSE 'UNABLE_TO_EVALUATE' END AS agreement
        FROM source_votes GROUP BY fixture_id,market,line,selection
    ), totals AS (
        SELECT *,sum(votes) OVER(PARTITION BY fixture_id,market,line) AS total FROM counts
    )
    SELECT fixture_id::text||':'||market||CASE WHEN line='' THEN '' ELSE ':'||line END,
        fixture,market,kickoff,selection,votes,total,agreement,coalesce(conflicts.conflicting,0)
    FROM totals LEFT JOIN conflicts USING (fixture_id,market,line)
    WHERE votes>=2 AND votes*2>total ORDER BY votes DESC,fixture_id,market,line`

	// Display labels are metadata joined by verified IDs; never grouping keys.
	rows, err := tx.Query(ctx, votes, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (ExternalConsensus, error) {
		var item ExternalConsensus
		err := row.Scan(&item.ID, &item.Fixture, &item.Market, &item.Kickoff, &item.Selection, &item.Count, &item.Total, &item.Agreement, &item.Conflicting)
		return item, err
	})
}

func (store *PostgresProductStore) ExternalPredictionSources(ctx context.Context, filters ExternalPredictionFilters) ([]ExternalPredictionSource, error) {
	return store.readExternalSourceMetrics(ctx, store.pool, filters, nil)
}

// externalSourceAggregate is one source's selection counts and rates over all of
// its predictions in the filtered population.
type externalSourceAggregate struct {
	Tracked       int      `json:"tracked"`
	Settled       int      `json:"settled"`
	Correct       int      `json:"correct"`
	HitRate       *float64 `json:"hit_rate"`
	AgreementRate *float64 `json:"agreement_rate"`
	Prospective   int      `json:"prospective"`
	Retrospective int      `json:"retrospective"`
}

// sourceAggregateCache returns the cached aggregates for key, or computes them.
type sourceAggregateCache func(ctx context.Context, key []string,
	compute func(context.Context) (json.RawMessage, error)) (json.RawMessage, error)

// readExternalSourceMetrics reads each source's attributes and latest collection
// in the caller's snapshot and attaches its aggregates. The aggregates scan every
// prediction and compute its current comparison (about 5 s on the operating
// database, V3 R12), so a store with a cache reads them from it: they are
// refreshed in the background and at most a few minutes old.
func (store *PostgresProductStore) readExternalSourceMetrics(ctx context.Context, reader externalSourceReader, filters ExternalPredictionFilters, codes []string) ([]ExternalPredictionSource, error) {
	var aggregates map[string]externalSourceAggregate
	var err error
	if store.aggregates == nil {
		aggregates, err = readExternalSourceAggregates(ctx, reader, filters, codes)
	} else {
		aggregates, err = store.cachedExternalSourceAggregates(ctx, filters, codes)
	}
	if err != nil {
		return nil, err
	}
	sources, err := readExternalSourceRows(ctx, reader, filters, codes)
	for index := range sources {
		aggregate := aggregates[sources[index].Code]
		item := &sources[index]
		item.TrackedSelections, item.SettledSelections, item.CorrectSelections = aggregate.Tracked, aggregate.Settled, aggregate.Correct
		item.SettledHitRate, item.AgreementRate = aggregate.HitRate, aggregate.AgreementRate
		item.ProspectiveSelections, item.RetrospectiveSelections = aggregate.Prospective, aggregate.Retrospective
	}
	return sources, err
}

func (store *PostgresProductStore) cachedExternalSourceAggregates(ctx context.Context, filters ExternalPredictionFilters, codes []string) (map[string]externalSourceAggregate, error) {
	// Paging selects the codes; it does not change any source's aggregates.
	filters.Page, filters.PageSize = 0, 0
	scope, err := json.Marshal(struct {
		Filters ExternalPredictionFilters
		Codes   []string
	}{filters, codes})
	if err != nil {
		return nil, err
	}
	raw, err := store.aggregates(ctx, []string{string(scope)}, func(computeCtx context.Context) (json.RawMessage, error) {
		tx, err := store.pool.BeginTx(computeCtx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
		if err != nil {
			return nil, err
		}
		defer func() { _ = tx.Rollback(computeCtx) }()
		aggregates, err := readExternalSourceAggregates(computeCtx, tx, filters, codes)
		if err != nil {
			return nil, err
		}
		return json.Marshal(aggregates)
	})
	if err != nil {
		return nil, err
	}
	var aggregates map[string]externalSourceAggregate
	return aggregates, json.Unmarshal(raw, &aggregates)
}

func readExternalSourceCounts(ctx context.Context, reader externalSourceReader, filters ExternalPredictionFilters) (map[string]int, error) {
	filters.Archive = true
	query, args := filteredExternalPredictionsLight(filters)
	rows, err := reader.Query(ctx, "SELECT ep.source_code,count(*)::int"+query+" GROUP BY ep.source_code", args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	counts := map[string]int{}
	for rows.Next() {
		var code string
		var total int
		if err := rows.Scan(&code, &total); err != nil {
			return nil, err
		}
		counts[code] = total
	}
	return counts, rows.Err()
}

func readExternalSourceSummaries(ctx context.Context, reader externalSourceReader, filters ExternalPredictionFilters) ([]ExternalSourceSummary, error) {
	counts, err := readExternalSourceCounts(ctx, reader, filters)
	if err != nil {
		return nil, err
	}

	sourceArgs := []any{}
	statement := `SELECT source.source_code,source.name
		FROM football.external_prediction_sources source WHERE true`
	if filters.Source != "" {
		statement = addFilter(statement, &sourceArgs, "source.source_code", filters.Source)
	}
	if len(filters.ExcludeSources) > 0 {
		sourceArgs = append(sourceArgs, filters.ExcludeSources)
		statement += fmt.Sprintf(" AND NOT (source.source_code=ANY($%d::text[]))", len(sourceArgs))
	}
	if filters.PublicRegistry {
		statement += ` AND NOT EXISTS (
			SELECT 1 FROM football.external_source_settings settings
			WHERE settings.source_code=source.source_code AND settings.engine='DECLARATIVE'
			AND NOT source.public_predictions)`
	}
	statement += " ORDER BY source.name,source.source_code"
	rows, err := reader.Query(ctx, statement, sourceArgs...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	summaries := []ExternalSourceSummary{}
	for rows.Next() {
		var item ExternalSourceSummary
		if err := rows.Scan(&item.Code, &item.Name); err != nil {
			return nil, err
		}
		item.TrackedSelections = counts[item.Code]
		summaries = append(summaries, item)
	}
	return summaries, rows.Err()
}

func readExternalSourceAggregates(ctx context.Context, reader externalSourceReader, filters ExternalPredictionFilters, codes []string) (map[string]externalSourceAggregate, error) {
	query, args := filteredExternalPredictionsComparison(filters)
	if codes != nil {
		query = addExternalSourceScope(query, &args, "ep", codes)
	}
	statement := `WITH filtered AS (SELECT ep.source_code,` + externalEligibleSQL + ` AS prospective,
        ep.collected_at,ep.revision_started_at,pf.kickoff_at,
        ((binding.evidence->>'method'='REVIEWED_VERIFIED_PROVIDER_ID' AND binding.decided_at>=pf.kickoff_at)
          OR (ep.effective_match_status='CONTEXTUAL' AND context.basis='REVIEW' AND context.decided_at>=pf.kickoff_at)) AS reviewed_late,
        CASE WHEN ` + externalResultFixtureSQL + ` THEN result.settlement_state END AS settlement_state,
        ` + externalAgreementSQL + ` AS agreement ` + query + ` AND ` + externalNativeOnlySQL + `)
    SELECT source_code,count(*)::int,
        count(*) FILTER(WHERE prospective AND settlement_state IN ('WON','LOST'))::int,
        count(*) FILTER(WHERE prospective AND settlement_state='WON')::int,
        avg((settlement_state='WON')::int) FILTER(WHERE prospective AND settlement_state IN ('WON','LOST'))::float8,
        avg((agreement='AGREES')::int) FILTER(WHERE prospective AND agreement<>'UNABLE_TO_EVALUATE')::float8,
        count(*) FILTER(WHERE prospective)::int,
        count(*) FILTER(WHERE collected_at>=kickoff_at OR revision_started_at>=kickoff_at OR reviewed_late)::int
        FROM filtered GROUP BY source_code`
	rows, err := reader.Query(ctx, statement, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	aggregates := map[string]externalSourceAggregate{}
	for rows.Next() {
		var code string
		var item externalSourceAggregate
		if err := rows.Scan(&code, &item.Tracked, &item.Settled, &item.Correct, &item.HitRate,
			&item.AgreementRate, &item.Prospective, &item.Retrospective); err != nil {
			return nil, err
		}
		aggregates[code] = item
	}
	return aggregates, rows.Err()
}

func readExternalSourceRows(ctx context.Context, reader externalSourceReader, filters ExternalPredictionFilters, codes []string) ([]ExternalPredictionSource, error) {
	args := []any{}
	statement := `SELECT source.source_code,source.name,source.base_url,source.public_predictions,
        source.prediction_date_available,source.login_required,source.paid_content,
        source.automated_access_status,source.adapter_status,source.known_issues,source.checked_at,
        attempt.collected_at,CASE WHEN attempt.collected_at IS NULL THEN NULL
            WHEN attempt.attempted THEN attempt.status
            WHEN attempt.status='NO_DATE_PAGE' THEN 'OUTSIDE_WINDOW'
            WHEN attempt.status='SOURCE_DISABLED' THEN 'DISABLED' ELSE attempt.status END,
        attempt.error_message
    FROM football.external_prediction_sources source
    LEFT JOIN LATERAL (SELECT collected_at,status,error_message,attempted
        FROM football.external_prediction_collection_attempts attempt
        WHERE attempt.source_code=source.source_code
        ORDER BY collected_at DESC,attempt_id DESC LIMIT 1) attempt ON true
    WHERE true`
	if filters.Source != "" {
		statement = addFilter(statement, &args, "source.source_code", filters.Source)
	}
	if len(filters.ExcludeSources) > 0 {
		args = append(args, filters.ExcludeSources)
		statement += fmt.Sprintf(" AND NOT (source.source_code=ANY($%d::text[]))", len(args))
	}
	if codes != nil {
		statement = addExternalSourceScope(statement, &args, "source", codes)
	}
	if filters.PublicRegistry {
		statement += ` AND NOT EXISTS (
			SELECT 1 FROM football.external_source_settings settings
			WHERE settings.source_code=source.source_code AND settings.engine='DECLARATIVE'
			AND NOT source.public_predictions)`
	}
	statement += " ORDER BY source.name,source.source_code"
	rows, err := reader.Query(ctx, statement, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (ExternalPredictionSource, error) {
		var item ExternalPredictionSource
		err := row.Scan(&item.Code, &item.Name, &item.URL, &item.PublicPredictions, &item.PredictionDate,
			&item.LoginRequired, &item.PaidContent, &item.AutomatedAccessStatus, &item.AdapterStatus,
			&item.KnownIssues, &item.CheckedAt, &item.LastCollectionAt, &item.LastCollectionStatus, &item.CollectionError)
		return item, err
	})
}
