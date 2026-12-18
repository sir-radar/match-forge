package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgtype"
)

const defaultInterpretationCacheMaxEntries = 4096

// interpretationReportCache caches immutable parsed INTERPRETATION payloads
// keyed by input_sha256 so repeated fixture-day loads do not re-fetch and
// unmarshal ~111 KB report_bytes per forecast.
type interpretationReportCache struct {
	mu         sync.RWMutex
	maxEntries int
	entries    map[string]*projectedInterpretationReport
	order      []string
}

func newInterpretationReportCache(maxEntries int) *interpretationReportCache {
	if maxEntries <= 0 {
		maxEntries = defaultInterpretationCacheMaxEntries
	}
	return &interpretationReportCache{
		maxEntries: maxEntries,
		entries:    make(map[string]*projectedInterpretationReport),
	}
}

func (c *interpretationReportCache) get(sha string) (*projectedInterpretationReport, bool) {
	if c == nil || sha == "" {
		return nil, false
	}
	c.mu.RLock()
	report, ok := c.entries[sha]
	c.mu.RUnlock()
	return report, ok
}

func (c *interpretationReportCache) set(sha string, report *projectedInterpretationReport) {
	if c == nil || sha == "" || report == nil {
		return
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if _, exists := c.entries[sha]; exists {
		c.entries[sha] = report
		return
	}
	if len(c.order) >= c.maxEntries {
		evict := c.order[0]
		c.order = c.order[1:]
		delete(c.entries, evict)
	}
	c.entries[sha] = report
	c.order = append(c.order, sha)
}

func (store *PostgresProductStore) getInterpCache() *interpretationReportCache {
	return store.interpCache
}

func (store *PostgresProductStore) loadThresholdPolicyAndCatalogue(
	ctx context.Context,
	querier productQuerier,
) (ThresholdPolicy, GlobalThresholdSetting, map[string]MarketCatalogueEntry, []MarketCatalogueEntry, error) {
	policy := ThresholdPolicy{
		GlobalDefaultPct:   defaultGlobalThresholdPct,
		MinRecommendedOdds: defaultMinRecommendedOdds,
		PolicyVersion:      1,
		Overrides:          map[string]float64{},
	}
	var global GlobalThresholdSetting
	err := querier.QueryRow(ctx, `
		SELECT default_threshold_pct::double precision,
		       COALESCE(min_recommended_odds, 1.08)::double precision,
		       version, updated_at, updated_by, change_reason
		FROM football.market_threshold_global_settings
		WHERE singleton = true
	`).Scan(&global.DefaultThresholdPct, &global.MinRecommendedOdds, &global.Version, &global.UpdatedAt, &global.UpdatedBy, &global.ChangeReason)
	if err != nil {
		if !errors.Is(err, pgx.ErrNoRows) {
			return policy, global, nil, nil, productQueryError(err)
		}
		global = GlobalThresholdSetting{
			DefaultThresholdPct: defaultGlobalThresholdPct,
			MinRecommendedOdds:  defaultMinRecommendedOdds,
			Version:             1,
			UpdatedAt:           time.Now().UTC(),
			UpdatedBy:           "system",
		}
	}
	policy.GlobalDefaultPct = global.DefaultThresholdPct
	policy.MinRecommendedOdds = global.MinRecommendedOdds
	policy.PolicyVersion = global.Version

	rows, err := querier.Query(ctx, `
		SELECT market_id, display_name, category, aliases, prediction_enabled,
		       support_status, external_normalization_supported, settlement_supported,
		       producing_models, deprecated, inconsistencies
		FROM football.market_catalogue
		ORDER BY prediction_enabled DESC, category ASC, display_name ASC, market_id ASC
	`)
	if err != nil {
		return policy, global, nil, nil, productQueryError(err)
	}
	defer rows.Close()

	catalogueMap := make(map[string]MarketCatalogueEntry)
	catalogueList := []MarketCatalogueEntry{}
	for rows.Next() {
		var entry MarketCatalogueEntry
		var aliasesJSON, modelsJSON, inconsistenciesJSON []byte
		if err := rows.Scan(
			&entry.MarketID,
			&entry.DisplayName,
			&entry.Category,
			&aliasesJSON,
			&entry.PredictionEnabled,
			&entry.SupportStatus,
			&entry.ExternalNormalizationSupported,
			&entry.SettlementSupported,
			&modelsJSON,
			&entry.Deprecated,
			&inconsistenciesJSON,
		); err != nil {
			return policy, global, nil, nil, err
		}
		if err := json.Unmarshal(aliasesJSON, &entry.Aliases); err != nil {
			return policy, global, nil, nil, err
		}
		if err := json.Unmarshal(modelsJSON, &entry.ProducingModels); err != nil {
			return policy, global, nil, nil, err
		}
		if err := json.Unmarshal(inconsistenciesJSON, &entry.Inconsistencies); err != nil {
			return policy, global, nil, nil, err
		}
		catalogueMap[entry.MarketID] = entry
		catalogueList = append(catalogueList, entry)
	}
	if err := rows.Err(); err != nil {
		return policy, global, nil, nil, err
	}

	overrideRows, err := querier.Query(ctx, `
		SELECT market_id, threshold_pct::double precision
		FROM football.market_threshold_overrides
	`)
	if err != nil {
		return policy, global, nil, nil, productQueryError(err)
	}
	defer overrideRows.Close()
	for overrideRows.Next() {
		var marketID string
		var pct float64
		if err := overrideRows.Scan(&marketID, &pct); err != nil {
			return policy, global, nil, nil, err
		}
		policy.Overrides[marketID] = pct
	}
	if err := overrideRows.Err(); err != nil {
		return policy, global, nil, nil, err
	}
	return policy, global, catalogueMap, catalogueList, nil
}

func (store *PostgresProductStore) loadEligibleFixtureForecasts(
	ctx context.Context,
	querier productQuerier,
	fixtureIDs []string,
) (map[string][]eligibleForecastRecord, error) {
	result := make(map[string][]eligibleForecastRecord)
	if len(fixtureIDs) == 0 {
		return result, nil
	}
	rows, err := querier.Query(ctx, `
		WITH eligible AS (
			SELECT DISTINCT ON (f.fixture_id, f.model_label, f.model_algorithm_version)
			       f.fixture_id,
			       f.forecast_id,
			       f.model_label,
			       f.model_algorithm_version,
			       f.created_at,
			       COALESCE(f.forecast_horizon, 'PRE_MATCH') AS forecast_horizon,
			       f.probabilities
			FROM football.product_prematch_forecasts f
			JOIN football.product_fixtures pf ON pf.fixture_id = f.fixture_id
			WHERE f.fixture_id = ANY($1::uuid[])
			  AND pf.identity_status = 'VERIFIED'
			  AND NOT EXISTS (
				SELECT 1
				FROM football.product_forecasts s
				WHERE s.supersedes_forecast_id = f.forecast_id
			  )
			  AND NOT EXISTS (
				SELECT 1
				FROM football.runtime_model_registrations reg
				WHERE reg.artifact_sha256 = f.model_artifact_sha256
				  AND reg.lifecycle_state IN ('RESEARCH', 'CHALLENGER', 'RETIRED')
			  )
			  AND (
				NOT EXISTS (SELECT 1 FROM football.runtime_model_registrations WHERE lifecycle_state = 'CHAMPION')
				OR EXISTS (
					SELECT 1
					FROM football.runtime_model_registrations champ
					WHERE champ.artifact_sha256 = f.model_artifact_sha256
					  AND champ.lifecycle_state = 'CHAMPION'
				)
			  )
			ORDER BY f.fixture_id, f.model_label, f.model_algorithm_version, f.created_at DESC, f.forecast_id DESC
		)
		SELECT e.fixture_id::text,
		       e.forecast_id::text,
		       e.model_label,
		       e.model_algorithm_version,
		       e.created_at,
		       e.forecast_horizon,
		       e.probabilities,
		       COALESCE(report.input_sha256, '')
		FROM eligible e
		LEFT JOIN LATERAL (
			SELECT r.input_sha256
			FROM football.product_read_reports r
			WHERE r.report_kind = 'INTERPRETATION'
			  AND r.scope_id = e.forecast_id
			  AND r.horizon = 'LATEST'
			ORDER BY r.registered_at DESC, r.input_sha256
			LIMIT 1
		) report ON true
		ORDER BY e.fixture_id, e.model_label, e.model_algorithm_version, e.created_at DESC, e.forecast_id DESC
	`, fixtureIDs)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	cache := store.getInterpCache()
	var order []eligibleForecastRecord
	var reportSHAs []string
	var missingSHAs []string
	missingSeen := make(map[string]struct{})
	parsedBySHA := make(map[string]*projectedInterpretationReport)

	for rows.Next() {
		var rec eligibleForecastRecord
		var reportSHA string
		if err := rows.Scan(
			&rec.FixtureID,
			&rec.ForecastID,
			&rec.ModelID,
			&rec.ModelVersion,
			&rec.CreatedAt,
			&rec.ForecastHorizon,
			&rec.ProbabilitiesJSON,
			&reportSHA,
		); err != nil {
			return nil, err
		}
		if reportSHA != "" {
			if cached, ok := cache.get(reportSHA); ok {
				rec.ParsedInterpretation = cached
			} else if _, seen := missingSeen[reportSHA]; !seen {
				missingSeen[reportSHA] = struct{}{}
				missingSHAs = append(missingSHAs, reportSHA)
			}
		}
		order = append(order, rec)
		reportSHAs = append(reportSHAs, reportSHA)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}

	if len(missingSHAs) > 0 {
		reportRows, err := querier.Query(ctx, `
			SELECT input_sha256, record_bytes
			FROM football.product_read_reports
			WHERE input_sha256 = ANY($1::text[])
		`, missingSHAs)
		if err != nil {
			return nil, productQueryError(err)
		}
		defer reportRows.Close()
		for reportRows.Next() {
			var sha string
			var raw []byte
			if err := reportRows.Scan(&sha, &raw); err != nil {
				return nil, err
			}
			var parsed projectedInterpretationReport
			if err := json.Unmarshal(raw, &parsed); err == nil {
				parsedBySHA[sha] = &parsed
				cache.set(sha, &parsed)
			}
		}
		if err := reportRows.Err(); err != nil {
			return nil, err
		}
	}

	for i := range order {
		if order[i].ParsedInterpretation == nil && reportSHAs[i] != "" {
			order[i].ParsedInterpretation = parsedBySHA[reportSHAs[i]]
		}
		result[order[i].FixtureID] = append(result[order[i].FixtureID], order[i])
	}
	return result, nil
}

func (store *PostgresProductStore) loadDisputedFixtureIDs(
	ctx context.Context,
	querier productQuerier,
	fixtureIDs []string,
) (map[string]bool, error) {
	disputed := make(map[string]bool)
	if len(fixtureIDs) == 0 {
		return disputed, nil
	}
	rows, err := querier.Query(ctx, `
		SELECT fixture_id::text
		FROM football.product_result_disputes
		WHERE fixture_id = ANY($1::uuid[])
	`, fixtureIDs)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			return nil, err
		}
		disputed[id] = true
	}
	return disputed, rows.Err()
}

