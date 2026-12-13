package app

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgtype"
)

// Official Sources (Admin → Data Sync → Official Sources) manages the durable
// official-source registry. Network inspection, acquisition and discovery run
// as OFFICIAL_SOURCES sync runs in Python; this file validates requests, records
// lifecycle decisions and reports state. Nothing here writes football data.

var (
	officialCode           = regexp.MustCompile(`^[a-z][a-z0-9_]{0,62}$`)
	officialCountryCode    = regexp.MustCompile(`^[A-Z]{2}$`)
	officialSourceCompCode = regexp.MustCompile(`^[A-Za-z0-9._-]{1,40}$`)
	officialSlugSeparator  = regexp.MustCompile(`[^a-z0-9]+`)
	officialStatusFilter   = regexp.MustCompile(`^[A-Z_]{3,40}$`)
	officialPublicHostname = regexp.MustCompile(`^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$`)
	errOfficialConflict    = errors.New("official source changed or the action is unavailable in its current state")
)

var officialRegions = map[string]bool{"GLOBAL": true, "EUROPE": true, "AFRICA": true, "AMERICAS": true, "ASIA": true, "OCEANIA": true}
var officialScoreBases = map[string]bool{"REGULATION_90": true, "EXTRA_TIME": true, "PENALTY_SHOOTOUT": true}
var officialRunnable = map[string]bool{"ADMITTED": true, "ENABLED": true, "PAUSED": true}

// officialTransitions lists the states each lifecycle action may start from.
// "*" means any state except RETIRED. The registry CHECK constraints enforce
// admission evidence independently of this table.
type officialTransition struct {
	from     map[string]bool
	to       string
	approval bool
	confirm  bool
}

var officialTransitions = map[string]officialTransition{
	"inspect":  {from: states("DISCOVERED", "INSPECTION_REQUIRED", "ACCESS_RESTRICTED", "EXTRACTABLE", "MAPPING_REQUIRED", "ADAPTER_REQUIRED", "ADMITTED", "ENABLED", "PAUSED")},
	"map":      {from: states("DISCOVERED", "INSPECTION_REQUIRED", "EXTRACTABLE", "MAPPING_REQUIRED", "ADAPTER_REQUIRED", "ADMITTED", "PAUSED"), approval: true},
	"admit":    {from: states("EXTRACTABLE"), to: "ADMITTED", approval: true, confirm: true},
	"enable":   {from: states("ADMITTED"), to: "ENABLED", approval: true},
	"schedule": {from: states("ENABLED", "PAUSED", "ADMITTED"), approval: true},
	"pause":    {from: states("ENABLED"), to: "PAUSED", approval: true},
	"resume":   {from: states("PAUSED"), to: "ENABLED", approval: true},
	"run":      {from: officialRunnable, approval: true},
	"backfill": {from: officialRunnable, approval: true},
	"reject":   {from: states("DISCOVERED", "INSPECTION_REQUIRED", "ACCESS_RESTRICTED", "EXTRACTABLE", "MAPPING_REQUIRED", "ADAPTER_REQUIRED", "BLOCKED"), to: "REJECTED", approval: true, confirm: true},
	"retire":   {from: states("*"), to: "RETIRED", approval: true, confirm: true},
	"reopen":   {from: states("REJECTED", "RETIRED", "BLOCKED", "ACCESS_RESTRICTED", "ADAPTER_REQUIRED"), to: "INSPECTION_REQUIRED", approval: true},
	// Records the verified kickoff timezone and re-extracts retained snapshots.
	"timezone": {from: states("*"), approval: true},
}

var officialActionLabels = map[string]string{
	"inspect": "Inspect", "map": "Map competition", "admit": "Admit", "enable": "Enable schedule",
	"schedule": "Change schedule", "pause": "Pause", "resume": "Resume", "run": "Run now",
	"backfill": "Historical backfill", "reject": "Reject", "retire": "Retire", "reopen": "Reopen",
	"timezone": "Set kickoff timezone",
}

func states(values ...string) map[string]bool {
	result := map[string]bool{}
	for _, value := range values {
		result[value] = true
	}
	return result
}

func (transition officialTransition) allows(status string) bool {
	if transition.from["*"] {
		return status != "RETIRED"
	}
	return transition.from[status]
}

type officialActionGuidance struct {
	Action   string `json:"action"`
	Label    string `json:"label"`
	Enabled  bool   `json:"enabled"`
	Reason   string `json:"reason,omitempty"`
	Approval bool   `json:"requires_owner_approval"`
	Confirm  bool   `json:"requires_confirmation"`
}

type officialScopeState struct {
	Status        string
	Adapter       *string
	CompetitionID *string
	ScoreBasis    *string
	Evidence      []string
	Interval      *int
	Revision      int
	Active        bool
}

// officialActions explains, for each action, whether the backend would accept
// it now. The browser renders this guidance and never infers eligibility.
func officialActions(state officialScopeState) []officialActionGuidance {
	order := []string{"inspect", "map", "timezone", "admit", "enable", "schedule", "pause", "resume", "run", "backfill", "reopen", "reject", "retire"}
	result := make([]officialActionGuidance, 0, len(order))
	for _, action := range order {
		transition := officialTransitions[action]
		guidance := officialActionGuidance{Action: action, Label: officialActionLabels[action], Approval: transition.approval, Confirm: transition.confirm}
		guidance.Reason = officialBlockedReason(action, transition, state)
		guidance.Enabled = guidance.Reason == ""
		result = append(result, guidance)
	}
	return result
}

// officialJobActions start a job, so they wait for a queued or running one.
var officialJobActions = map[string]bool{"inspect": true, "map": true, "run": true, "backfill": true, "timezone": true}

// officialBlockedReason is why the backend would refuse the action now, or "".
func officialBlockedReason(action string, transition officialTransition, state officialScopeState) string {
	switch {
	case !transition.allows(state.Status):
		return officialStateReason(action, state.Status)
	case action == "admit":
		return officialAdmitReason(state)
	case officialJobActions[action] && state.Active:
		return "A job for this scope is already queued or running"
	}
	return ""
}

func officialAdmitReason(state officialScopeState) string {
	switch {
	case state.Adapter == nil:
		return "Inspect the resource first; admission needs a supported adapter"
	case state.CompetitionID == nil:
		return "Map the scope to a MatchForge competition first"
	case state.ScoreBasis == nil:
		return "Record the score basis the publisher reports first"
	case len(state.Evidence) == 0:
		return "Add official ownership or resource evidence first"
	}
	return ""
}

func officialStateReason(action, status string) string {
	switch action {
	case "admit":
		return "Only an EXTRACTABLE scope can be admitted; this one is " + status
	case "run", "backfill":
		return "Only admitted scopes can be acquired; this one is " + status
	case "enable":
		return "Only an ADMITTED scope can be scheduled; this one is " + status
	case "pause":
		return "Only an ENABLED scope can be paused"
	case "resume":
		return "Only a PAUSED scope can be resumed"
	default:
		return "Not available while the scope is " + status
	}
}

// --- Gate -------------------------------------------------------------------

type officialGate struct {
	Programme      string `json:"programme"`
	G1             string `json:"gate_g1"`
	G2             string `json:"gate_g2"`
	CanonicalWrite string `json:"canonical_writes"`
	Reason         string `json:"reason"`
}

func readOfficialGate(repoRoot string) officialGate {
	gate := officialGate{G1: "UNKNOWN", G2: "NOT_STARTED", CanonicalWrite: "GATED"}
	var status struct {
		Federation struct {
			Programme string `json:"programme"`
			G1        string `json:"gate_g1"`
			G2        string `json:"gate_g2"`
		} `json:"official_source_federation"`
	}
	payload, err := os.ReadFile(filepath.Join(repoRoot, "docs", "project-status.json"))
	if err == nil && json.Unmarshal(payload, &status) == nil {
		gate.Programme = status.Federation.Programme
		gate.G1 = valueOrDefault(status.Federation.G1, "NOT_STARTED")
		gate.G2 = valueOrDefault(status.Federation.G2, "NOT_STARTED")
	}
	if gate.G1 == "PASS" && gate.G2 == "PASS" {
		gate.CanonicalWrite, gate.Reason = "ALLOWED", "G1 and G2 passed"
		return gate
	}
	gate.Reason = "Official results are collected and parsed, but cannot correct or add canonical results until G1 and G2 pass (G1 " +
		gate.G1 + ", G2 " + gate.G2 + ")."
	return gate
}

// --- Reads ------------------------------------------------------------------

func (application *App) officialSourceStore() (*PostgresProductStore, *CommandSyncRunner, bool) {
	store, storeOK := application.product.(*PostgresProductStore)
	runner, runnerOK := application.syncRunner.(*CommandSyncRunner)
	return store, runner, storeOK && runnerOK
}

