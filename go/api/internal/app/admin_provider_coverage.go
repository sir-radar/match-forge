package app

import (
	"context"
	"encoding/json"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

type ProviderCoverageFilter struct {
	Provider    string
	FromDate    string
	ToDate      string
	Country     string
	Competition string
	GapType     string
	Status      string
	Sort        string
	Page        int
	PageSize    int
}

type ProviderCapabilitySummary struct {
	Code                string          `json:"code"`
	Name                string          `json:"name"`
	SourceType          string          `json:"source_type"`
	FetchPermission     string          `json:"fetch_permission"`
	CanonicalPermission string          `json:"canonical_permission"`
	Permitted           bool            `json:"permitted"`
	Capabilities        map[string]bool `json:"capabilities"`
}

type ProviderCoverageOverviewRow struct {
	Provider                string     `json:"provider"`
	Name                    string     `json:"name"`
	Permitted               bool       `json:"permitted"`
	FetchPermission         string     `json:"fetch_permission"`
	CanonicalPermission     string     `json:"canonical_permission"`
	SourceCount             *int       `json:"source_count"`
	AcquiredCount           int        `json:"acquired_count"`
	MappedCount             int        `json:"mapped_count"`
	ReferenceCanonicalCount int        `json:"reference_canonical_count"`
	CanonicalMappedCount    int        `json:"canonical_mapped_count"`
	CanonicalMissingCount   int        `json:"canonical_missing_count"`
	RecoverableGaps         int        `json:"recoverable_gaps"`
	BlockedCount            int        `json:"blocked_count"`
	UnknownCount            int        `json:"unknown_count"`
	UnsupportedCount        int        `json:"unsupported_count"`
	CompetitionTotal        int        `json:"competition_total"`
	CompetitionMapped       int        `json:"competition_mapped"`
	IncorrectMappingCount   int        `json:"incorrect_mapping_count"`
	RecoveredCount          int        `json:"recovered_count"`
	AcquisitionPct          *float64   `json:"acquisition_pct"`
	MappingPct              *float64   `json:"mapping_pct"`
	ReferenceCoveragePct    *float64   `json:"reference_coverage_pct"`
	LastAuditAt             *time.Time `json:"last_audit_at"`
	LastDurationSeconds     *float64   `json:"last_duration_seconds"`
}

type AllProvidersCoverageSummary struct {
	ReferenceCanonicalCount int      `json:"reference_canonical_count"`
	AnyProviderMappedCount  int      `json:"any_provider_mapped_count"`
	UnmappedCanonicalCount  int      `json:"unmapped_canonical_count"`
	ReferenceCoveragePct    *float64 `json:"reference_coverage_pct"`
	ProvidersCount          int      `json:"providers_count"`
	OpenGapsCount           int      `json:"open_gaps_count"`
	RecoveredCount          int      `json:"recovered_count"`
}

type ProviderCoverageGapItem struct {
	GapID                 string          `json:"gap_id"`
	ProviderCode          string          `json:"provider_code"`
	GapKey                string          `json:"gap_key"`
	EntityKind            string          `json:"entity_kind"`
	GapType               string          `json:"gap_type"`
	Matchday              *string         `json:"matchday"`
	Country               *string         `json:"country"`
	CompetitionName       *string         `json:"competition_name"`
	FixtureStatus         *string         `json:"fixture_status"`
	CanonicalFixtureID    *string         `json:"canonical_fixture_id"`
	ProviderMatchID       *string         `json:"provider_match_id"`
	ProviderCompetitionID *string         `json:"provider_competition_id"`
	Status                string          `json:"status"`
	FailureReason         string          `json:"failure_reason"`
	NextAction            string          `json:"next_action"`
	Evidence              json.RawMessage `json:"evidence"`
	AttemptedMethods      []string        `json:"attempted_methods"`
	AttemptCount          int             `json:"attempt_count"`
	RetryEligible         bool            `json:"retry_eligible"`
	NextAttemptAt         *time.Time      `json:"next_attempt_at"`
	FirstSeenAt           time.Time       `json:"first_seen_at"`
	LastSeenAt            time.Time       `json:"last_seen_at"`
	ResolvedAt            *time.Time      `json:"resolved_at"`
}

type ProviderCoverageKnowledgeItem struct {
	KnowledgeID      string          `json:"knowledge_id"`
	ProviderCode     string          `json:"provider_code"`
	Kind             string          `json:"kind"`
	ScopeKey         string          `json:"scope_key"`
	ScopeKind        string          `json:"scope_kind"`
	Payload          json.RawMessage `json:"payload"`
	Evidence         json.RawMessage `json:"evidence"`
	Status           string          `json:"status"`
	RequalifiedCount int             `json:"requalified_count"`
	RecoveredCount   int             `json:"recovered_count"`
	UpdatedAt        time.Time       `json:"updated_at"`
}

type ProviderCoverageResponse struct {
	Checkpoint string                      `json:"checkpoint,omitempty"`
	Scope      map[string]any              `json:"scope"`
	Providers  []ProviderCapabilitySummary `json:"providers"`
	Overview   struct {
		AllProviders AllProvidersCoverageSummary   `json:"all_providers"`
		Providers    []ProviderCoverageOverviewRow `json:"providers"`
	} `json:"overview"`
	Gaps struct {
		Total    int                       `json:"total"`
		Page     int                       `json:"page"`
		PageSize int                       `json:"page_size"`
		Items    []ProviderCoverageGapItem `json:"items"`
	} `json:"gaps"`
	Activity struct {
		StatusCounts map[string]int `json:"status_counts"`
		RecentRuns   []SyncRun      `json:"recent_runs"`
	} `json:"activity"`
	Improvements []ProviderCoverageKnowledgeItem `json:"improvements"`
}

type providerCoverageReader interface {
	ProviderCoverage(context.Context, ProviderCoverageFilter) (ProviderCoverageResponse, error)
}

func appendProviderCoverageArgs(args []string, request SyncRequest) []string {
	if request.HistoryProvider != "" {
		args = append(args, "--provider", request.HistoryProvider)
	}
	if request.FromDate != "" {
		args = append(args, "--from-date", request.FromDate)
	}
	if request.Date != "" {
		args = append(args, "--date", request.Date)
	}
	if request.Country != "" && request.Type == SyncProviderCoverageAudit {
		args = append(args, "--country", request.Country)
	}
	if request.Competition != "" && request.Type == SyncProviderCoverageAudit {
		args = append(args, "--competition", request.Competition)
	}
	return args
}

func parseProviderCoverageFilter(request *http.Request) ProviderCoverageFilter {
	q := request.URL.Query()
	now := time.Now().UTC()
	fromDate := strings.TrimSpace(q.Get("from_date"))
	toDate := strings.TrimSpace(q.Get("to_date"))
	if fromDate == "" {
		fromDate = now.AddDate(0, 0, -7).Format("2006-01-02")
	}
	if toDate == "" {
		toDate = now.Format("2006-01-02")
	}
	provider := strings.TrimSpace(q.Get("provider"))
	if provider == "" {
		provider = "all"
	}
	page, _ := strconv.Atoi(q.Get("page"))
	if page < 1 {
		page = 1
	}
	pageSize, _ := strconv.Atoi(q.Get("page_size"))
	if pageSize < 1 || pageSize > 100 {
		pageSize = 25
	}
	return ProviderCoverageFilter{
		Provider:    provider,
		FromDate:    fromDate,
		ToDate:      toDate,
		Country:     strings.TrimSpace(q.Get("country")),
		Competition: strings.TrimSpace(q.Get("competition")),
		GapType:     strings.TrimSpace(q.Get("gap_type")),
		Status:      strings.TrimSpace(q.Get("status")),
		Sort:        strings.TrimSpace(q.Get("sort")),
		Page:        page,
		PageSize:    pageSize,
	}
}

func (application *App) getProviderCoverage(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	reader, ok := application.syncRunner.(providerCoverageReader)
	if !ok {
		application.writeSyncError(response, errProductUnavailable)
		return
	}
	filter := parseProviderCoverageFilter(request)
	payload, err := reader.ProviderCoverage(request.Context(), filter)
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	payload.Checkpoint = application.eventCheckpoint(request.Context(), adminSyncScope)
	application.writeJSON(response, http.StatusOK, payload)
}

func (runner *CommandSyncRunner) ProviderCoverage(
	ctx context.Context, filter ProviderCoverageFilter,
) (ProviderCoverageResponse, error) {
	var out ProviderCoverageResponse
	out.Scope = map[string]any{
		"provider":    filter.Provider,
		"from_date":   filter.FromDate,
		"to_date":     filter.ToDate,
		"timezone":    "UTC",
		"snapshot_at": time.Now().UTC(),
	}
	out.Gaps.Page = filter.Page
	out.Gaps.PageSize = filter.PageSize
	out.Gaps.Items = []ProviderCoverageGapItem{}
	out.Activity.StatusCounts = map[string]int{}
	out.Activity.RecentRuns = []SyncRun{}
	out.Improvements = []ProviderCoverageKnowledgeItem{}

	tx, err := runner.pool.BeginTx(ctx, pgx.TxOptions{
		IsoLevel:   pgx.RepeatableRead,
		AccessMode: pgx.ReadOnly,
	})
	if err != nil {
		return out, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	for _, read := range []func(context.Context, pgx.Tx, ProviderCoverageFilter, *ProviderCoverageResponse) error{
		readCoverageProviders, readCoverageTotals, readCoverageOverview, readCoverageGaps,
		readCoverageGapStatuses, readCoverageRecentRuns, readCoverageImprovements,
	} {
		if err := read(ctx, tx, filter, &out); err != nil {
			return out, err
		}
	}
	return out, tx.Commit(ctx)
}

// percentOf returns part as a percentage of whole, or nil when there is no whole.
func percentOf(part, whole int) *float64 {
	if whole <= 0 {
		return nil
	}
	pct := float64(part) * 100.0 / float64(whole)
	return &pct
}

func readCoverageProviders(
	ctx context.Context, tx pgx.Tx, _ ProviderCoverageFilter, out *ProviderCoverageResponse,
) error {
	rows, err := tx.Query(ctx, `
		SELECT p.code, p.name, p.source_type,
		       fp.level AS fetch_level, cp.level AS canonical_level
		FROM football.providers p
		CROSS JOIN LATERAL football.provider_permission(p.code, 'FETCH', NULL, '{}'::jsonb) fp
		CROSS JOIN LATERAL football.provider_permission(p.code, 'CANONICAL', NULL, '{}'::jsonb) cp
		WHERE p.code !~ '^provider_(sprint2_)?[0-9a-f]{32}$'
		ORDER BY (p.code = 'soccerway') DESC, p.code`)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var item ProviderCapabilitySummary
		if err := rows.Scan(&item.Code, &item.Name, &item.SourceType, &item.FetchPermission, &item.CanonicalPermission); err != nil {
			return err
		}
		item.Permitted = fetchPermitted(item.FetchPermission) && item.CanonicalPermission == "FULL"
		item.Capabilities = map[string]bool{
			"coverage_audit": true,
			"gap_repair":     item.Permitted && (item.Code == "soccerway" || item.Code == "fotmob"),
			"retry_mappings": item.Permitted,
		}
		out.Providers = append(out.Providers, item)
	}
	return rows.Err()
}

func readCoverageTotals(
	ctx context.Context, tx pgx.Tx, filter ProviderCoverageFilter, out *ProviderCoverageResponse,
) error {
	if err := tx.QueryRow(ctx, `
		SELECT count(DISTINCT f.fixture_id),
		       count(DISTINCT f.fixture_id) FILTER (WHERE EXISTS (
		           SELECT 1 FROM football.match_provider_mappings m
		           WHERE m.match_id = f.fixture_id AND m.valid_to IS NULL
		       ))
		FROM football.product_effective_fixtures f
		WHERE (f.kickoff_at AT TIME ZONE 'UTC')::date BETWEEN $1::date AND $2::date`,
		filter.FromDate, filter.ToDate,
	).Scan(&out.Overview.AllProviders.ReferenceCanonicalCount, &out.Overview.AllProviders.AnyProviderMappedCount); err != nil {
		return err
	}
	out.Overview.AllProviders.ProvidersCount = len(out.Providers)
	out.Overview.AllProviders.UnmappedCanonicalCount = max(
		0, out.Overview.AllProviders.ReferenceCanonicalCount-out.Overview.AllProviders.AnyProviderMappedCount,
	)
	out.Overview.AllProviders.ReferenceCoveragePct = percentOf(
		out.Overview.AllProviders.AnyProviderMappedCount, out.Overview.AllProviders.ReferenceCanonicalCount,
	)
	return nil
}

func readCoverageOverview(
	ctx context.Context, tx pgx.Tx, filter ProviderCoverageFilter, out *ProviderCoverageResponse,
) error {
	rows, err := tx.Query(ctx, `
		WITH prov AS (
			SELECT p.id, p.code, p.name,
			       fp.level AS fetch_level, cp.level AS canonical_level
			FROM football.providers p
			CROSS JOIN LATERAL football.provider_permission(p.code, 'FETCH', NULL, '{}'::jsonb) fp
			CROSS JOIN LATERAL football.provider_permission(p.code, 'CANONICAL', NULL, '{}'::jsonb) cp
			WHERE p.code !~ '^provider_(sprint2_)?[0-9a-f]{32}$'
			  AND ($3 = 'all' OR p.code = $3)
		),
		ref AS (
			SELECT prov.code,
			       count(DISTINCT f.fixture_id) AS ref_total,
			       count(DISTINCT f.fixture_id) FILTER (WHERE m.match_id IS NOT NULL) AS canon_mapped,
			       count(DISTINCT f.competition_id) AS comp_total,
			       count(DISTINCT f.competition_id) FILTER (WHERE cm.competition_id IS NOT NULL) AS comp_mapped
			FROM prov
			CROSS JOIN football.product_effective_fixtures f
			LEFT JOIN football.match_provider_mappings m
			  ON m.match_id = f.fixture_id AND m.provider_id = prov.id AND m.valid_to IS NULL
			LEFT JOIN football.competition_provider_mappings cm
			  ON cm.competition_id = f.competition_id AND cm.provider_id = prov.id AND cm.valid_to IS NULL
			WHERE (f.kickoff_at AT TIME ZONE 'UTC')::date BETWEEN $1::date AND $2::date
			GROUP BY prov.code
		),
		obs AS (
			SELECT o.provider_code,
			       count(DISTINCT o.provider_match_id) AS acquired,
			       count(DISTINCT o.provider_match_id) FILTER (
			           WHERE d.disposition IN ('AUTO_ACCEPTED', 'MANUAL_ACCEPTED')
			       ) AS mapped,
			       count(DISTINCT o.provider_match_id) FILTER (
			           WHERE d.disposition = 'CONTRADICTORY'
			       ) AS incorrect
			FROM football.product_provider_fixture_observations o
			LEFT JOIN football.native_latest_mapping_decisions d
			  ON d.provider_code = o.provider_code AND d.provider_match_id = o.provider_match_id
			WHERE (o.kickoff_at AT TIME ZONE 'UTC')::date BETWEEN $1::date AND $2::date
			GROUP BY o.provider_code
		),
		gaps AS (
			SELECT provider_code,
			       count(*) FILTER (WHERE resolved_at IS NULL AND status IN ('QUEUED','INVESTIGATING','RETRYING','AWAITING_EVIDENCE')) AS recoverable,
			       count(*) FILTER (WHERE resolved_at IS NULL AND status = 'BLOCKED') AS blocked,
			       count(*) FILTER (WHERE resolved_at IS NULL AND status = 'COVERAGE_UNKNOWN') AS unknown_cnt,
			       count(*) FILTER (WHERE resolved_at IS NULL AND status = 'CONFIRMED_NOT_COVERED') AS unsupported_cnt,
			       count(*) FILTER (WHERE status = 'RECOVERED' AND (matchday IS NULL OR matchday BETWEEN $1::date AND $2::date)) AS recovered
			FROM football.product_provider_coverage_gaps
			WHERE matchday IS NULL OR matchday BETWEEN $1::date AND $2::date
			GROUP BY provider_code
		),
		audits AS (
			SELECT DISTINCT ON (provider_code) provider_code, finished_at, duration_seconds
			FROM football.product_provider_coverage_audits
			WHERE status = 'SUCCEEDED'
			ORDER BY provider_code, finished_at DESC
		)
		SELECT prov.code, prov.name, prov.fetch_level, prov.canonical_level,
		       COALESCE(obs.acquired, 0), COALESCE(obs.mapped, 0), COALESCE(obs.incorrect, 0),
		       COALESCE(ref.ref_total, 0), COALESCE(ref.canon_mapped, 0),
		       COALESCE(ref.comp_total, 0), COALESCE(ref.comp_mapped, 0),
		       COALESCE(gaps.recoverable, 0), COALESCE(gaps.blocked, 0),
		       COALESCE(gaps.unknown_cnt, 0), COALESCE(gaps.unsupported_cnt, 0),
		       COALESCE(gaps.recovered, 0),
		       audits.finished_at, audits.duration_seconds
		FROM prov
		LEFT JOIN ref ON ref.code = prov.code
		LEFT JOIN obs ON obs.provider_code = prov.code
		LEFT JOIN gaps ON gaps.provider_code = prov.code
		LEFT JOIN audits ON audits.provider_code = prov.code
		ORDER BY (prov.code = 'soccerway') DESC, prov.code`,
		filter.FromDate, filter.ToDate, filter.Provider,
	)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var row ProviderCoverageOverviewRow
		if err := rows.Scan(
			&row.Provider, &row.Name, &row.FetchPermission, &row.CanonicalPermission,
			&row.AcquiredCount, &row.MappedCount, &row.IncorrectMappingCount,
			&row.ReferenceCanonicalCount, &row.CanonicalMappedCount,
			&row.CompetitionTotal, &row.CompetitionMapped,
			&row.RecoverableGaps, &row.BlockedCount,
			&row.UnknownCount, &row.UnsupportedCount, &row.RecoveredCount,
			&row.LastAuditAt, &row.LastDurationSeconds,
		); err != nil {
			return err
		}
		row.Permitted = fetchPermitted(row.FetchPermission) && row.CanonicalPermission == "FULL"
		row.CanonicalMissingCount = max(0, row.ReferenceCanonicalCount-row.CanonicalMappedCount)
		row.MappingPct = percentOf(row.MappedCount, row.AcquiredCount)
		row.ReferenceCoveragePct = percentOf(row.CanonicalMappedCount, row.ReferenceCanonicalCount)
		out.Overview.AllProviders.OpenGapsCount += row.RecoverableGaps + row.BlockedCount + row.UnknownCount
		out.Overview.AllProviders.RecoveredCount += row.RecoveredCount
		out.Overview.Providers = append(out.Overview.Providers, row)
	}
	return rows.Err()
}