func (store *PostgresProductStore) loadPersistedHighProbabilitySettlements(
	ctx context.Context,
	querier productQuerier,
	fixtureIDs []string,
) (map[string]map[persistedSettlementKey]string, error) {
	result := make(map[string]map[persistedSettlementKey]string)
	if len(fixtureIDs) == 0 {
		return result, nil
	}
	rows, err := querier.Query(ctx, `
		SELECT fixture_id::text, forecast_id::text, model_id, model_version,
		       market_id, selection_key, outcome
		FROM football.high_probability_prediction_settlements
		WHERE fixture_id = ANY($1::uuid[])
	`, fixtureIDs)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()
	for rows.Next() {
		var fixtureID, outcome string
		var k persistedSettlementKey
		if err := rows.Scan(&fixtureID, &k.ForecastID, &k.ModelID, &k.ModelVersion, &k.MarketID, &k.SelectionKey, &outcome); err != nil {
			return nil, err
		}
		byFixture := result[fixtureID]
		if byFixture == nil {
			byFixture = make(map[persistedSettlementKey]string)
			result[fixtureID] = byFixture
		}
		byFixture[k] = outcome
	}
	return result, rows.Err()
}

func (store *PostgresProductStore) attachFixtureHighProbabilitySummaries(
	ctx context.Context,
	querier productQuerier,
	groups []FixtureGroup,
) error {
	fixtureIDs := make([]string, 0)
	for _, group := range groups {
		for _, fixture := range group.Fixtures {
			if fixture.Forecast != nil && fixture.Visibility == "" {
				fixtureIDs = append(fixtureIDs, fixture.ID)
			}
		}
	}
	if len(fixtureIDs) == 0 {
		return nil
	}

	policy, _, catalogueMap, _, err := store.loadThresholdPolicyAndCatalogue(ctx, querier)
	if err != nil {
		return err
	}
	forecastsByFixture, err := store.loadEligibleFixtureForecasts(ctx, querier, fixtureIDs)
	if err != nil {
		return err
	}
	persistedByFixture, err := store.loadPersistedHighProbabilitySettlements(ctx, querier, fixtureIDs)
	if err != nil {
		return err
	}

	type pendingFixtureSummary struct {
		fix           *Fixture
		entries       []QualifyingMarketEntry
		distinctCount int
		summary       *FixtureHighProbabilityOutcomeSummary
		resolved      bool
	}
	pending := make([]pendingFixtureSummary, 0, len(fixtureIDs))
	unresolvedFinishedIDs := make([]string, 0)

	for gi := range groups {
		for fi := range groups[gi].Fixtures {
			fix := &groups[gi].Fixtures[fi]
			recs := forecastsByFixture[fix.ID]
			if len(recs) == 0 {
				continue
			}
			entries, distinctCount := evaluateHighProbabilityMarkets(
				recs, policy, catalogueMap, fix.Home.Name, fix.Away.Name,
			)
			item := pendingFixtureSummary{
				fix:           fix,
				entries:       entries,
				distinctCount: distinctCount,
			}
			if persisted := persistedByFixture[fix.ID]; len(persisted) > 0 && len(entries) > 0 {
				resolvedEntries, persistedSummary, used := applyPersistedHighProbabilitySettlements(entries, persisted)
				if used {
					allMatched := true
					for i := range resolvedEntries {
						if resolvedEntries[i].Outcome == nil {
							allMatched = false
							break
						}
					}
					if allMatched {
						item.summary = persistedSummary
						item.resolved = true
					}
				}
			}
			if !item.resolved &&
				fix.Status == "FINISHED" &&
				fix.ResultScoreBasis == "REGULATION_90" &&
				fix.HomeScore != nil &&
				fix.AwayScore != nil &&
				len(entries) > 0 {
				unresolvedFinishedIDs = append(unresolvedFinishedIDs, fix.ID)
			}
			pending = append(pending, item)
		}
	}

	var disputedByID map[string]bool
	if len(unresolvedFinishedIDs) > 0 {
		disputedByID, err = store.loadDisputedFixtureIDs(ctx, querier, unresolvedFinishedIDs)
		if err != nil {
			return err
		}
	}

	for i := range pending {
		item := &pending[i]
		outcomeSummary := item.summary
		if !item.resolved {
			_, outcomeSummary = ResolveHighProbabilitySettlements(
				item.entries,
				persistedByFixture[item.fix.ID],
				fixtureSettlementContext{
					Status:           item.fix.Status,
					HomeScore:        item.fix.HomeScore,
					AwayScore:        item.fix.AwayScore,
					ResultScoreBasis: item.fix.ResultScoreBasis,
					Disputed:         disputedByID[item.fix.ID],
					HomeTeamName:     item.fix.Home.Name,
					AwayTeamName:     item.fix.Away.Name,
				},
			)
		}
		if item.distinctCount > 0 {
			item.fix.HighProbabilityMarkets = &FixtureHighProbabilitySummary{
				QualifyingCount: item.distinctCount,
				PolicyVersion:   policy.PolicyVersion,
				Outcome:         outcomeSummary,
			}
		}
	}
	return nil
}