// officialScopeRuns adds the latest acquisition run, consecutive failures and
// the next scheduled time to each scope row aliased s. Every scope shares one daily
// slot (officialDailySlot): a success closes the scope until a later day's slot, and
// only a scope that failed in today's slot is retried, twice, before tomorrow.
// schedule_interval_hours above 24 skips whole days.
var officialScopeRuns = `
	LEFT JOIN LATERAL (
		SELECT run_id, status, requested_at, finished_at, error_message
		FROM football.product_sync_runs r
		WHERE r.sync_type='OFFICIAL_SOURCES' AND r.parameters->>'source_operation' IN ('sync','inspect')
		  AND r.parameters->>'source'=s.publisher_code AND r.parameters->>'official_scope'=s.scope_code
		ORDER BY requested_at DESC LIMIT 1) last_run ON true
	LEFT JOIN LATERAL (
		SELECT max(requested_at) AS requested_at FROM football.product_sync_runs r
		WHERE r.sync_type='OFFICIAL_SOURCES' AND r.parameters->>'source_operation'='sync'
		  AND r.parameters->>'source'=s.publisher_code AND r.parameters->>'official_scope'=s.scope_code
		  AND r.status='SUCCEEDED') last_success ON true
	LEFT JOIN LATERAL (
		SELECT count(*)::int AS failures, max(requested_at) AS requested_at
		FROM football.product_sync_runs r
		WHERE r.sync_type='OFFICIAL_SOURCES' AND r.parameters->>'source_operation'='sync'
		  AND r.parameters->>'source'=s.publisher_code AND r.parameters->>'official_scope'=s.scope_code
		  AND r.status IN ('FAILED','CANCELLED')
		  AND r.requested_at > coalesce(last_success.requested_at, '-infinity')) failed ON true
	CROSS JOIN LATERAL (SELECT ` + officialDailySlot("statement_timestamp()") + ` AS opened_at,
		` + officialDailySlot("last_success.requested_at") + `
			+ make_interval(days => greatest(1, ceil(s.schedule_interval_hours / 24.0)::int)) AS after_success) slot
	LEFT JOIN LATERAL (
		SELECT count(*)::int AS failures
		FROM football.product_sync_runs r
		WHERE r.sync_type='OFFICIAL_SOURCES' AND r.parameters->>'source_operation'='sync'
		  AND r.parameters->>'source'=s.publisher_code AND r.parameters->>'official_scope'=s.scope_code
		  AND r.status IN ('FAILED','CANCELLED')
		  AND r.requested_at >= greatest(slot.opened_at, last_success.requested_at)) today ON true
	CROSS JOIN LATERAL (SELECT CASE
		WHEN s.status<>'ENABLED' THEN NULL
		WHEN slot.after_success > statement_timestamp() THEN slot.after_success
		WHEN today.failures >= 3 THEN slot.opened_at + interval '1 day'
		WHEN today.failures > 0 THEN failed.requested_at + interval '30 minutes' * power(4, today.failures - 1)
		WHEN last_success.requested_at IS NULL AND failed.failures = 0 THEN s.updated_at
		ELSE slot.opened_at
	END AS next_due_at) due
	CROSS JOIN LATERAL (SELECT EXISTS (
		SELECT 1 FROM football.product_sync_run_lane_claims claim
		WHERE claim.lane='OFFICIAL_SOURCE:' || s.publisher_code || '/' || s.scope_code) AS active) lane`

type officialScopeFilter struct {
	Status    string
	Query     string
	Publisher string
	// Outcome is WORKING, REPAIRING, EXCEPTION or CLOSED (officialOutcome).
	Outcome string
	// Engine is the repair-engine digest this build carries.
	Engine   string
	Page     int
	PageSize int
}

func readOfficialFilter(request *http.Request) (officialScopeFilter, error) {
	query := request.URL.Query()
	filter := officialScopeFilter{
		Status: query.Get("status"), Query: strings.TrimSpace(query.Get("q")),
		Publisher: query.Get("publisher"), Page: 1, PageSize: 25,
	}
	if filter.Status != "" && !officialStatusFilter.MatchString(filter.Status) {
		return filter, errors.New("invalid status filter")
	}
	if filter.Publisher != "" && !officialCode.MatchString(filter.Publisher) {
		return filter, errors.New("invalid publisher filter")
	}
	filter.Outcome = query.Get("outcome")
	if filter.Outcome != "" && !officialOutcomes[filter.Outcome] {
		return filter, errors.New("invalid outcome filter")
	}
	if len(filter.Query) > 100 {
		return filter, errors.New("search is limited to 100 characters")
	}
	var err error
	if filter.Page, err = officialPageParameter(query, "page", 1, 0); err != nil {
		return filter, err
	}
	filter.PageSize, err = officialPageParameter(query, "page_size", 25, 100)
	return filter, err
}

// officialPageParameter reads a positive integer, at most limit when limit is set.
func officialPageParameter(query url.Values, key string, fallback, limit int) (int, error) {
	raw := query.Get(key)
	if raw == "" {
		return fallback, nil
	}
	value, err := strconv.Atoi(raw)
	if err != nil || value < 1 || (limit > 0 && value > limit) {
		return fallback, errors.New(key + " is out of range")
	}
	return value, nil
}