func readCoverageGaps(
	ctx context.Context, tx pgx.Tx, filter ProviderCoverageFilter, out *ProviderCoverageResponse,
) error {
	offset := (filter.Page - 1) * filter.PageSize
	orderBy := "last_seen_at DESC, gap_id"
	if filter.Sort == "matchday_asc" {
		orderBy = "matchday ASC NULLS LAST, last_seen_at DESC"
	} else if filter.Sort == "attempts_desc" {
		orderBy = "attempt_count DESC, last_seen_at DESC"
	}
	rows, err := tx.Query(ctx, `
		SELECT gap_id::text, provider_code, gap_key, entity_kind, gap_type,
		       matchday::text, country, competition_name, fixture_status,
		       canonical_fixture_id::text, provider_match_id, provider_competition_id,
		       status, failure_reason, next_action, evidence, attempted_methods,
		       attempt_count, retry_eligible, next_attempt_at,
		       first_seen_at, last_seen_at, resolved_at, count(*) OVER ()
		FROM football.product_provider_coverage_gaps
		WHERE ($1 = 'all' OR provider_code = $1)
		  AND (matchday IS NULL OR matchday BETWEEN $2::date AND $3::date)
		  AND ($4 = '' OR COALESCE(country, '') ILIKE $4)
		  AND ($5 = '' OR COALESCE(competition_name, '') ILIKE '%' || $5 || '%')
		  AND ($6 = '' OR gap_type = $6)
		  AND ($7 = '' OR status = $7)
		ORDER BY `+orderBy+`
		LIMIT $8 OFFSET $9`,
		filter.Provider, filter.FromDate, filter.ToDate,
		filter.Country, filter.Competition, filter.GapType, filter.Status,
		filter.PageSize, offset,
	)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var item ProviderCoverageGapItem
		var total int
		if err := rows.Scan(
			&item.GapID, &item.ProviderCode, &item.GapKey, &item.EntityKind, &item.GapType,
			&item.Matchday, &item.Country, &item.CompetitionName, &item.FixtureStatus,
			&item.CanonicalFixtureID, &item.ProviderMatchID, &item.ProviderCompetitionID,
			&item.Status, &item.FailureReason, &item.NextAction, &item.Evidence, &item.AttemptedMethods,
			&item.AttemptCount, &item.RetryEligible, &item.NextAttemptAt,
			&item.FirstSeenAt, &item.LastSeenAt, &item.ResolvedAt, &total,
		); err != nil {
			return err
		}
		out.Gaps.Total = total
		out.Gaps.Items = append(out.Gaps.Items, item)
	}
	return rows.Err()
}