func (store *PostgresProductStore) FixtureHighProbabilityMarkets(
	ctx context.Context,
	fixtureID string,
) (FixtureHighProbabilityMarkets, error) {
	var canonicalID string
	var settlementCtx fixtureSettlementContext
	err := store.pool.QueryRow(ctx, `
		WITH resolved AS (
			SELECT COALESCE(
				(SELECT s.successor_fixture_id FROM football.product_fixture_successors s WHERE s.member_fixture_id = $1::uuid),
				(SELECT pf.fixture_id FROM football.product_fixtures pf WHERE pf.fixture_id = $1::uuid)
			) AS fixture_id
		)
		SELECT pf.fixture_id::text, pf.status, pf.home_score, pf.away_score, pf.result_score_basis,
		       ht.name, at.name,
		       EXISTS (SELECT 1 FROM football.product_result_disputes d WHERE d.fixture_id = pf.fixture_id)
		FROM resolved r
		JOIN football.product_fixtures pf ON pf.fixture_id = r.fixture_id
		JOIN football.product_teams ht ON ht.team_id = pf.home_team_id
		JOIN football.product_teams at ON at.team_id = pf.away_team_id
	`, fixtureID).Scan(
		&canonicalID,
		&settlementCtx.Status,
		&settlementCtx.HomeScore,
		&settlementCtx.AwayScore,
		&settlementCtx.ResultScoreBasis,
		&settlementCtx.HomeTeamName,
		&settlementCtx.AwayTeamName,
		&settlementCtx.Disputed,
	)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return FixtureHighProbabilityMarkets{}, errProductNotFound
		}
		return FixtureHighProbabilityMarkets{}, productQueryError(err)
	}

	policy, _, catalogueMap, _, err := store.loadThresholdPolicyAndCatalogue(ctx, store.pool)
	if err != nil {
		return FixtureHighProbabilityMarkets{}, err
	}
	forecastsByFixture, err := store.loadEligibleFixtureForecasts(ctx, store.pool, []string{canonicalID})
	if err != nil {
		return FixtureHighProbabilityMarkets{}, err
	}
	persistedByFixture, err := store.loadPersistedHighProbabilitySettlements(ctx, store.pool, []string{canonicalID})
	if err != nil {
		return FixtureHighProbabilityMarkets{}, err
	}
	entries, distinctCount := evaluateHighProbabilityMarkets(
		forecastsByFixture[canonicalID],
		policy,
		catalogueMap,
		settlementCtx.HomeTeamName,
		settlementCtx.AwayTeamName,
	)
	entries, outcomeSummary := ResolveHighProbabilitySettlements(
		entries,
		persistedByFixture[canonicalID],
		settlementCtx,
	)
	return FixtureHighProbabilityMarkets{
		FixtureID:                 canonicalID,
		QualifyingCount:           distinctCount,
		GlobalDefaultThresholdPct: policy.GlobalDefaultPct,
		PolicyVersion:             policy.PolicyVersion,
		EvaluatedAt:               time.Now().UTC(),
		Outcome:                   outcomeSummary,
		Markets:                   entries,
	}, nil
}