func (application *App) officialSources(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, runner, ok := application.officialSourceStore()
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	filter, err := readOfficialFilter(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	filter.Engine = officialRepairEngineDigest(runner.repoRoot)
	body, err := store.officialSourceOverview(request.Context(), filter)
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	body["gate"] = readOfficialGate(runner.repoRoot)
	body["catalog_file_sha256"] = officialCatalogDigest(runner.repoRoot)
	application.writeJSON(response, http.StatusOK, body)
}

func (store *PostgresProductStore) officialSourceOverview(ctx context.Context, filter officialScopeFilter) (map[string]any, error) {
	var counts, settings, options json.RawMessage
	var publishers int
	err := store.pool.QueryRow(ctx, `SELECT
		COALESCE((SELECT jsonb_object_agg(status, n) FROM (
			SELECT status, count(*) AS n FROM football.official_source_scopes GROUP BY status) c), '{}'),
		(SELECT count(*) FROM football.official_source_publishers),
		(SELECT COALESCE(jsonb_agg(jsonb_build_object('code', publisher_code, 'name', publisher_name)
			ORDER BY publisher_name, publisher_code), '[]') FROM football.official_source_publishers),
		(SELECT jsonb_build_object(
			'discovery_enabled', discovery_enabled, 'discovery_interval_hours', discovery_interval_hours,
			'discovery_max_candidates', discovery_max_candidates, 'catalog_sha256', catalog_sha256,
			'catalog_reconciled_at', catalog_reconciled_at,
			'discovery_last_run', (SELECT jsonb_build_object('run_id', run_id, 'status', status,
				'requested_at', requested_at, 'finished_at', finished_at, 'error_message', error_message,
				'summary', summary)
				FROM football.product_sync_runs WHERE sync_type='OFFICIAL_SOURCES'
				  AND parameters->>'source_operation'='discover' ORDER BY requested_at DESC LIMIT 1),
			'discovery_next_due_at', CASE WHEN discovery_enabled THEN coalesce((
				SELECT max(requested_at) FROM football.product_sync_runs WHERE sync_type='OFFICIAL_SOURCES'
				  AND parameters->>'source_operation'='discover') + make_interval(hours => discovery_interval_hours),
				statement_timestamp()) END)
		 FROM football.official_source_settings)`).Scan(&counts, &publishers, &options, &settings)
	if err != nil {
		return nil, err
	}
	automation, err := store.officialAutomation(ctx, filter.Engine)
	if err != nil {
		return nil, err
	}
	where := `WHERE ($1='' OR s.status=$1) AND ($2='' OR s.publisher_code=$2)
		AND ($3='' OR s.name ILIKE '%'||$3||'%' OR p.publisher_name ILIKE '%'||$3||'%'
		     OR s.scope_code ILIKE '%'||$3||'%' OR p.canonical_domain ILIKE '%'||$3||'%'
		     OR c.name ILIKE '%'||$3||'%')
		AND ($4='' OR ` + officialOutcome("$5") + `=$4)`
	var total int
	if err = store.pool.QueryRow(ctx, `SELECT count(*) FROM football.official_source_scopes s
		JOIN football.official_source_publishers p USING (publisher_code)
		LEFT JOIN football.product_competitions c USING (competition_id) `+where,
		filter.Status, filter.Publisher, filter.Query, filter.Outcome, filter.Engine).Scan(&total); err != nil {
		return nil, err
	}
	// The outcome is merged into the scope object, the first selected column.
	rows, err := store.pool.Query(ctx, `SELECT jsonb_build_object('outcome', `+officialOutcome("$5")+`) || `+officialScopeColumns+`
		FROM football.official_source_scopes s
		JOIN football.official_source_publishers p USING (publisher_code)
		LEFT JOIN football.product_competitions c USING (competition_id)
		`+officialScopeRuns+` `+where+`
		ORDER BY CASE s.status WHEN 'ENABLED' THEN 0 WHEN 'PAUSED' THEN 1 WHEN 'ADMITTED' THEN 2
		  WHEN 'EXTRACTABLE' THEN 3 WHEN 'MAPPING_REQUIRED' THEN 4 WHEN 'DISCOVERED' THEN 5 ELSE 6 END,
		  p.publisher_name, s.name
		LIMIT $6 OFFSET $7`,
		filter.Status, filter.Publisher, filter.Query, filter.Outcome, filter.Engine,
		filter.PageSize, (filter.Page-1)*filter.PageSize)
	if err != nil {
		return nil, err
	}
	scopes, err := scanOfficialScopes(rows)
	if err != nil {
		return nil, err
	}
	return map[string]any{
		"counts": counts, "publishers": publishers, "publisher_options": options, "settings": settings,
		"scopes": scopes, "total": total, "page": filter.Page, "page_size": filter.PageSize,
		"automation": automation,
	}, nil
}

const officialScopeColumns = `jsonb_build_object(
		'publisher_code', s.publisher_code, 'publisher_name', p.publisher_name,
		'publisher_origin', p.origin, 'canonical_domain', p.canonical_domain, 'region', p.region,
		'country_code', p.country_code, 'website', p.website, 'terms_url', p.terms_url,
		'scope_code', s.scope_code, 'name', s.name, 'url', s.url, 'status', s.status,
		'reason_code', s.reason_code, 'reason', s.reason, 'origin', s.origin,
		'evidence_urls', s.evidence_urls, 'adapter', s.adapter,
		'competition_id', s.competition_id, 'competition_name', c.name,
		'source_competition_code', s.source_competition_code, 'season_label', s.season_label,
		'score_basis', s.score_basis, 'schedule_interval_hours', s.schedule_interval_hours,
		'inspected_at', s.inspected_at, 'updated_at', s.updated_at, 'revision', s.revision,
		'discovery', s.discovery, 'diagnosis', s.inspection->'diagnosis',
		'next_attempt_at', s.inspection->>'next_attempt_at',
		'repair_failures', coalesce((s.inspection->>'failures')::int, 0),
		'candidate_resource', s.inspection->>'candidate_resource',
		'extraction', s.extraction, 'kickoff_timezone', s.kickoff_timezone, 'kickoff_timezone_evidence', s.kickoff_timezone_evidence,
		'last_run', CASE WHEN last_run.run_id IS NULL THEN NULL ELSE jsonb_build_object(
			'run_id', last_run.run_id, 'status', last_run.status, 'requested_at', last_run.requested_at,
			'finished_at', last_run.finished_at, 'error_message', last_run.error_message) END,
		'last_success_at', last_success.requested_at, 'consecutive_failures', failed.failures,
		'next_due_at', due.next_due_at, 'active', lane.active,
		'snapshots', (SELECT count(*) FROM football.official_source_snapshots o
			WHERE o.publisher_code=s.publisher_code AND o.scope_code=s.scope_code),
		'latest_acquisition', (SELECT jsonb_build_object('fixtures', o.fixtures, 'results', o.results,
			'acquired_at', o.acquired_at) FROM football.official_source_snapshots o
			WHERE o.publisher_code=s.publisher_code AND o.scope_code=s.scope_code
			ORDER BY o.acquired_at DESC LIMIT 1)),
	s.status, s.adapter, s.competition_id::text, s.score_basis, s.evidence_urls,
	s.schedule_interval_hours, s.revision, lane.active`

func scanOfficialScopes(rows pgx.Rows) ([]map[string]any, error) {
	defer rows.Close()
	scopes := []map[string]any{}
	for rows.Next() {
		var raw json.RawMessage
		var state officialScopeState
		if err := rows.Scan(&raw, &state.Status, &state.Adapter, &state.CompetitionID, &state.ScoreBasis,
			&state.Evidence, &state.Interval, &state.Revision, &state.Active); err != nil {
			return nil, err
		}
		var scope map[string]any
		if err := json.Unmarshal(raw, &scope); err != nil {
			return nil, err
		}
		scope["actions"] = officialActions(state)
		scopes = append(scopes, scope)
	}
	return scopes, rows.Err()
}

func (application *App) officialSourceDetail(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, _, ok := application.officialSourceStore()
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	publisher, scope := request.PathValue("publisher"), request.PathValue("scope")
	if !officialCode.MatchString(publisher) || !officialCode.MatchString(scope) {
		application.publicError(response, http.StatusBadRequest, "Invalid official source")
		return
	}
	rows, err := store.pool.Query(request.Context(), `SELECT `+officialScopeColumns+`
		FROM football.official_source_scopes s
		JOIN football.official_source_publishers p USING (publisher_code)
		LEFT JOIN football.product_competitions c USING (competition_id)
		`+officialScopeRuns+` WHERE s.publisher_code=$1 AND s.scope_code=$2`, publisher, scope)
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	scopes, err := scanOfficialScopes(rows)
	if err == nil && len(scopes) == 0 {
		application.publicError(response, http.StatusNotFound, "Official source not found")
		return
	}
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	var history json.RawMessage
	err = store.pool.QueryRow(request.Context(), `SELECT jsonb_build_object(
		'inspection', (SELECT inspection FROM football.official_source_scopes WHERE publisher_code=$1 AND scope_code=$2),
		'events', COALESCE((SELECT jsonb_agg(e ORDER BY event_id DESC) FROM (
			SELECT event_id, action, from_status, to_status, actor, reason, details, recorded_at
			FROM football.official_source_events WHERE publisher_code=$1 AND (scope_code=$2 OR scope_code IS NULL)
			ORDER BY event_id DESC LIMIT 50) e), '[]'),
		'snapshots', COALESCE((SELECT jsonb_agg(o ORDER BY acquired_at DESC) FROM (
			SELECT snapshot_id, run_id, url, sha256, size_bytes, content_type, raw_path, adapter,
			       records_seen, fixtures, results, findings, acquired_at
			FROM football.official_source_snapshots WHERE publisher_code=$1 AND scope_code=$2
			ORDER BY acquired_at DESC LIMIT 20) o), '[]'),
		'extractions', COALESCE((SELECT jsonb_agg(x ORDER BY extracted_at DESC) FROM (
			SELECT x.extraction_id, x.snapshot_id, x.adapter, x.extraction_version, x.kickoff_timezone,
			       x.run_id, x.records_seen, x.fixtures, x.results, x.exact_kickoffs,
			       x.date_only_kickoffs, x.finding_counts, x.extracted_at
			FROM football.official_source_extractions x
			JOIN football.official_source_snapshots o USING (snapshot_id)
			WHERE o.publisher_code=$1 AND o.scope_code=$2
			ORDER BY x.extracted_at DESC LIMIT 20) x), '[]'),
		'results', COALESCE((SELECT jsonb_agg(d ORDER BY decided_at DESC) FROM (
			SELECT d.decision_id, d.snapshot_id, d.fixture_id, d.outcome, d.official_home,
			       d.official_away, d.score_basis, d.canonical_status, d.canonical_home,
			       d.canonical_away, d.reason, d.evidence->>'home' AS home_team,
			       d.evidence->>'away' AS away_team, d.decided_at, a.applied_at
			FROM football.official_result_decisions d
			LEFT JOIN football.official_result_applications a USING (decision_id)
			WHERE d.publisher_code=$1 AND d.scope_code=$2
			ORDER BY d.decided_at DESC LIMIT 50) d), '[]'),
		'result_counts', COALESCE((SELECT jsonb_object_agg(outcome, n) FROM (
			SELECT outcome, count(*) AS n FROM football.official_result_decisions
			WHERE publisher_code=$1 AND scope_code=$2 GROUP BY outcome) c), '{}'),
		'runs', COALESCE((SELECT jsonb_agg(r ORDER BY requested_at DESC) FROM (
			SELECT run_id, status, requested_at, started_at, finished_at, parameters, summary, error_message
			FROM football.product_sync_runs WHERE sync_type='OFFICIAL_SOURCES'
			  AND parameters->>'source'=$1 AND parameters->>'official_scope'=$2
			ORDER BY requested_at DESC LIMIT 20) r), '[]'))`, publisher, scope).Scan(&history)
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	var parsed struct {
		Inspection map[string]any `json:"inspection"`
	}
	_ = json.Unmarshal(history, &parsed)
	reasonCode, _ := scopes[0]["reason_code"].(string)
	workspace, err := store.officialWorkspace(request.Context(), publisher, scope, reasonCode, parsed.Inspection)
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	application.writeJSON(response, http.StatusOK, map[string]any{"scope": scopes[0], "history": history, "workspace": workspace})
}

// --- Proposals ----------------------------------------------------------------

type officialProposal struct {
	Preview               bool     `json:"preview"`
	PublisherCode         string   `json:"publisher_code"`
	PublisherName         string   `json:"publisher_name"`
	Website               string   `json:"website"`
	Region                string   `json:"region"`
	CountryCode           string   `json:"country_code"`
	OwnershipEvidenceURLs []string `json:"ownership_evidence_urls"`
	TermsURL              string   `json:"terms_url"`
	ScopeName             string   `json:"scope_name"`
	URL                   string   `json:"url"`
	CompetitionType       string   `json:"competition_type"`
	Gender                string   `json:"gender"`
	AgeCategory           string   `json:"age_category"`
	SeasonLabel           string   `json:"season_label"`
	ScoreBasis            string   `json:"score_basis"`
	AcquisitionMethod     string   `json:"acquisition_method"`
	EvidenceURLs          []string `json:"evidence_urls"`
	CompetitionID         string   `json:"competition_id"`
	SourceCompetitionCode string   `json:"source_competition_code"`
	Note                  string   `json:"note"`
}

type officialDuplicate struct {
	Kind          string `json:"kind"`
	PublisherCode string `json:"publisher_code"`
	ScopeCode     string `json:"scope_code,omitempty"`
	Message       string `json:"message"`
	Blocking      bool   `json:"blocking"`
}

type officialPlan struct {
	PublisherAction string              `json:"publisher_action"`
	PublisherCode   string              `json:"publisher_code"`
	ScopeCode       string              `json:"scope_code"`
	CanonicalDomain string              `json:"canonical_domain"`
	Duplicates      []officialDuplicate `json:"duplicates"`
	Accepted        bool                `json:"accepted"`
}

// officialHTTPS mirrors the reader's rules: HTTPS, default port, public DNS
// name, no credentials or fragment. The reader re-checks DNS answers at fetch time.
func officialHTTPS(raw string) (*url.URL, error) {
	if raw == "" || len(raw) > 1024 || strings.ContainsAny(raw, " \\\t\r\n") {
		return nil, errors.New("Enter an HTTPS URL without spaces")
	}
	value, err := url.Parse(raw)
	if err != nil || !officialPlainHTTPS(value) {
		return nil, errors.New("Use a public HTTPS URL on the default port without credentials or fragments")
	}
	host := strings.ToLower(value.Hostname())
	if !officialPublicHostname.MatchString(host) {
		return nil, errors.New("Use a public DNS hostname, not an IP address")
	}
	for _, suffix := range []string{".local", ".localhost", ".internal", ".test", ".invalid", ".example"} {
		if strings.HasSuffix(host, suffix) {
			return nil, errors.New("Use a public DNS hostname")
		}
	}
	return value, nil
}

// officialPlainHTTPS: https on the default port, with a host and no credentials or fragment.
func officialPlainHTTPS(value *url.URL) bool {
	port := value.Port()
	return value.Scheme == "https" && value.Hostname() != "" && value.User == nil && value.Fragment == "" &&
		(port == "" || port == "443")
}

func officialDomain(value *url.URL) string {
	return strings.TrimPrefix(strings.ToLower(value.Hostname()), "www.")
}

func officialSlug(value string, fallback string) string {
	slug := strings.Trim(officialSlugSeparator.ReplaceAllString(strings.ToLower(value), "_"), "_")
	if len(slug) > 48 {
		slug = strings.TrimRight(slug[:48], "_")
	}
	if slug == "" {
		return fallback
	}
	if !officialCode.MatchString(slug) {
		slug = fallback + "_" + slug
	}
	return slug
}

func (proposal *officialProposal) validate() error {
	proposal.PublisherName = strings.TrimSpace(proposal.PublisherName)
	proposal.ScopeName = strings.TrimSpace(proposal.ScopeName)
	proposal.SeasonLabel = strings.TrimSpace(proposal.SeasonLabel)
	// Each step reports the first field it cannot accept, in the form's order.
	for _, step := range []func() error{proposal.validateScope, proposal.validatePublisher, proposal.validateLinks, proposal.validateCodes} {
		if err := step(); err != nil {
			return err
		}
	}
	return nil
}

func (proposal *officialProposal) validateScope() error {
	if proposal.PublisherCode != "" && !officialCode.MatchString(proposal.PublisherCode) {
		return errors.New("Publisher code must be lowercase letters, digits and underscores")
	}
	if proposal.ScopeName == "" || len(proposal.ScopeName) > 200 {
		return errors.New("Enter the competition or resource name (up to 200 characters)")
	}
	if _, err := officialHTTPS(proposal.URL); err != nil {
		return errors.New("Resource URL: " + err.Error())
	}
	return nil
}

// validatePublisher checks the new publisher a proposal without a publisher code creates.
func (proposal *officialProposal) validatePublisher() error {
	if proposal.PublisherCode != "" {
		return nil
	}
	if proposal.PublisherName == "" || len(proposal.PublisherName) > 200 {
		return errors.New("Enter the publisher name (up to 200 characters)")
	}
	if _, err := officialHTTPS(proposal.Website); err != nil {
		return errors.New("Publisher website: " + err.Error())
	}
	if !officialRegions[proposal.Region] {
		return errors.New("Choose the organizer region")
	}
	if proposal.CountryCode != "" && !officialCountryCode.MatchString(proposal.CountryCode) {
		return errors.New("Country code must be two uppercase letters, for example GB")
	}
	return nil
}

func (proposal *officialProposal) validateLinks() error {
	if proposal.TermsURL != "" {
		if _, err := officialHTTPS(proposal.TermsURL); err != nil {
			return errors.New("Terms URL: " + err.Error())
		}
	}
	if len(proposal.EvidenceURLs)+len(proposal.OwnershipEvidenceURLs) > 20 {
		return errors.New("Add at most 20 evidence links")
	}
	for _, link := range append(append([]string{}, proposal.EvidenceURLs...), proposal.OwnershipEvidenceURLs...) {
		if _, err := officialHTTPS(link); err != nil {
			return errors.New("Evidence link " + link + ": " + err.Error())
		}
	}
	return nil
}

func (proposal *officialProposal) validateCodes() error {
	if proposal.ScoreBasis != "" && !officialScoreBases[proposal.ScoreBasis] {
		return errors.New("Score basis must be REGULATION_90, EXTRA_TIME or PENALTY_SHOOTOUT")
	}
	if proposal.SourceCompetitionCode != "" && !officialSourceCompCode.MatchString(proposal.SourceCompetitionCode) {
		return errors.New("Source competition code may use letters, digits, dot, dash and underscore")
	}
	if proposal.CompetitionID != "" {
		var id pgtype.UUID
		if id.Scan(proposal.CompetitionID) != nil || !id.Valid {
			return errors.New("Competition ID must be a UUID")
		}
	}
	for _, field := range []string{proposal.CompetitionType, proposal.Gender, proposal.AgeCategory, proposal.AcquisitionMethod, proposal.SeasonLabel, proposal.Note} {
		if len(field) > 200 {
			return errors.New("Keep descriptive fields under 200 characters")
		}
	}
	return nil
}

func (application *App) officialSourceProposal(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, runner, ok := application.officialSourceStore()
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	var proposal officialProposal
	if !application.decodeResolution(response, request, &proposal) {
		return
	}
	if err := proposal.validate(); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	plan, err := store.applyOfficialProposal(request.Context(), proposal, adminInitiator(request))
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	if !plan.Accepted || proposal.Preview {
		status := http.StatusOK
		if !plan.Accepted && !proposal.Preview {
			status = http.StatusConflict
		}
		application.writeJSON(response, status, map[string]any{"plan": plan})
		return
	}
	// Inspection is read-only and starts at once so the new scope shows its access and format.
	run, err := runner.Start(request.Context(), SyncRequest{
		Type: SyncOfficialSources, ExternalOperation: "inspect", ExternalSource: plan.PublisherCode,
		OfficialScope: plan.ScopeCode, Initiator: adminInitiator(request),
	})
	body := map[string]any{"plan": plan}
	if err == nil {
		body["run"] = run
	} else {
		body["run_error"] = err.Error()
	}
	application.writeJSON(response, http.StatusCreated, body)
}

// applyOfficialProposal resolves the publisher by code or canonical domain and
// never creates a second publisher for a known domain. With preview set it
// reports the plan and duplicates without writing.
func (store *PostgresProductStore) applyOfficialProposal(ctx context.Context, proposal officialProposal, actor string) (officialPlan, error) {
	plan := officialPlan{Duplicates: []officialDuplicate{}}
	transaction, err := store.pool.Begin(ctx)
	if err != nil {
		return plan, err
	}
	defer func() { _ = transaction.Rollback(ctx) }()
	// Serialize proposals so two requests cannot create the same publisher.
	if _, err = transaction.Exec(ctx, `LOCK TABLE football.official_source_publishers IN SHARE ROW EXCLUSIVE MODE`); err != nil {
		return plan, err
	}
	if stop, err := officialProposalPublisher(ctx, transaction, proposal, &plan); stop || err != nil {
		return plan, err
	}
	plan.ScopeCode, err = nextScopeCode(ctx, transaction, plan.PublisherCode, proposal.ScopeName)
	if err != nil {
		return plan, err
	}
	plan.Accepted = !slices.ContainsFunc(plan.Duplicates, func(duplicate officialDuplicate) bool { return duplicate.Blocking })
	if proposal.Preview || !plan.Accepted {
		return plan, nil
	}
	if err = insertOfficialProposal(ctx, transaction, proposal, plan, actor); err != nil {
		return plan, err
	}
	return plan, transaction.Commit(ctx)
}

// officialProposalPublisher resolves the publisher, then reports scope duplicates under it.
func officialProposalPublisher(ctx context.Context, transaction pgx.Tx, proposal officialProposal, plan *officialPlan) (bool, error) {
	resolve := officialDomainPublisher
	if proposal.PublisherCode != "" {
		resolve = officialKnownPublisher
	}
	if stop, err := resolve(ctx, transaction, proposal, plan); stop || err != nil {
		return stop, err
	}
	return false, scopeDuplicates(ctx, transaction, proposal, plan)
}

// officialKnownPublisher extends the publisher the proposal names; stop is set
// when no publisher has that code.
func officialKnownPublisher(ctx context.Context, transaction pgx.Tx, proposal officialProposal, plan *officialPlan) (stop bool, err error) {
	var domain string
	err = transaction.QueryRow(ctx, `SELECT canonical_domain FROM football.official_source_publishers WHERE publisher_code=$1`,
		proposal.PublisherCode).Scan(&domain)
	if errors.Is(err, pgx.ErrNoRows) {
		plan.Duplicates = append(plan.Duplicates, officialDuplicate{Kind: "UNKNOWN_PUBLISHER", PublisherCode: proposal.PublisherCode,
			Message: "No publisher has this code", Blocking: true})
		return true, nil
	}
	if err != nil {
		return false, err
	}
	plan.PublisherAction, plan.PublisherCode, plan.CanonicalDomain = "EXTEND", proposal.PublisherCode, domain
	return false, nil
}

// officialDomainPublisher extends the publisher that owns the website's domain or
// plans a new one with a unique code.
func officialDomainPublisher(ctx context.Context, transaction pgx.Tx, proposal officialProposal, plan *officialPlan) (stop bool, err error) {
	website, _ := officialHTTPS(proposal.Website)
	plan.CanonicalDomain = officialDomain(website)
	var existing string
	err = transaction.QueryRow(ctx, `SELECT publisher_code FROM football.official_source_publishers WHERE canonical_domain=$1`,
		plan.CanonicalDomain).Scan(&existing)
	switch {
	case err == nil:
		plan.PublisherAction, plan.PublisherCode = "EXTEND", existing
		plan.Duplicates = append(plan.Duplicates, officialDuplicate{Kind: "DOMAIN", PublisherCode: existing,
			Message: plan.CanonicalDomain + " already belongs to " + existing + "; the scope will be added to that publisher"})
	case errors.Is(err, pgx.ErrNoRows):
		plan.PublisherAction = "CREATE"
		plan.PublisherCode = officialSlug(strings.NewReplacer(".", "_", "-", "_").Replace(plan.CanonicalDomain), "publisher")
		var taken bool
		if err = transaction.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM football.official_source_publishers WHERE publisher_code=$1)`,
			plan.PublisherCode).Scan(&taken); err != nil {
			return false, err
		}
		if taken {
			digest := sha256.Sum256([]byte(plan.CanonicalDomain))
			plan.PublisherCode = plan.PublisherCode[:min(len(plan.PublisherCode), 50)] + "_" + hex.EncodeToString(digest[:4])
		}
	default:
		return false, err
	}
	names, err := nameDuplicates(ctx, transaction, proposal.PublisherName, plan.PublisherCode)
	if err != nil {
		return false, err
	}
	plan.Duplicates = append(plan.Duplicates, names...)
	return false, nil
}

// nameDuplicates warns about publishers with the same name on another domain.
// Names are not unique, so this never blocks a proposal.
func nameDuplicates(ctx context.Context, transaction pgx.Tx, name, code string) ([]officialDuplicate, error) {
	rows, err := transaction.Query(ctx, `SELECT publisher_code, canonical_domain FROM football.official_source_publishers
		WHERE lower(publisher_name)=lower($1) AND publisher_code<>$2`, name, code)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var warnings []officialDuplicate
	for rows.Next() {
		var other, domain string
		if err = rows.Scan(&other, &domain); err != nil {
			return nil, err
		}
		warnings = append(warnings, officialDuplicate{Kind: "NAME", PublisherCode: other,
			Message: "A publisher with this name uses " + domain + "; check that this is a different organizer"})
	}
	return warnings, rows.Err()
}

func scopeDuplicates(ctx context.Context, transaction pgx.Tx, proposal officialProposal, plan *officialPlan) error {
	rows, err := transaction.Query(ctx, `SELECT publisher_code, scope_code, status,
		  lower(name)=lower($2) AND coalesce(season_label,'')=$3 AND publisher_code=$1 AS same_scope,
		  url=$4 AS same_url, competition_id IS NOT NULL AND competition_id::text=$5 AS same_competition
		FROM football.official_source_scopes
		WHERE (publisher_code=$1 AND (lower(name)=lower($2) OR url=$4)) OR ($5<>'' AND competition_id::text=$5)`,
		plan.PublisherCode, proposal.ScopeName, proposal.SeasonLabel, proposal.URL, proposal.CompetitionID)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var publisher, scope, status string
		var sameScope, sameURL, sameCompetition bool
		if err = rows.Scan(&publisher, &scope, &status, &sameScope, &sameURL, &sameCompetition); err != nil {
			return err
		}
		switch {
		case sameScope:
			plan.Duplicates = append(plan.Duplicates, officialDuplicate{Kind: "SCOPE", PublisherCode: publisher, ScopeCode: scope, Blocking: true,
				Message: publisher + "/" + scope + " already registers this competition and season (" + status + ")"})
		case sameURL && publisher == plan.PublisherCode:
			plan.Duplicates = append(plan.Duplicates, officialDuplicate{Kind: "RESOURCE", PublisherCode: publisher, ScopeCode: scope,
				Message: "The same resource URL is registered as " + publisher + "/" + scope + " (" + status + ")"})
		case sameCompetition:
			plan.Duplicates = append(plan.Duplicates, officialDuplicate{Kind: "COMPETITION", PublisherCode: publisher, ScopeCode: scope,
				Message: "This competition already has an official scope " + publisher + "/" + scope + " (" + status + ")"})
		}
	}
	return rows.Err()
}

func nextScopeCode(ctx context.Context, transaction pgx.Tx, publisher, name string) (string, error) {
	base := officialSlug(name, "scope")
	code := base
	for suffix := 2; ; suffix++ {
		var taken bool
		if err := transaction.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM football.official_source_scopes
			WHERE publisher_code=$1 AND scope_code=$2)`, publisher, code).Scan(&taken); err != nil {
			return "", err
		}
		if !taken {
			return code, nil
		}
		code = base[:min(len(base), 56)] + "_" + strconv.Itoa(suffix)
	}
}