func readCoverageGapStatuses(
	ctx context.Context, tx pgx.Tx, filter ProviderCoverageFilter, out *ProviderCoverageResponse,
) error {
	rows, err := tx.Query(ctx, `
		SELECT status, count(*)
		FROM football.product_provider_coverage_gaps
		WHERE ($1 = 'all' OR provider_code = $1)
		  AND (matchday IS NULL OR matchday BETWEEN $2::date AND $3::date)
		GROUP BY status`, filter.Provider, filter.FromDate, filter.ToDate,
	)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var st string
		var cnt int
		if err := rows.Scan(&st, &cnt); err != nil {
			return err
		}
		out.Activity.StatusCounts[st] = cnt
	}
	return rows.Err()
}

func readCoverageRecentRuns(
	ctx context.Context, tx pgx.Tx, _ ProviderCoverageFilter, out *ProviderCoverageResponse,
) error {
	rows, err := tx.Query(ctx, syncRunSelect+`
		WHERE sync_type IN ('PROVIDER_COVERAGE_AUDIT','COVERAGE_GAP_REPAIR','RETRY_RECOVERABLE_MAPPINGS','SOCCERWAY_FIXTURES')
		ORDER BY requested_at DESC, run_id DESC
		LIMIT 15`)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		run, err := scanSyncRun(rows)
		if err != nil {
			return err
		}
		out.Activity.RecentRuns = append(out.Activity.RecentRuns, run)
	}
	return rows.Err()
}

func readCoverageImprovements(
	ctx context.Context, tx pgx.Tx, filter ProviderCoverageFilter, out *ProviderCoverageResponse,
) error {
	rows, err := tx.Query(ctx, `
		SELECT knowledge_id::text, provider_code, kind, scope_key, scope_kind,
		       payload, evidence, status, requalified_count, recovered_count, updated_at
		FROM football.product_provider_discovery_knowledge
		WHERE $1 = 'all' OR provider_code = $1
		ORDER BY updated_at DESC
		LIMIT 50`, filter.Provider,
	)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var item ProviderCoverageKnowledgeItem
		if err := rows.Scan(
			&item.KnowledgeID, &item.ProviderCode, &item.Kind, &item.ScopeKey, &item.ScopeKind,
			&item.Payload, &item.Evidence, &item.Status, &item.RequalifiedCount, &item.RecoveredCount, &item.UpdatedAt,
		); err != nil {
			return err
		}
		out.Improvements = append(out.Improvements, item)
	}
	return rows.Err()
}