func (store *PostgresProductStore) buildMarketThresholdsView(
	ctx context.Context,
	querier productQuerier,
	historyLimit int,
) (MarketThresholdsView, error) {
	_, global, _, catalogueList, err := store.loadThresholdPolicyAndCatalogue(ctx, querier)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	overrideRows, err := querier.Query(ctx, `
		SELECT market_id, threshold_pct::double precision, version, updated_at, updated_by, change_reason
		FROM football.market_threshold_overrides
	`)
	if err != nil {
		return MarketThresholdsView{}, productQueryError(err)
	}
	defer overrideRows.Close()

	type overrideRow struct {
		pct       float64
		version   int64
		updatedAt time.Time
		updatedBy string
		reason    *string
	}
	overrides := make(map[string]overrideRow)
	for overrideRows.Next() {
		var marketID string
		var row overrideRow
		if err := overrideRows.Scan(&marketID, &row.pct, &row.version, &row.updatedAt, &row.updatedBy, &row.reason); err != nil {
			return MarketThresholdsView{}, err
		}
		overrides[marketID] = row
	}
	if err := overrideRows.Err(); err != nil {
		return MarketThresholdsView{}, err
	}

	items := make([]MarketThresholdItem, 0, len(catalogueList))
	for _, cat := range catalogueList {
		item := MarketThresholdItem{
			MarketCatalogueEntry:  cat,
			EffectiveThresholdPct: global.DefaultThresholdPct,
			IsOverridden:          false,
		}
		if ov, ok := overrides[cat.MarketID]; ok {
			pctCopy := ov.pct
			updatedAtCopy := ov.updatedAt.UTC()
			updatedByCopy := ov.updatedBy
			item.EffectiveThresholdPct = ov.pct
			item.OverrideThresholdPct = &pctCopy
			item.IsOverridden = true
			item.OverrideVersion = ov.version
			item.ThresholdUpdatedAt = &updatedAtCopy
			item.ThresholdUpdatedBy = &updatedByCopy
			item.ChangeReason = ov.reason
		} else {
			updatedAtCopy := global.UpdatedAt.UTC()
			updatedByCopy := global.UpdatedBy
			item.ThresholdUpdatedAt = &updatedAtCopy
			item.ThresholdUpdatedBy = &updatedByCopy
		}
		items = append(items, item)
	}

	history, err := queryMarketThresholdHistory(ctx, querier, "", historyLimit)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	return MarketThresholdsView{
		Global:  global,
		Markets: items,
		History: history,
	}, nil
}