func nullable(value string) any {
	if value == "" {
		return nil
	}
	return value
}

func insertOfficialProposal(ctx context.Context, transaction pgx.Tx, proposal officialProposal, plan officialPlan, actor string) error {
	if plan.PublisherAction == "CREATE" {
		// The worker owns the registry tables (V3 R13); Admin writes through owner routines.
		if _, err := transaction.Exec(ctx, `SELECT football.official_source_admin_create_publisher($1,$2,$3,$4,$5,$6,$7,$8)`,
			plan.PublisherCode, proposal.PublisherName, proposal.Region, nullable(proposal.CountryCode),
			proposal.Website, plan.CanonicalDomain, nonNil(proposal.OwnershipEvidenceURLs), nullable(proposal.TermsURL)); err != nil {
			return err
		}
		if err := recordOfficialEvent(ctx, transaction, plan.PublisherCode, "", "PROPOSED", "", "", actor,
			"Admin proposed publisher "+proposal.PublisherName, map[string]any{"website": proposal.Website}); err != nil {
			return err
		}
	} else if len(proposal.OwnershipEvidenceURLs) > 0 {
		if _, err := transaction.Exec(ctx, `SELECT football.official_source_admin_add_publisher_evidence($1,$2)`,
			plan.PublisherCode, proposal.OwnershipEvidenceURLs); err != nil {
			return err
		}
	}
	evidence := append(nonNil(proposal.EvidenceURLs), proposal.OwnershipEvidenceURLs...)
	reason := "Proposed by Admin. Access, format and official ownership are not yet verified."
	if _, err := transaction.Exec(ctx, `SELECT football.official_source_admin_propose_scope(
		$1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)`,
		plan.PublisherCode, plan.ScopeCode, proposal.ScopeName, proposal.URL, reason, evidence,
		nullable(proposal.CompetitionType), nullable(proposal.Gender), nullable(proposal.AgeCategory),
		nullable(proposal.SeasonLabel), nullable(proposal.ScoreBasis), nullable(proposal.AcquisitionMethod),
		nullable(proposal.CompetitionID), nullable(proposal.SourceCompetitionCode)); err != nil {
		var pgError *pgconn.PgError
		if errors.As(err, &pgError) && pgError.Code == "23503" {
			return errOfficialConflict
		}
		return err
	}
	return recordOfficialEvent(ctx, transaction, plan.PublisherCode, plan.ScopeCode, "PROPOSED", "", "INSPECTION_REQUIRED", actor,
		strings.TrimSpace(reason+" "+proposal.Note), map[string]any{"url": proposal.URL, "duplicates": plan.Duplicates})
}

func nonNil(values []string) []string {
	if values == nil {
		return []string{}
	}
	return values
}

func recordOfficialEvent(ctx context.Context, transaction pgx.Tx, publisher, scope, action, from, to, actor, reason string, details map[string]any) error {
	encoded, err := json.Marshal(details)
	if err != nil {
		return err
	}
	_, err = transaction.Exec(ctx, `SELECT football.official_source_admin_record_event($1,$2,$3,$4,$5,$6,$7,$8)`,
		publisher, nullable(scope), action, nullable(from), nullable(to), actor, reason, encoded)
	return err
}

// --- Lifecycle actions --------------------------------------------------------

type officialActionInput struct {
	Action                string   `json:"action"`
	Revision              int      `json:"revision"`
	Confirmed             bool     `json:"confirmed"`
	Note                  string   `json:"note"`
	CompetitionID         string   `json:"competition_id"`
	SourceCompetitionCode string   `json:"source_competition_code"`
	ScoreBasis            string   `json:"score_basis"`
	SeasonLabel           string   `json:"season_label"`
	EvidenceURLs          []string `json:"evidence_urls"`
	IntervalHours         int      `json:"interval_hours"`
	FromDate              string   `json:"from_date"`
	Date                  string   `json:"date"`
	KickoffTimezone       string   `json:"kickoff_timezone"`
	// Declarative results-table mapping for HTML/PDF table adapters; JSON null clears it.
	Extraction          json.RawMessage `json:"extraction"`
	TimezoneAuthority   string          `json:"timezone_authority"`
	TimezoneEvidenceURL string          `json:"timezone_evidence_url"`
}