func queryMarketThresholdHistory(
	ctx context.Context,
	querier productQuerier,
	marketID string,
	limit int,
) ([]MarketThresholdAuditEvent, error) {
	if limit <= 0 || limit > 200 {
		limit = 50
	}
	args := []any{}
	where := ""
	if marketID != "" {
		args = append(args, marketID)
		where = fmt.Sprintf("WHERE e.market_id = $%d", len(args))
	}
	args = append(args, limit)
	query := fmt.Sprintf(`
		SELECT e.event_id::text, e.scope, e.market_id, mc.display_name, e.action,
		       e.previous_threshold_pct::double precision,
		       e.new_threshold_pct::double precision,
		       e.previous_effective_pct::double precision,
		       e.new_effective_pct::double precision,
		       e.actor_id, e.change_reason, e.restored_from_event_id::text,
		       e.affected_markets_count, e.created_at
		FROM football.market_threshold_audit_events e
		LEFT JOIN football.market_catalogue mc ON mc.market_id = e.market_id
		%s
		ORDER BY e.created_at DESC, e.event_id DESC
		LIMIT $%d
	`, where, len(args))
	rows, err := querier.Query(ctx, query, args...)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	events := []MarketThresholdAuditEvent{}
	for rows.Next() {
		var ev MarketThresholdAuditEvent
		if err := rows.Scan(
			&ev.EventID,
			&ev.Scope,
			&ev.MarketID,
			&ev.MarketName,
			&ev.Action,
			&ev.PreviousThresholdPct,
			&ev.NewThresholdPct,
			&ev.PreviousEffectivePct,
			&ev.NewEffectivePct,
			&ev.ActorID,
			&ev.ChangeReason,
			&ev.RestoredFromEventID,
			&ev.AffectedMarketsCount,
			&ev.CreatedAt,
		); err != nil {
			return nil, err
		}
		events = append(events, ev)
	}
	return events, rows.Err()
}

func (store *PostgresProductStore) MarketThresholds(ctx context.Context) (MarketThresholdsView, error) {
	return store.buildMarketThresholdsView(ctx, store.pool, 50)
}

func (store *PostgresProductStore) MarketThresholdHistory(
	ctx context.Context,
	marketID string,
	limit int,
) ([]MarketThresholdAuditEvent, error) {
	return queryMarketThresholdHistory(ctx, store.pool, marketID, limit)
}

func stageThresholdChangeProductEvents(ctx context.Context, tx pgx.Tx) error {
	type stagedItem struct {
		Scope       string   `json:"scope"`
		EntityType  string   `json:"entity_type"`
		EntityID    string   `json:"entity_id"`
		Changes     []string `json:"changes"`
		Invalidates []string `json:"invalidates"`
	}
	rows, err := tx.Query(ctx, `
		SELECT scope, fixture_id
		FROM (
			SELECT DISTINCT ON (football.product_event_day_scope(pf.kickoff_at), pf.fixture_id)
			       football.product_event_day_scope(pf.kickoff_at) AS scope,
			       pf.fixture_id::text AS fixture_id,
			       abs(extract(epoch from (pf.kickoff_at - now()))) AS dist_seconds
			FROM football.product_prematch_forecasts f
			JOIN football.product_fixtures pf ON pf.fixture_id = f.fixture_id
			WHERE pf.kickoff_at >= now() - interval '2 days'
			  AND pf.kickoff_at <= now() + interval '30 days'
			ORDER BY football.product_event_day_scope(pf.kickoff_at), pf.fixture_id
		) active
		ORDER BY dist_seconds ASC
		LIMIT 5000
	`)
	if err != nil {
		return err
	}
	defer rows.Close()

	items := make([]stagedItem, 0, 16)
	for rows.Next() {
		var scope, fixtureID string
		if err := rows.Scan(&scope, &fixtureID); err != nil {
			return err
		}
		items = append(items, stagedItem{
			Scope:       scope,
			EntityType:  "fixture",
			EntityID:    fixtureID,
			Changes:     []string{"thresholds"},
			Invalidates: []string{"fixture", "high_probability_markets"},
		})
	}
	if err := rows.Err(); err != nil {
		return err
	}
	items = append(items, stagedItem{
		Scope:       adminSyncScope,
		EntityType:  "report",
		EntityID:    "00000000-0000-0000-0000-000000000001",
		Changes:     []string{"thresholds"},
		Invalidates: []string{"market_thresholds", "high_probability_markets"},
	})
	payload, err := json.Marshal(items)
	if err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `SELECT football.stage_product_events($1::jsonb)`, string(payload))
	return err
}

func (store *PostgresProductStore) UpdateGlobalMarketThreshold(
	ctx context.Context,
	req UpdateGlobalThresholdRequest,
	actor string,
) (MarketThresholdsView, error) {
	thresholdPct, err := validateThresholdPct(req.ThresholdPct)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	actorID := formatThresholdActor(actor)
	reason := formatOptionalReason(req.Reason)

	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.Serializable})
	if err != nil {
		return MarketThresholdsView{}, err
	}
	defer func() { _ = tx.Rollback(context.Background()) }()

	var prevPct float64
	var currentVersion int64
	err = tx.QueryRow(ctx, `
		SELECT default_threshold_pct::double precision, version
		FROM football.market_threshold_global_settings
		WHERE singleton = true
		FOR UPDATE
	`).Scan(&prevPct, &currentVersion)
	if err != nil {
		return MarketThresholdsView{}, productQueryError(err)
	}
	if req.ExpectedVersion > 0 && req.ExpectedVersion != currentVersion {
		return MarketThresholdsView{}, errConflict
	}

	_, err = tx.Exec(ctx, `
		UPDATE football.market_threshold_global_settings
		SET default_threshold_pct = $1,
		    version = version + 1,
		    updated_at = now(),
		    updated_by = $2,
		    change_reason = $3
		WHERE singleton = true
	`, thresholdPct, actorID, reason)
	if err != nil {
		return MarketThresholdsView{}, err
	}

	_, err = tx.Exec(ctx, `
		INSERT INTO football.market_threshold_audit_events (
			scope, market_id, action, previous_threshold_pct, new_threshold_pct,
			previous_effective_pct, new_effective_pct, actor_id, change_reason, affected_markets_count
		)
		VALUES ('GLOBAL_DEFAULT', NULL, 'SET_GLOBAL_DEFAULT', $1, $2, $1, $2, $3, $4, 1)
	`, prevPct, thresholdPct, actorID, reason)
	if err != nil {
		return MarketThresholdsView{}, err
	}

	if err := stageThresholdChangeProductEvents(ctx, tx); err != nil {
		return MarketThresholdsView{}, err
	}
	view, err := store.buildMarketThresholdsView(ctx, tx, 50)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return MarketThresholdsView{}, err
	}
	return view, nil
}