var (
	officialExtractionFields = map[string]bool{"date": true, "time": true, "home": true, "away": true,
		"score": true, "home_goals": true, "away_goals": true, "match_id": true, "round": true}
	officialDateDirective  = regexp.MustCompile(`%.`)
	officialDateDirectives = map[string]bool{"%d": true, "%m": true, "%y": true, "%Y": true, "%b": true, "%B": true, "%j": true}
)

type officialExtraction struct {
	Version     int               `json:"version"`
	Columns     map[string]string `json:"columns"`
	DateFormats []string          `json:"date_formats"`
	TableIndex  *int              `json:"table_index,omitempty"`
}

// validOfficialExtraction mirrors football.product.official_formats.TableMapping:
// header names and date formats only, never expressions or code.
func validOfficialExtraction(raw json.RawMessage) error {
	if len(raw) == 0 || string(raw) == "null" {
		return nil
	}
	if len(raw) > 4096 {
		return errors.New("Keep the extraction mapping under 4 KB")
	}
	decoder := json.NewDecoder(strings.NewReader(string(raw)))
	decoder.DisallowUnknownFields()
	var mapping officialExtraction
	if err := decoder.Decode(&mapping); err != nil || mapping.Version != 1 {
		return errors.New("Extraction mapping must be version 1 with columns, date_formats and an optional table_index")
	}
	if err := officialExtractionColumns(mapping.Columns); err != nil {
		return err
	}
	if err := officialDateFormats(mapping.DateFormats); err != nil {
		return err
	}
	return officialTableIndex(mapping.TableIndex)
}

func officialTableIndex(index *int) error {
	if index != nil && (*index < 0 || *index > 49) {
		return errors.New("table_index must be between 0 and 49")
	}
	return nil
}

func officialExtractionColumns(columns map[string]string) error {
	for field, header := range columns {
		if !officialExtractionFields[field] || strings.TrimSpace(header) == "" || len([]rune(header)) > 80 {
			return errors.New("Map only date, time, home, away, score, home_goals, away_goals, match_id or round to a header of up to 80 characters")
		}
	}
	_, score := columns["score"]
	_, home := columns["home_goals"]
	_, away := columns["away_goals"]
	if columns["date"] == "" || columns["home"] == "" || columns["away"] == "" || score == (home && away) {
		return errors.New("Map date, home and away, and either a score column or both goal columns")
	}
	return nil
}

func officialDateFormats(formats []string) error {
	if len(formats) == 0 || len(formats) > 5 {
		return errors.New("Give one to five date formats")
	}
	for _, format := range formats {
		directives := officialDateDirective.FindAllString(format, -1)
		if len(directives) == 0 || len(format) > 30 {
			return errors.New("Date format " + format + " needs strftime directives")
		}
		if !slices.ContainsFunc(directives, func(directive string) bool { return !officialDateDirectives[directive] }) {
			continue
		}
		return errors.New("Date format " + format + " may use only %d %m %y %Y %b %B %j")
	}
	return nil
}