func (store *PostgresProductStore) SetMarketThresholdOverride(
	ctx context.Context,
	marketID string,
	req SetMarketThresholdRequest,
	actor string,
) (MarketThresholdsView, error) {
	thresholdPct, err := validateThresholdPct(req.ThresholdPct)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	actorID := formatThresholdActor(actor)
	reason := formatOptionalReason(req.Reason)

	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.Serializable})
	if err != nil {
		return MarketThresholdsView{}, err
	}
	defer func() { _ = tx.Rollback(context.Background()) }()

	var exists bool
	if err := tx.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM football.market_catalogue WHERE market_id = $1)`, marketID).Scan(&exists); err != nil {
		return MarketThresholdsView{}, err
	}
	if !exists {
		return MarketThresholdsView{}, errProductNotFound
	}

	var globalPct float64
	if err := tx.QueryRow(ctx, `SELECT default_threshold_pct::double precision FROM football.market_threshold_global_settings WHERE singleton = true`).Scan(&globalPct); err != nil {
		return MarketThresholdsView{}, productQueryError(err)
	}

	var prevOverride pgtype.Float8
	var currentVersion int64
	err = tx.QueryRow(ctx, `
		SELECT threshold_pct::double precision, version
		FROM football.market_threshold_overrides
		WHERE market_id = $1
		FOR UPDATE
	`, marketID).Scan(&prevOverride, &currentVersion)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return MarketThresholdsView{}, err
	}
	if errors.Is(err, pgx.ErrNoRows) {
		if req.ExpectedVersion != 0 {
			return MarketThresholdsView{}, errConflict
		}
		_, err = tx.Exec(ctx, `
			INSERT INTO football.market_threshold_overrides (market_id, threshold_pct, version, updated_at, updated_by, change_reason)
			VALUES ($1, $2, 1, now(), $3, $4)
		`, marketID, thresholdPct, actorID, reason)
	} else {
		if req.ExpectedVersion > 0 && req.ExpectedVersion != currentVersion {
			return MarketThresholdsView{}, errConflict
		}
		_, err = tx.Exec(ctx, `
			UPDATE football.market_threshold_overrides
			SET threshold_pct = $2, version = version + 1, updated_at = now(), updated_by = $3, change_reason = $4
			WHERE market_id = $1
		`, marketID, thresholdPct, actorID, reason)
	}
	if err != nil {
		return MarketThresholdsView{}, err
	}

	var prevThreshold *float64
	prevEffective := globalPct
	if prevOverride.Valid {
		v := prevOverride.Float64
		prevThreshold = &v
		prevEffective = v
	}
	_, err = tx.Exec(ctx, `
		INSERT INTO football.market_threshold_audit_events (
			scope, market_id, action, previous_threshold_pct, new_threshold_pct,
			previous_effective_pct, new_effective_pct, actor_id, change_reason, affected_markets_count
		)
		VALUES ('MARKET_OVERRIDE', $1, 'SET_MARKET_OVERRIDE', $2, $3, $4, $3, $5, $6, 1)
	`, marketID, prevThreshold, thresholdPct, prevEffective, actorID, reason)
	if err != nil {
		return MarketThresholdsView{}, err
	}

	if err := stageThresholdChangeProductEvents(ctx, tx); err != nil {
		return MarketThresholdsView{}, err
	}
	view, err := store.buildMarketThresholdsView(ctx, tx, 50)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return MarketThresholdsView{}, err
	}
	return view, nil
}

func (store *PostgresProductStore) ResetMarketThresholdOverride(
	ctx context.Context,
	marketID string,
	req ResetMarketThresholdRequest,
	actor string,
) (MarketThresholdsView, error) {
	actorID := formatThresholdActor(actor)
	reason := formatOptionalReason(req.Reason)

	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.Serializable})
	if err != nil {
		return MarketThresholdsView{}, err
	}
	defer func() { _ = tx.Rollback(context.Background()) }()

	var globalPct float64
	if err := tx.QueryRow(ctx, `SELECT default_threshold_pct::double precision FROM football.market_threshold_global_settings WHERE singleton = true`).Scan(&globalPct); err != nil {
		return MarketThresholdsView{}, productQueryError(err)
	}

	var prevPct float64
	var currentVersion int64
	err = tx.QueryRow(ctx, `
		SELECT threshold_pct::double precision, version
		FROM football.market_threshold_overrides
		WHERE market_id = $1
		FOR UPDATE
	`, marketID).Scan(&prevPct, &currentVersion)
	if err != nil {
		return MarketThresholdsView{}, productQueryError(err)
	}
	if req.ExpectedVersion > 0 && req.ExpectedVersion != currentVersion {
		return MarketThresholdsView{}, errConflict
	}

	if _, err := tx.Exec(ctx, `DELETE FROM football.market_threshold_overrides WHERE market_id = $1`, marketID); err != nil {
		return MarketThresholdsView{}, err
	}
	_, err = tx.Exec(ctx, `
		INSERT INTO football.market_threshold_audit_events (
			scope, market_id, action, previous_threshold_pct, new_threshold_pct,
			previous_effective_pct, new_effective_pct, actor_id, change_reason, affected_markets_count
		)
		VALUES ('MARKET_OVERRIDE', $1, 'RESET_MARKET_OVERRIDE', $2, NULL, $2, $3, $4, $5, 1)
	`, marketID, prevPct, globalPct, actorID, reason)
	if err != nil {
		return MarketThresholdsView{}, err
	}

	if err := stageThresholdChangeProductEvents(ctx, tx); err != nil {
		return MarketThresholdsView{}, err
	}
	view, err := store.buildMarketThresholdsView(ctx, tx, 50)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return MarketThresholdsView{}, err
	}
	return view, nil
}

func (store *PostgresProductStore) BulkResetMarketThresholdOverrides(
	ctx context.Context,
	req BulkResetThresholdsRequest,
	actor string,
) (MarketThresholdsView, error) {
	actorID := formatThresholdActor(actor)
	reason := formatOptionalReason(req.Reason)

	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.Serializable})
	if err != nil {
		return MarketThresholdsView{}, err
	}
	defer func() { _ = tx.Rollback(context.Background()) }()

	var globalPct float64
	var currentVersion int64
	err = tx.QueryRow(ctx, `
		SELECT default_threshold_pct::double precision, version
		FROM football.market_threshold_global_settings
		WHERE singleton = true
		FOR UPDATE
	`).Scan(&globalPct, &currentVersion)
	if err != nil {
		return MarketThresholdsView{}, productQueryError(err)
	}
	if req.ExpectedGlobalVersion > 0 && req.ExpectedGlobalVersion != currentVersion {
		return MarketThresholdsView{}, errConflict
	}

	tag, err := tx.Exec(ctx, `DELETE FROM football.market_threshold_overrides`)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	affected := int(tag.RowsAffected())
	if affected > 0 {
		if _, err := tx.Exec(ctx, `
			UPDATE football.market_threshold_global_settings
			SET version = version + 1, updated_at = now(), updated_by = $1, change_reason = $2
			WHERE singleton = true
		`, actorID, reason); err != nil {
			return MarketThresholdsView{}, err
		}
		if _, err := tx.Exec(ctx, `
			INSERT INTO football.market_threshold_audit_events (
				scope, market_id, action, previous_threshold_pct, new_threshold_pct,
				previous_effective_pct, new_effective_pct, actor_id, change_reason, affected_markets_count
			)
			VALUES ('BULK_RESET', NULL, 'BULK_RESET_OVERRIDES', NULL, NULL, $1, $1, $2, $3, $4)
		`, globalPct, actorID, reason, affected); err != nil {
			return MarketThresholdsView{}, err
		}
		if err := stageThresholdChangeProductEvents(ctx, tx); err != nil {
			return MarketThresholdsView{}, err
		}
	}

	view, err := store.buildMarketThresholdsView(ctx, tx, 50)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return MarketThresholdsView{}, err
	}
	return view, nil
}

func (store *PostgresProductStore) RestoreMarketThreshold(
	ctx context.Context,
	req RestoreThresholdRequest,
	actor string,
) (MarketThresholdsView, error) {
	if !canonicalIDPattern.MatchString(req.EventID) {
		return MarketThresholdsView{}, errors.New("invalid audit event id")
	}
	actorID := formatThresholdActor(actor)
	reason := formatOptionalReason(req.Reason)

	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.Serializable})
	if err != nil {
		return MarketThresholdsView{}, err
	}
	defer func() { _ = tx.Rollback(context.Background()) }()

	var scope string
	var marketID *string
	var prevThreshold *float64
	var prevEffective float64
	err = tx.QueryRow(ctx, `
		SELECT scope, market_id, previous_threshold_pct::double precision, previous_effective_pct::double precision
		FROM football.market_threshold_audit_events
		WHERE event_id = $1::uuid
	`, req.EventID).Scan(&scope, &marketID, &prevThreshold, &prevEffective)
	if err != nil {
		return MarketThresholdsView{}, productQueryError(err)
	}

	switch scope {
	case "GLOBAL_DEFAULT":
		var currentPct float64
		var currentVersion int64
		err = tx.QueryRow(ctx, `
			SELECT default_threshold_pct::double precision, version
			FROM football.market_threshold_global_settings
			WHERE singleton = true
			FOR UPDATE
		`).Scan(&currentPct, &currentVersion)
		if err != nil {
			return MarketThresholdsView{}, productQueryError(err)
		}
		if req.ExpectedVersion > 0 && req.ExpectedVersion != currentVersion {
			return MarketThresholdsView{}, errConflict
		}
		if _, err := tx.Exec(ctx, `
			UPDATE football.market_threshold_global_settings
			SET default_threshold_pct = $1, version = version + 1, updated_at = now(), updated_by = $2, change_reason = $3
			WHERE singleton = true
		`, prevEffective, actorID, reason); err != nil {
			return MarketThresholdsView{}, err
		}
		if _, err := tx.Exec(ctx, `
			INSERT INTO football.market_threshold_audit_events (
				scope, market_id, action, previous_threshold_pct, new_threshold_pct,
				previous_effective_pct, new_effective_pct, actor_id, change_reason,
				restored_from_event_id, affected_markets_count
			)
			VALUES ('GLOBAL_DEFAULT', NULL, 'RESTORE_THRESHOLD', $1, $2, $1, $2, $3, $4, $5::uuid, 1)
		`, currentPct, prevEffective, actorID, reason, req.EventID); err != nil {
			return MarketThresholdsView{}, err
		}
	case "MARKET_OVERRIDE":
		if marketID == nil {
			return MarketThresholdsView{}, errProductNotFound
		}
		var globalPct float64
		if err := tx.QueryRow(ctx, `SELECT default_threshold_pct::double precision FROM football.market_threshold_global_settings WHERE singleton = true`).Scan(&globalPct); err != nil {
			return MarketThresholdsView{}, productQueryError(err)
		}
		var currentOverride pgtype.Float8
		var currentVersion int64
		err = tx.QueryRow(ctx, `
			SELECT threshold_pct::double precision, version
			FROM football.market_threshold_overrides
			WHERE market_id = $1
			FOR UPDATE
		`, *marketID).Scan(&currentOverride, &currentVersion)
		if err != nil && !errors.Is(err, pgx.ErrNoRows) {
			return MarketThresholdsView{}, err
		}
		currentEffective := globalPct
		var currentThreshold *float64
		if currentOverride.Valid {
			v := currentOverride.Float64
			currentThreshold = &v
			currentEffective = v
		}
		if prevThreshold == nil {
			if _, err := tx.Exec(ctx, `DELETE FROM football.market_threshold_overrides WHERE market_id = $1`, *marketID); err != nil {
				return MarketThresholdsView{}, err
			}
			if _, err := tx.Exec(ctx, `
				INSERT INTO football.market_threshold_audit_events (
					scope, market_id, action, previous_threshold_pct, new_threshold_pct,
					previous_effective_pct, new_effective_pct, actor_id, change_reason,
					restored_from_event_id, affected_markets_count
				)
				VALUES ('MARKET_OVERRIDE', $1, 'RESTORE_THRESHOLD', $2, NULL, $3, $4, $5, $6, $7::uuid, 1)
			`, *marketID, currentThreshold, currentEffective, globalPct, actorID, reason, req.EventID); err != nil {
				return MarketThresholdsView{}, err
			}
		} else {
			if errors.Is(err, pgx.ErrNoRows) {
				_, err = tx.Exec(ctx, `
					INSERT INTO football.market_threshold_overrides (market_id, threshold_pct, version, updated_at, updated_by, change_reason)
					VALUES ($1, $2, 1, now(), $3, $4)
				`, *marketID, *prevThreshold, actorID, reason)
			} else {
				_, err = tx.Exec(ctx, `
					UPDATE football.market_threshold_overrides
					SET threshold_pct = $2, version = version + 1, updated_at = now(), updated_by = $3, change_reason = $4
					WHERE market_id = $1
				`, *marketID, *prevThreshold, actorID, reason)
			}
			if err != nil {
				return MarketThresholdsView{}, err
			}
			if _, err := tx.Exec(ctx, `
				INSERT INTO football.market_threshold_audit_events (
					scope, market_id, action, previous_threshold_pct, new_threshold_pct,
					previous_effective_pct, new_effective_pct, actor_id, change_reason,
					restored_from_event_id, affected_markets_count
				)
				VALUES ('MARKET_OVERRIDE', $1, 'RESTORE_THRESHOLD', $2, $3, $4, $3, $5, $6, $7::uuid, 1)
			`, *marketID, currentThreshold, *prevThreshold, currentEffective, actorID, reason, req.EventID); err != nil {
				return MarketThresholdsView{}, err
			}
		}
	default:
		return MarketThresholdsView{}, errors.New("only global default and individual market threshold events can be restored")
	}

	if err := stageThresholdChangeProductEvents(ctx, tx); err != nil {
		return MarketThresholdsView{}, err
	}
	view, err := store.buildMarketThresholdsView(ctx, tx, 50)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return MarketThresholdsView{}, err
	}
	return view, nil
}

func (store *PostgresProductStore) UpdateRecommendedMinOdds(
	ctx context.Context,
	req UpdateRecommendedMinOddsRequest,
	actor string,
) (MarketThresholdsView, error) {
	minOdds, err := validateRecommendedMinOdds(req.MinOdds)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	actorID := formatThresholdActor(actor)
	reason := formatOptionalReason(req.Reason)

	tx, err := store.pool.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.Serializable})
	if err != nil {
		return MarketThresholdsView{}, err
	}
	defer func() { _ = tx.Rollback(context.Background()) }()

	var currentVersion int64
	err = tx.QueryRow(ctx, `
		SELECT version
		FROM football.market_threshold_global_settings
		WHERE singleton = true
		FOR UPDATE
	`).Scan(&currentVersion)
	if err != nil {
		return MarketThresholdsView{}, productQueryError(err)
	}
	if req.ExpectedVersion > 0 && req.ExpectedVersion != currentVersion {
		return MarketThresholdsView{}, errConflict
	}

	_, err = tx.Exec(ctx, `
		UPDATE football.market_threshold_global_settings
		SET min_recommended_odds = $1,
		    version = version + 1,
		    updated_at = now(),
		    updated_by = $2,
		    change_reason = $3
		WHERE singleton = true
	`, minOdds, actorID, reason)
	if err != nil {
		return MarketThresholdsView{}, err
	}

	if err := stageThresholdChangeProductEvents(ctx, tx); err != nil {
		return MarketThresholdsView{}, err
	}
	view, err := store.buildMarketThresholdsView(ctx, tx, 50)
	if err != nil {
		return MarketThresholdsView{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return MarketThresholdsView{}, err
	}
	return view, nil
}