var officialTimezoneName = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$`)

// validOfficialTimezone accepts only IANA zone names the server's database knows.
// Fixed offsets and abbreviations such as CET are refused: they ignore historical
// daylight-saving rules.
func validOfficialTimezone(name string) bool {
	if !officialTimezoneName.MatchString(name) || name == "Local" || strings.HasPrefix(name, "Etc/") ||
		!strings.Contains(name, "/") && name != "UTC" {
		return false
	}
	_, err := time.LoadLocation(name)
	return err == nil
}

func (input *officialActionInput) validate() error {
	if len(input.Note) > 1000 {
		return errors.New("Keep the note under 1000 characters")
	}
	if err := input.validateDates(); err != nil {
		return err
	}
	switch input.Action {
	case "enable", "schedule":
		if input.IntervalHours < 1 || input.IntervalHours > 720 {
			return errors.New("Choose an interval between 1 and 720 hours")
		}
	case "map":
		return input.validateMapping()
	case "timezone":
		return input.validateTimezone()
	}
	return nil
}

func (input *officialActionInput) validateDates() error {
	if input.Action == "backfill" && (input.FromDate == "" || input.Date == "") {
		return errors.New("Historical backfill needs a start and end date")
	}
	_, err := validateSyncDateRange(input.Date, input.FromDate)
	return err
}

func (input *officialActionInput) validateMapping() error {
	if input.CompetitionID != "" {
		var id pgtype.UUID
		if id.Scan(input.CompetitionID) != nil || !id.Valid {
			return errors.New("Competition ID must be a UUID")
		}
	}
	if input.ScoreBasis != "" && !officialScoreBases[input.ScoreBasis] {
		return errors.New("Score basis must be REGULATION_90, EXTRA_TIME or PENALTY_SHOOTOUT")
	}
	if input.SourceCompetitionCode != "" && !officialSourceCompCode.MatchString(input.SourceCompetitionCode) {
		return errors.New("Source competition code may use letters, digits, dot, dash and underscore")
	}
	return input.validateMappingEvidence()
}

func (input *officialActionInput) validateMappingEvidence() error {
	if len(input.SeasonLabel) > 40 || len(input.EvidenceURLs) > 20 {
		return errors.New("Season label or evidence list is too long")
	}
	for _, link := range input.EvidenceURLs {
		if _, err := officialHTTPS(link); err != nil {
			return errors.New("Evidence link " + link + ": " + err.Error())
		}
	}
	return validOfficialExtraction(input.Extraction)
}

func (input *officialActionInput) validateTimezone() error {
	if input.KickoffTimezone == "" {
		if strings.TrimSpace(input.Note) == "" {
			return errors.New("Explain why the verified timezone is being removed")
		}
		return nil
	}
	if !validOfficialTimezone(input.KickoffTimezone) {
		return errors.New("Use an IANA timezone such as Europe/Madrid")
	}
	authority := strings.TrimSpace(input.TimezoneAuthority)
	if authority == "" || len(authority) > 200 {
		return errors.New("Name the authority that establishes the kickoff timezone")
	}
	if _, err := officialHTTPS(input.TimezoneEvidenceURL); err != nil {
		return errors.New("Timezone evidence link: " + err.Error())
	}
	return nil
}

func (application *App) officialSourceAction(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, runner, ok := application.officialSourceStore()
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	publisher, scope := request.PathValue("publisher"), request.PathValue("scope")
	input, transition, ok := application.officialActionRequest(response, request, publisher, scope)
	if !ok {
		return
	}
	actor := adminInitiator(request)
	if transition.approval {
		actor = "OWNER"
	}
	status, err := store.applyOfficialAction(request.Context(), publisher, scope, input, transition.to, actor)
	if err != nil {
		application.officialActionError(response, err)
		return
	}
	body := map[string]any{"status": status}
	operation := officialActionOperations[input.Action]
	if operation == "" {
		application.writeJSON(response, http.StatusOK, body)
		return
	}
	run, startErr := runner.Start(request.Context(), SyncRequest{
		Type: SyncOfficialSources, ExternalOperation: operation, ExternalSource: publisher, OfficialScope: scope,
		Initiator: actor, FromDate: input.FromDate, Date: input.Date,
	})
	if startErr != nil {
		application.writeSyncError(response, startErr)
		return
	}
	body["run"] = run
	application.writeJSON(response, http.StatusAccepted, body)
}

// officialActionOperations are the jobs an accepted action starts.
var officialActionOperations = map[string]string{"inspect": "inspect", "map": "inspect", "run": "sync", "backfill": "sync", "timezone": "reparse"}

// officialActionRequest decodes and authorizes the action; it has responded when ok is false.
func (application *App) officialActionRequest(response http.ResponseWriter, request *http.Request, publisher, scope string) (officialActionInput, officialTransition, bool) {
	var input officialActionInput
	if !officialCode.MatchString(publisher) || !officialCode.MatchString(scope) {
		application.publicError(response, http.StatusBadRequest, "Invalid official source")
		return input, officialTransition{}, false
	}
	if !application.decodeResolution(response, request, &input) {
		return input, officialTransition{}, false
	}
	transition, known := officialTransitions[input.Action]
	if !known {
		application.publicError(response, http.StatusBadRequest, "Unknown official source action")
		return input, transition, false
	}
	if err := input.validate(); err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return input, transition, false
	}
	return input, transition, application.officialActionAllowed(response, request, input, transition)
}

func (application *App) officialActionAllowed(response http.ResponseWriter, request *http.Request, input officialActionInput, transition officialTransition) bool {
	if transition.approval && !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "Unlock owner actions to continue", false, "")
		return false
	}
	if transition.confirm && !input.Confirmed {
		application.publicError(response, http.StatusBadRequest, "Confirm this decision before continuing")
		return false
	}
	return true
}

func (application *App) officialActionError(response http.ResponseWriter, err error) {
	var pgError *pgconn.PgError
	switch {
	case errors.Is(err, errOfficialConflict):
		application.publicError(response, http.StatusConflict, err.Error())
	case errors.Is(err, pgx.ErrNoRows):
		application.publicError(response, http.StatusNotFound, "Official source not found")
	case errors.As(err, &pgError) && pgError.Code == "23514":
		application.publicError(response, http.StatusConflict, "Admission needs official evidence, a supported adapter, a mapped competition and a score basis")
	default:
		application.respondProduct(response, nil, err)
	}
}

// officialLockedScope is the scope row applyOfficialAction holds locked.
type officialLockedScope struct {
	publisher, scope, status string
	revision                 int
	adapter, competition     *string
}

// applyOfficialAction checks the current state and the caller's revision under a
// row lock, records the immutable event and bumps the revision in one transaction.
func (store *PostgresProductStore) applyOfficialAction(
	ctx context.Context, publisher, scope string, input officialActionInput, to, actor string,
) (string, error) {
	transaction, err := store.pool.Begin(ctx)
	if err != nil {
		return "", err
	}
	defer func() { _ = transaction.Rollback(ctx) }()
	locked, err := lockOfficialScope(ctx, transaction, publisher, scope, input)
	if err != nil {
		return "", err
	}
	next := locked.status
	if to != "" {
		next = to
	}
	details := map[string]any{"revision": locked.revision}
	reason := strings.TrimSpace(officialActionLabels[input.Action] + ". " + input.Note)
	if next, err = writeOfficialAction(ctx, transaction, locked, input, next, actor, details); err != nil {
		return "", err
	}
	if err = recordOfficialEvent(ctx, transaction, publisher, scope, officialEventAction(input.Action), locked.status, next, actor, reason, details); err != nil {
		return "", err
	}
	if officialAdmits(actor, locked.status, next) {
		if err = admitOfficialProvider(ctx, transaction, publisher, scope, next); err != nil {
			return "", err
		}
	}
	return next, transaction.Commit(ctx)
}

// lockOfficialScope locks the scope row and refuses a stale revision or a transition its status does not allow.
func lockOfficialScope(ctx context.Context, transaction pgx.Tx, publisher, scope string, input officialActionInput) (officialLockedScope, error) {
	locked := officialLockedScope{publisher: publisher, scope: scope}
	err := transaction.QueryRow(ctx, `SELECT * FROM football.official_source_admin_lock_scope($1,$2)`, publisher, scope).Scan(&locked.status, &locked.revision, &locked.adapter, &locked.competition)
	if err != nil {
		return locked, err
	}
	if input.Revision != locked.revision || !officialTransitions[input.Action].allows(locked.status) {
		return locked, errOfficialConflict
	}
	return locked, nil
}

// officialAdmits: the owner's action newly admits or enables the scope.
func officialAdmits(actor, status, next string) bool {
	return actor == "OWNER" && next != status && (next == "ADMITTED" || next == "ENABLED")
}

// officialEventAction names the event an action records.
func officialEventAction(action string) string {
	switch action {
	case "run", "backfill", "inspect":
		return strings.ToUpper(action) + "_REQUESTED"
	case "timezone":
		return "KICKOFF_TIMEZONE_SET"
	}
	return strings.ToUpper(action)
}

// writeOfficialAction applies the action through the owner routines and returns the next status.
func writeOfficialAction(ctx context.Context, transaction pgx.Tx, locked officialLockedScope, input officialActionInput, next, actor string, details map[string]any) (string, error) {
	var err error
	publisher, scope := locked.publisher, locked.scope
	switch input.Action {
	case "map":
		return writeOfficialMapping(ctx, transaction, locked, input, next, details)
	case "enable", "schedule":
		details["interval_hours"] = input.IntervalHours
		_, err = transaction.Exec(ctx, `SELECT football.official_source_admin_schedule_scope($1,$2,$3,$4,$5,$6)`, publisher, scope, next, input.IntervalHours,
			officialReasonCode(next), officialStatusReason(next, input.IntervalHours))
	case "timezone":
		err = writeOfficialTimezone(ctx, transaction, locked, input, actor, details)
	case "inspect", "run", "backfill":
		details["from_date"], details["date"] = input.FromDate, input.Date
	default:
		// Resume keeps the stored interval, so its reason is built from that column.
		_, err = transaction.Exec(ctx, `SELECT football.official_source_admin_set_status($1,$2,$3,$4,$5)`, publisher, scope, next,
			officialReasonCode(next), strings.TrimSpace(officialStatusReason(next, 0)+" "+input.Note))
	}
	return next, err
}

func writeOfficialMapping(ctx context.Context, transaction pgx.Tx, locked officialLockedScope, input officialActionInput, next string, details map[string]any) (string, error) {
	// A changed mapping is re-verified: the scope returns to EXTRACTABLE and the
	// inspection started below admits it again when its evidence is complete.
	if officialRunnable[locked.status] || locked.status == "MAPPING_REQUIRED" {
		next = "EXTRACTABLE"
	}
	if locked.adapter == nil && next == "EXTRACTABLE" {
		next = "INSPECTION_REQUIRED"
	}
	details["competition_id"], details["score_basis"] = input.CompetitionID, input.ScoreBasis
	details["source_competition_code"], details["season_label"] = input.SourceCompetitionCode, input.SeasonLabel
	var extraction any
	if len(input.Extraction) > 0 && string(input.Extraction) != "null" {
		extraction = input.Extraction
		details["extraction"] = input.Extraction
	}
	_, err := transaction.Exec(ctx, `SELECT football.official_source_admin_map_scope($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)`,
		locked.publisher, locked.scope, nullable(input.CompetitionID), nullable(input.SourceCompetitionCode),
		nullable(input.ScoreBasis), nullable(input.SeasonLabel), nonNil(input.EvidenceURLs), next,
		"Admin mapped the scope. "+officialMappingNext(next), extraction, len(input.Extraction) > 0)
	return next, err
}

func writeOfficialTimezone(ctx context.Context, transaction pgx.Tx, locked officialLockedScope, input officialActionInput, actor string, details map[string]any) error {
	var previous *string
	if err := transaction.QueryRow(ctx, `SELECT kickoff_timezone FROM football.official_source_scopes
		WHERE publisher_code=$1 AND scope_code=$2`, locked.publisher, locked.scope).Scan(&previous); err != nil {
		return err
	}
	details["kickoff_timezone"], details["previous_timezone"] = nullable(input.KickoffTimezone), previous
	details["authority"], details["evidence_url"] = nullable(strings.TrimSpace(input.TimezoneAuthority)), nullable(input.TimezoneEvidenceURL)
	var evidence any
	if input.KickoffTimezone != "" {
		evidence = map[string]any{
			"authority": strings.TrimSpace(input.TimezoneAuthority), "evidence_url": input.TimezoneEvidenceURL,
			"recorded_by": actor, "note": strings.TrimSpace(input.Note),
		}
	}
	_, err := transaction.Exec(ctx, `SELECT football.official_source_admin_set_timezone($1,$2,$3,$4)`,
		locked.publisher, locked.scope, nullable(input.KickoffTimezone), evidence)
	return err
}

func officialMappingNext(status string) string {
	if status == "EXTRACTABLE" {
		return "Inspection runs next and admits it when its evidence is complete."
	}
	return "Inspect the resource to confirm a supported adapter."
}

func officialReasonCode(status string) string {
	return map[string]string{
		"ADMITTED": "ADMITTED_BY_OWNER", "ENABLED": "SCHEDULED", "PAUSED": "PAUSED_BY_OWNER",
		"REJECTED": "REJECTED_BY_OWNER", "RETIRED": "RETIRED_BY_OWNER", "INSPECTION_REQUIRED": "REOPENED",
	}[status]
}

func officialStatusReason(status string, interval int) string {
	switch status {
	case "ADMITTED":
		return "Owner admitted the scope for acquisition. It runs on demand until a schedule is enabled."
	case "ENABLED":
		return "Acquired automatically every " + strconv.Itoa(interval) + " hours."
	case "PAUSED":
		return "Owner paused scheduled acquisition."
	case "REJECTED":
		return "Owner rejected this candidate. Discovery will not nominate it again."
	case "RETIRED":
		return "Owner retired this scope."
	default:
		return "Reopened for inspection."
	}
}

// --- Discovery and catalog ----------------------------------------------------

type officialDiscoveryInput struct {
	Action        string `json:"action"`
	Enabled       *bool  `json:"enabled"`
	IntervalHours int    `json:"interval_hours"`
	MaxCandidates int    `json:"max_candidates"`
}

func (application *App) officialSourceDiscovery(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, runner, ok := application.officialSourceStore()
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	var input officialDiscoveryInput
	if !application.decodeResolution(response, request, &input) {
		return
	}
	if input.Action != "run" && input.Action != "configure" && input.Action != "reconcile" {
		application.publicError(response, http.StatusBadRequest, "Unknown discovery action")
		return
	}
	if input.Action != "reconcile" && !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "Unlock owner actions to continue", false, "")
		return
	}
	if input.Action == "configure" {
		application.configureOfficialDiscovery(response, request, store, input)
		return
	}
	operation := map[string]string{"run": "discover", "reconcile": "reconcile"}[input.Action]
	run, err := runner.Start(request.Context(), SyncRequest{Type: SyncOfficialSources, ExternalOperation: operation, Initiator: adminInitiator(request)})
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, map[string]any{"run": run})
}

func (application *App) configureOfficialDiscovery(response http.ResponseWriter, request *http.Request, store *PostgresProductStore, input officialDiscoveryInput) {
	if input.Enabled == nil || input.IntervalHours < 1 || input.IntervalHours > 2160 || input.MaxCandidates < 1 || input.MaxCandidates > 200 {
		application.publicError(response, http.StatusBadRequest, "Choose an interval of 1–2160 hours and 1–200 candidates per run")
		return
	}
	_, err := store.pool.Exec(request.Context(), `UPDATE football.official_source_settings SET discovery_enabled=$1,
		discovery_interval_hours=$2, discovery_max_candidates=$3, updated_at=statement_timestamp()`,
		*input.Enabled, input.IntervalHours, input.MaxCandidates)
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	application.writeJSON(response, http.StatusOK, map[string]any{"status": "UPDATED"})
}

// officialCompetitions lists MatchForge competitions for the mapping picker.
func (application *App) officialCompetitions(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, _, ok := application.officialSourceStore()
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
		return
	}
	query := strings.TrimSpace(request.URL.Query().Get("q"))
	if len(query) < 2 || len(query) > 100 {
		application.publicError(response, http.StatusBadRequest, "Search with 2 to 100 characters")
		return
	}
	var result json.RawMessage
	err := store.pool.QueryRow(request.Context(), `SELECT COALESCE(jsonb_agg(c ORDER BY c.name), '[]') FROM (
		SELECT competition_id, name, COALESCE(geographic_scope, country) AS country, season_label, competition_type FROM football.product_competitions
		WHERE NOT football.product_competition_retired(competition_id)
		  AND (name ILIKE '%'||$1||'%' OR COALESCE(geographic_scope, country) ILIKE '%'||$1||'%')
		ORDER BY name LIMIT 25) c`, query).Scan(&result)
	application.respondProduct(response, map[string]any{"competitions": result}, err)
}

var officialOutcomes = map[string]bool{"WORKING": true, "REPAIRING": true, "EXCEPTION": true, "CLOSED": true}

// officialOutcome classifies a scope (aliased s) for the Admin: WORKING once it is
// admitted, REPAIRING while the current repair engine (the text parameter
// engine) has not inspected it yet, CLOSED when rejected or retired, and
// otherwise a technical EXCEPTION that is still retried on its backoff.
func officialOutcome(engine string) string {
	return `(CASE WHEN s.status IN ('ENABLED','PAUSED','ADMITTED') THEN 'WORKING'
		WHEN s.status IN ('REJECTED','RETIRED') THEN 'CLOSED'
		WHEN s.status <> 'BLOCKED' AND (s.inspected_at IS NULL OR (` + engine + `<>''
			AND s.inspection->>'engine' IS DISTINCT FROM ` + engine + `)) THEN 'REPAIRING'
		ELSE 'EXCEPTION' END)`
}

// officialAutomation summarises what automation achieved and what is left:
// scopes per outcome, exceptions per diagnosis, the next automatic attempt,
// how far the current engine has got, and fixtures and results acquired.
// officialDailyCycle reports today's reconciliation over the ENABLED scopes: the latest
// scheduled or manual sync of each since the slot opened, and what its results did.
// "pending" scopes have not run yet; "failed" ones are retried before tomorrow's slot.
func officialDailyCycle() string {
	return `WITH slot AS (SELECT ` + officialDailySlot("statement_timestamp()") + ` AS opened_at),
	runs AS (
		SELECT s.scope_code, s.competition_id, r.status, r.finished_at, r.summary->'official_results' AS results
		FROM football.official_source_scopes s CROSS JOIN slot
		LEFT JOIN LATERAL (
			SELECT status, finished_at, summary FROM football.product_sync_runs r
			WHERE r.sync_type='OFFICIAL_SOURCES' AND r.parameters->>'source_operation'='sync'
			  AND r.parameters->>'source'=s.publisher_code AND r.parameters->>'official_scope'=s.scope_code
			  AND r.requested_at >= slot.opened_at
			ORDER BY (r.status='SUCCEEDED') DESC, r.requested_at DESC LIMIT 1) r ON true
		WHERE s.status='ENABLED')
	SELECT jsonb_build_object('opened_at', max(slot.opened_at), 'scopes', count(scope_code),
		'succeeded', count(*) FILTER (WHERE status='SUCCEEDED'),
		'failed', count(*) FILTER (WHERE status IN ('FAILED','CANCELLED')),
		'pending', count(*) FILTER (WHERE scope_code IS NOT NULL AND (status IS NULL OR status IN ('QUEUED','RUNNING'))),
		'competitions', count(DISTINCT competition_id) FILTER (WHERE status='SUCCEEDED'),
		'records_checked', coalesce(sum((results->>'decisions')::int + (results->>'replayed')::int), 0),
		'corrections_applied', coalesce(sum((results->>'applied')::int), 0),
		'corrections_found', coalesce(sum(coalesce((results->'outcomes'->>'CORRECT')::int, 0)
			+ coalesce((results->'outcomes'->>'RECOVER')::int, 0)), 0),
		'conflicts', coalesce(sum(coalesce((results->'outcomes'->>'HELD')::int, 0)
			+ coalesce((results->'outcomes'->>'AMBIGUOUS')::int, 0)
			+ coalesce((results->'outcomes'->>'BASIS_MISMATCH')::int, 0)), 0),
		'completed_at', CASE WHEN count(scope_code) > 0 AND bool_and(status IS NOT DISTINCT FROM 'SUCCEEDED')
			THEN max(finished_at) END,
		'last_success_at', (SELECT max(finished_at) FROM football.product_sync_runs
			WHERE sync_type='OFFICIAL_SOURCES' AND parameters->>'source_operation'='sync' AND status='SUCCEEDED'))
	FROM slot LEFT JOIN runs ON true`
}

func (store *PostgresProductStore) officialAutomation(ctx context.Context, engine string) (json.RawMessage, error) {
	var summary json.RawMessage
	err := store.pool.QueryRow(ctx, `WITH scoped AS (
		SELECT s.*, `+officialOutcome("$1")+` AS outcome,
		       coalesce(s.inspection->'diagnosis'->>'code', s.reason_code) AS diagnosis
		FROM football.official_source_scopes s),
	latest AS (
		SELECT DISTINCT ON (publisher_code, scope_code) publisher_code, scope_code, fixtures, results, acquired_at
		FROM football.official_source_snapshots
		ORDER BY publisher_code, scope_code, acquired_at DESC),
	-- A working scope is verified once it has a snapshot and its latest acquisition succeeded.
	working AS (
		SELECT w.publisher_code, w.scope_code, l.fixtures, l.results,
		       l.publisher_code IS NOT NULL AND coalesce(r.status, 'SUCCEEDED') = 'SUCCEEDED' AS verified
		FROM scoped w
		LEFT JOIN latest l USING (publisher_code, scope_code)
		LEFT JOIN LATERAL (SELECT status FROM football.product_sync_runs r
			WHERE r.sync_type='OFFICIAL_SOURCES' AND r.parameters->>'source_operation'='sync'
			  AND r.parameters->>'source'=w.publisher_code AND r.parameters->>'official_scope'=w.scope_code
			  AND r.status IN ('SUCCEEDED','FAILED','CANCELLED')
			ORDER BY r.requested_at DESC LIMIT 1) r ON true
		WHERE w.outcome='WORKING')
	SELECT jsonb_build_object(
		'engine', $1::text,
		'daily_cycle', (`+officialDailyCycle()+`),
		'outcomes', coalesce((SELECT jsonb_object_agg(outcome, n) FROM (
			SELECT outcome, count(*) AS n FROM scoped GROUP BY outcome) o), '{}'),
		'exceptions', coalesce((SELECT jsonb_agg(jsonb_build_object('diagnosis', diagnosis, 'scopes', n)
			ORDER BY n DESC, diagnosis) FROM (
			SELECT diagnosis, count(*) AS n FROM scoped WHERE outcome='EXCEPTION' GROUP BY diagnosis) d), '[]'),
		'inspected_by_engine', (SELECT count(*) FROM scoped
			WHERE $1<>'' AND inspection->>'engine'=$1),
		'unresolved', (SELECT count(*) FROM scoped WHERE outcome IN ('REPAIRING','EXCEPTION')),
		'next_attempt_at', (SELECT min((inspection->>'next_attempt_at')::timestamptz) FROM scoped
			WHERE outcome='EXCEPTION'),
		'repaired', (SELECT count(DISTINCT (publisher_code, scope_code)) FROM football.official_source_events
			WHERE action IN ('RESOURCE_SWITCHED','EXTRACTION_INFERRED','AUTO_MAPPED')),
		'scopes_with_snapshots', (SELECT count(*) FROM latest),
		'fixtures', (SELECT coalesce(sum(fixtures), 0) FROM latest),
		'results', (SELECT coalesce(sum(results), 0) FROM latest),
		'last_acquired_at', (SELECT max(acquired_at) FROM latest),
		'working', jsonb_build_object(
			'verified', (SELECT count(*) FROM working WHERE verified),
			'awaiting_acquisition', (SELECT count(*) FROM working WHERE NOT verified),
			'with_results', (SELECT count(*) FROM working WHERE verified AND results > 0),
			'fixtures_only', (SELECT count(*) FROM working WHERE verified AND coalesce(results, 0) = 0)),
		'scheduled_retries', (SELECT count(*) FROM scoped WHERE outcome='EXCEPTION'
			AND (inspection->>'next_attempt_at')::timestamptz > statement_timestamp()))`, engine).Scan(&summary)
	return summary, err
}
