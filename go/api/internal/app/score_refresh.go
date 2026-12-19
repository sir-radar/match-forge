package app

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

// Score refresh: the Fixtures page refreshes the scores of existing fixtures of one
// local matchday, optionally one competition. It is a RESULT_RECOVERY run scoped by
// score_refresh_matchday on its own SCORE_REFRESH lane, so it neither waits behind
// nor blocks scheduled recovery. The worker runs it under the score_only database
// write scope: it updates scores and statuses and never creates or reconciles a
// competition, team, fixture or mapping (admin Data Sync owns that). Recovered
// scores reach the page through fixture events as each provider date commits.

const (
	scoreRefreshInitiator = "fixtures-score-refresh"
	// A refresh that finished this recently is returned instead of starting another:
	// repeated clicks and concurrent readers share one provider pass.
	scoreRefreshReuseWindow = 30 * time.Second
)

var errScoreRefreshBusy = errors.New("another matchday's score refresh is running; try again shortly")

// scoreRefreshCooldown limits how rapidly one API instance starts distinct matchday refreshes.
var scoreRefreshCooldown = 5 * time.Second

type scoreRefreshInput struct {
	Date          string   `json:"date"`
	Timezone      string   `json:"timezone"`
	CompetitionID string   `json:"competition_id,omitempty"`
	FixtureIDs    []string `json:"fixture_ids,omitempty"`
}

var integrityCompetitionUUID = regexp.MustCompile(`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`)

type competitionRootResolver interface {
	ResolveCompetitionRoot(ctx context.Context, competitionID string) (string, error)
}

type activeMatchdayRunFinder interface {
	ActiveMatchdayIntegrityRun(ctx context.Context, kind, day, timezone string) (SyncRun, bool, error)
}

func (runner *CommandSyncRunner) ResolveCompetitionRoot(ctx context.Context, competitionID string) (string, error) {
	var root string
	err := runner.pool.QueryRow(ctx, `
		SELECT football.product_competition_root(pc.competition_id)::text
		FROM football.product_competitions pc
		WHERE pc.competition_id = $1::uuid`, competitionID).Scan(&root)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return "", errors.New("unknown competition_id")
		}
		return "", err
	}
	return root, nil
}

func (runner *CommandSyncRunner) ActiveMatchdayIntegrityRun(ctx context.Context, kind, day, timezone string) (SyncRun, bool, error) {
	var filter string
	switch kind {
	case "score_refresh":
		filter = "parameters->>'score_refresh_matchday' = $1 AND parameters->>'score_refresh_timezone' = $2"
	case "duplicate_resolution":
		filter = "parameters->>'duplicate_resolution_matchday' = $1 AND parameters->>'duplicate_resolution_timezone' = $2 AND COALESCE(parameters->>'date_correction_matchday', '') = '' AND COALESCE(parameters->>'duplicate_submit_payload', '') = ''"
	case "date_correction":
		filter = "parameters->>'date_correction_matchday' = $1 AND parameters->>'date_correction_timezone' = $2"
	default:
		return SyncRun{}, false, nil
	}
	run, err := scanSyncRun(runner.pool.QueryRow(ctx, syncRunSelect+`
		WHERE sync_type = 'RESULT_RECOVERY' AND status IN ('QUEUED', 'RUNNING')
		  AND COALESCE(parameters->>'competition_id', '') = ''
		  AND `+filter+`
		ORDER BY requested_at DESC LIMIT 1`, day, timezone))
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return SyncRun{}, false, nil
		}
		return SyncRun{}, false, err
	}
	return run, true, nil
}

func (application *App) resolveIntegrityCompetition(ctx context.Context, competitionID string) (string, error) {
	trimmed := strings.TrimSpace(competitionID)
	if trimmed == "" {
		return "", nil
	}
	if !integrityCompetitionUUID.MatchString(trimmed) {
		return "", errors.New("competition_id must be a UUID")
	}
	normalized := strings.ToLower(trimmed)
	if resolver, ok := application.syncRunner.(competitionRootResolver); ok {
		return resolver.ResolveCompetitionRoot(ctx, normalized)
	}
	return normalized, nil
}

type scoreRefreshFixtureOutcome struct {
	Disposition      string `json:"disposition"`
	FixtureName      string `json:"fixture_name,omitempty"`
	Reason           string `json:"reason,omitempty"`
	ConsensusApplied bool   `json:"consensus_applied,omitempty"`
	RepairWorker     string `json:"repair_worker,omitempty"`
	RepairStatus     string `json:"repair_status,omitempty"`
}

type scoreRefreshProblemFixture struct {
	FixtureID   string `json:"fixture_id"`
	FixtureName string `json:"fixture_name"`
	Disposition string `json:"disposition"`
	Reason      string `json:"reason,omitempty"`
}

type scoreRefreshStatus struct {
	RunID           string                                `json:"run_id"`
	Status          string                                `json:"status"`
	Date            string                                `json:"date"`
	Timezone        string                                `json:"timezone"`
	CompetitionID   string                                `json:"competition_id,omitempty"`
	Reused          bool                                  `json:"reused"`
	RequestedAt     time.Time                             `json:"requested_at"`
	FinishedAt      *time.Time                            `json:"finished_at"`
	Recovered       *int                                  `json:"recovered,omitempty"`
	ExecutionStatus string                                `json:"execution_status,omitempty"`
	CoverageStatus  string                                `json:"coverage_status,omitempty"`
	States          map[string]int                        `json:"states,omitempty"`
	FixtureStates   map[string]string                     `json:"fixture_states,omitempty"`
	FixtureOutcomes map[string]scoreRefreshFixtureOutcome `json:"fixture_outcomes,omitempty"`
	ProblemFixtures []scoreRefreshProblemFixture          `json:"problem_fixtures,omitempty"`
	Progress        map[string]any                        `json:"progress,omitempty"`
	Result          map[string]any                        `json:"result,omitempty"`
	Repairs         []scoreRefreshRepairView              `json:"repairs,omitempty"`
}

// Only these summary fields reach a reader; provider diagnostics never do.
var (
	scoreRefreshPhases            = map[string]bool{"EVIDENCE": true, "PROVIDERS": true, "SUMMARY": true}
	scoreRefreshOutcomes          = map[string]bool{"COMPLETE": true, "PARTIAL": true, "FAILED": true}
	scoreRefreshExecutionStatuses = map[string]bool{"SUCCEEDED": true, "PARTIAL": true, "FAILED": true}
	scoreRefreshCoverageStatuses  = map[string]bool{"COMPLETE": true, "INCOMPLETE": true, "BLOCKED": true}
	scoreRefreshProgressInts      = []string{"fixtures_in_scope", "providers_total", "providers_completed"}
	scoreRefreshResultInts        = []string{"selected", "resolved", "refreshed", "no_new_score", "unresolved",
		"failed", "unresolved_associations", "consensus_applied", "waiting_for_verification",
		"waiting_for_repair", "skipped", "temporarily_unavailable", "providers_total", "providers_failed"}
)

func safeSummaryBlock(raw interface{}, enumKey string, allowed map[string]bool, ints []string) map[string]any {
	block, ok := raw.(map[string]interface{})
	if !ok {
		return nil
	}
	view := map[string]any{}
	if value, ok := block[enumKey].(string); ok && allowed[value] {
		view[enumKey] = value
	}
	for _, key := range ints {
		if number, ok := block[key].(float64); ok && number >= 0 {
			view[key] = int(number)
		}
	}
	if len(view) == 0 {
		return nil
	}
	return view
}

// recentScoreRefreshRunner finds a refresh of the same matchday that just finished.
type recentScoreRefreshRunner interface {
	RecentScoreRefresh(ctx context.Context, day, timezone string, within time.Duration) (SyncRun, bool, error)
}

type recentScopedScoreRefreshRunner interface {
	RecentScopedScoreRefresh(ctx context.Context, day, timezone, competitionID string, within time.Duration) (SyncRun, bool, error)
}

func (runner *CommandSyncRunner) RecentScoreRefresh(ctx context.Context, day, timezone string, within time.Duration) (SyncRun, bool, error) {
	return runner.RecentScopedScoreRefresh(ctx, day, timezone, "", within)
}

func (runner *CommandSyncRunner) RecentScopedScoreRefresh(ctx context.Context, day, timezone, competitionID string, within time.Duration) (SyncRun, bool, error) {
	run, err := scanSyncRun(runner.pool.QueryRow(ctx, syncRunSelect+`
		WHERE sync_type = 'RESULT_RECOVERY' AND status = 'SUCCEEDED'
		  AND parameters->>'score_refresh_matchday' = $1
		  AND parameters->>'score_refresh_timezone' = $2
		  AND (COALESCE(parameters->>'competition_id', '') = $3
		       OR ($3 <> '' AND COALESCE(parameters->>'competition_id', '') = ''))
		  AND finished_at > clock_timestamp() - $4::interval
		ORDER BY finished_at DESC LIMIT 1`, day, timezone, competitionID, within.String()))
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return SyncRun{}, false, nil
		}
		return SyncRun{}, false, err
	}
	return run, true, nil
}

func readScoreRefreshInput(request *http.Request, now time.Time) (scoreRefreshInput, error) {
	var input scoreRefreshInput
	decoder := json.NewDecoder(http.MaxBytesReader(nil, request.Body, 128*1024))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&input); err != nil {
		return input, errors.New("invalid JSON request")
	}
	if err := decoder.Decode(&struct{}{}); err != io.EOF {
		return input, errors.New("invalid JSON request")
	}
	if input.Timezone == "" {
		input.Timezone = "UTC"
	}
	if len(input.Timezone) > 64 || input.Timezone == "Local" {
		return input, errors.New("timezone must be an IANA time zone")
	}
	location, err := time.LoadLocation(input.Timezone)
	if err != nil {
		return input, errors.New("timezone must be an IANA time zone")
	}
	day, err := time.ParseInLocation("2006-01-02", input.Date, location)
	if err != nil {
		return input, errors.New("date must be YYYY-MM-DD")
	}
	if day.After(now) {
		return input, errors.New("this matchday has not started; there are no scores to refresh")
	}
	if len(input.FixtureIDs) == 0 {
		return input, errors.New("fixture_ids must be a non-empty list of fixture UUIDs")
	}
	seen := make(map[string]struct{}, len(input.FixtureIDs))
	normalized := make([]string, 0, len(input.FixtureIDs))
	for _, rawID := range input.FixtureIDs {
		trimmed := strings.ToLower(strings.TrimSpace(rawID))
		if !integrityCompetitionUUID.MatchString(trimmed) {
			return input, errors.New("fixture_ids must contain valid UUIDs")
		}
		if _, ok := seen[trimmed]; ok {
			continue
		}
		seen[trimmed] = struct{}{}
		normalized = append(normalized, trimmed)
	}
	slices.Sort(normalized)
	input.FixtureIDs = normalized
	return input, nil
}

type scoreRefreshFixtureValidator interface {
	ValidateScoreRefreshFixtures(ctx context.Context, day, timezone, competitionID string, fixtureIDs []string) ([]string, int, error)
}

func isAwaitingResultFixture(status string, kickoff, now time.Time, scoreMissing bool) bool {
	if kickoff.After(now) {
		return false
	}
	switch status {
	case "FINISHED", "AWARDED":
		return scoreMissing
	case "POSTPONED", "CANCELLED", "ABANDONED":
		return false
	case "LIVE", "HALF_TIME":
		return !withinPlayWindow(kickoff, now)
	default:
		return true
	}
}

func (runner *CommandSyncRunner) ValidateScoreRefreshFixtures(
	ctx context.Context, day, timezone, competitionID string, fixtureIDs []string,
) ([]string, int, error) {
	if len(fixtureIDs) == 0 {
		return nil, 0, nil
	}
	location, err := time.LoadLocation(timezone)
	if err != nil {
		return nil, 0, err
	}
	parsedDay, err := time.ParseInLocation("2006-01-02", day, location)
	if err != nil {
		return nil, 0, err
	}
	windowStart := parsedDay.UTC()
	windowEnd := parsedDay.AddDate(0, 0, 1).UTC()
	var compParam *string
	if competitionID != "" {
		compParam = &competitionID
	}
	rows, err := runner.pool.Query(ctx, `
		SELECT f.fixture_id::text, f.status, f.kickoff_at, f.home_score IS NULL OR f.away_score IS NULL
		FROM football.product_fixtures f
		WHERE f.fixture_id = ANY($1::uuid[])
		  AND f.kickoff_at >= $2 AND f.kickoff_at < $3
		  AND ($4::uuid IS NULL OR football.product_competition_root(f.competition_id) = $4::uuid)
		  AND NOT EXISTS (
			  SELECT 1 FROM football.fixture_identity_resolutions r
			  WHERE r.member_fixture_id = f.fixture_id AND r.active
			    AND (r.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
			         OR r.representative_fixture_id <> f.fixture_id)
		  )`, fixtureIDs, windowStart, windowEnd, compParam)
	if err != nil {
		return nil, 0, err
	}
	defer rows.Close()

	now := time.Now().UTC()
	eligible := make([]string, 0, len(fixtureIDs))
	for rows.Next() {
		var fid, status string
		var kickoff time.Time
		var scoreMissing bool
		if scanErr := rows.Scan(&fid, &status, &kickoff, &scoreMissing); scanErr != nil {
			return nil, 0, scanErr
		}
		if isAwaitingResultFixture(status, kickoff, now, scoreMissing) {
			eligible = append(eligible, fid)
		}
	}
	if err := rows.Err(); err != nil {
		return nil, 0, err
	}
	slices.Sort(eligible)
	return eligible, len(fixtureIDs) - len(eligible), nil
}

func (application *App) validateScoreRefreshHeaders(response http.ResponseWriter, request *http.Request) bool {
	if origin := request.Header.Get("Origin"); origin != "" && origin != application.config.AllowedOrigin {
		application.publicError(response, http.StatusForbidden, "origin not allowed")
		return false
	}
	if contentType := request.Header.Get("Content-Type"); contentType != "" {
		mediaType, _, err := mime.ParseMediaType(contentType)
		if err != nil || mediaType != "application/json" {
			application.publicError(response, http.StatusUnsupportedMediaType, "Content-Type must be application/json")
			return false
		}
	}
	return true
}

func scoreRefreshCoversFixtures(view scoreRefreshStatus, fixtureIDs []string) bool {
	if len(fixtureIDs) == 0 {
		return true
	}
	if len(view.FixtureOutcomes) > 0 {
		for _, id := range fixtureIDs {
			if _, ok := view.FixtureOutcomes[id]; !ok {
				return false
			}
		}
		return true
	}
	if len(view.FixtureStates) > 0 {
		for _, id := range fixtureIDs {
			if _, ok := view.FixtureStates[id]; !ok {
				return false
			}
		}
		return true
	}
	return false
}

func (application *App) findExistingScoreRefresh(ctx context.Context, input scoreRefreshInput) (scoreRefreshStatus, int, bool, error) {
	if input.CompetitionID != "" {
		if finder, ok := application.syncRunner.(activeMatchdayRunFinder); ok {
			active, found, err := finder.ActiveMatchdayIntegrityRun(ctx, "score_refresh", input.Date, input.Timezone)
			if err != nil || found {
				return scoreRefreshView(active, true), http.StatusAccepted, found, err
			}
		}
	}
	if recent, ok := application.syncRunner.(recentScopedScoreRefreshRunner); ok {
		run, found, err := recent.RecentScopedScoreRefresh(ctx, input.Date, input.Timezone, input.CompetitionID, scoreRefreshReuseWindow)
		if err != nil || !found {
			return scoreRefreshStatus{}, 0, false, err
		}
		view := scoreRefreshView(run, true)
		if !scoreRefreshCoversFixtures(view, input.FixtureIDs) {
			return scoreRefreshStatus{}, 0, false, nil
		}
		return view, http.StatusOK, true, nil
	}
	if input.CompetitionID == "" {
		if recent, ok := application.syncRunner.(recentScoreRefreshRunner); ok {
			run, found, err := recent.RecentScoreRefresh(ctx, input.Date, input.Timezone, scoreRefreshReuseWindow)
			if err != nil || !found {
				return scoreRefreshStatus{}, 0, false, err
			}
			view := scoreRefreshView(run, true)
			if !scoreRefreshCoversFixtures(view, input.FixtureIDs) {
				return scoreRefreshStatus{}, 0, false, nil
			}
			return view, http.StatusOK, true, nil
		}
	}
	return scoreRefreshStatus{}, 0, false, nil
}

func (application *App) startScoreRefresh(response http.ResponseWriter, request *http.Request) {
	if !application.validateScoreRefreshHeaders(response, request) {
		return
	}
	input, err := readScoreRefreshInput(request, time.Now())
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	resolvedComp, err := application.resolveIntegrityCompetition(request.Context(), input.CompetitionID)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	input.CompetitionID = resolvedComp
	if validator, ok := application.syncRunner.(scoreRefreshFixtureValidator); ok {
		eligible, skipped, err := validator.ValidateScoreRefreshFixtures(
			request.Context(), input.Date, input.Timezone, input.CompetitionID, input.FixtureIDs,
		)
		if err != nil {
			application.writeSyncError(response, err)
			return
		}
		if len(eligible) == 0 {
			zero := 0
			now := time.Now().UTC()
			application.writeJSON(response, http.StatusOK, scoreRefreshStatus{
				RunID:           "noop",
				Status:          "SUCCEEDED",
				Date:            input.Date,
				Timezone:        input.Timezone,
				CompetitionID:   input.CompetitionID,
				RequestedAt:     now,
				FinishedAt:      &now,
				Recovered:       &zero,
				ExecutionStatus: "SUCCEEDED",
				CoverageStatus:  "COMPLETE",
				Result: map[string]any{
					"outcome":          "COMPLETE",
					"execution_status": "SUCCEEDED",
					"coverage_status":  "COMPLETE",
					"selected":         0,
					"resolved":         0,
					"refreshed":        0,
					"unresolved":       0,
					"failed":           0,
					"skipped":          skipped,
				},
			})
			return
		}
		input.FixtureIDs = eligible
	}
	if view, status, found, err := application.findExistingScoreRefresh(request.Context(), input); err != nil {
		application.writeSyncError(response, err)
		return
	} else if found {
		application.writeJSON(response, status, view)
		return
	}
	now := time.Now()
	if !application.allowScoreRefreshStart(input, now) {
		response.Header().Set("Retry-After", "5")
		application.publicError(response, http.StatusTooManyRequests, "score refresh is cooling down; try again shortly")
		return
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type: SyncResultRecovery, Initiator: scoreRefreshInitiator,
		ScoreRefreshMatchday: input.Date, ScoreRefreshTimezone: input.Timezone,
		ScoreRefreshFixtureIDs: strings.Join(input.FixtureIDs, ","),
		IntegrityCompetitionID: input.CompetitionID,
	})
	var conflict syncConflictError
	if errors.As(err, &conflict) {
		if isScoreRefreshOf(conflict.ActiveRun, input) {
			// The same matchday is already being refreshed: join it.
			application.writeJSON(response, http.StatusAccepted, scoreRefreshView(conflict.ActiveRun, true))
			return
		}
		response.Header().Set("Retry-After", "5")
		application.publicError(response, http.StatusConflict, errScoreRefreshBusy.Error())
		return
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.recordScoreRefreshStart(input, now)
	application.writeJSON(response, http.StatusAccepted, scoreRefreshView(run, false))
}

func scoreRefreshCooldownKey(input scoreRefreshInput) string {
	if input.CompetitionID == "" {
		return "__matchday__"
	}
	return "comp|" + input.Date + "|" + input.Timezone + "|" + input.CompetitionID
}

func (application *App) allowScoreRefreshStart(input scoreRefreshInput, now time.Time) bool {
	if scoreRefreshCooldown <= 0 {
		return true
	}
	key := scoreRefreshCooldownKey(input)
	application.scoreRefreshMu.Lock()
	defer application.scoreRefreshMu.Unlock()
	if application.scoreRefreshStarts == nil {
		return true
	}
	if input.CompetitionID == "" {
		last, ok := application.scoreRefreshStarts[key]
		if !ok || now.Sub(last) >= scoreRefreshCooldown {
			return true
		}
		return application.scoreRefreshDay == input.Date && application.scoreRefreshTZ == input.Timezone
	}
	last, ok := application.scoreRefreshStarts[key]
	return !ok || now.Sub(last) >= scoreRefreshCooldown
}

func (application *App) recordScoreRefreshStart(input scoreRefreshInput, now time.Time) {
	key := scoreRefreshCooldownKey(input)
	application.scoreRefreshMu.Lock()
	if application.scoreRefreshStarts == nil {
		application.scoreRefreshStarts = map[string]time.Time{}
	}
	application.scoreRefreshStarts[key] = now
	if input.CompetitionID == "" {
		application.scoreRefreshDay = input.Date
		application.scoreRefreshTZ = input.Timezone
	}
	application.scoreRefreshMu.Unlock()
}

func (application *App) scoreRefreshStatus(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "no-store")
	run, err := application.syncRunner.Get(request.Context(), request.PathValue("run_id"))
	if err == nil && (run.Type != SyncResultRecovery || parameterString(run.Parameters, "score_refresh_matchday") == "") {
		err = errSyncRunNotFound
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusOK, scoreRefreshView(run, false))
}

// activeScoreRefreshFinder finds the running refresh that covers a scope: the
// competition's own, or the day-wide refresh of the same matchday.
type activeScoreRefreshFinder interface {
	ActiveScoreRefresh(ctx context.Context, day, timezone, competitionID string) (SyncRun, bool, error)
}

func (runner *CommandSyncRunner) ActiveScoreRefresh(ctx context.Context, day, timezone, competitionID string) (SyncRun, bool, error) {
	run, err := scanSyncRun(runner.pool.QueryRow(ctx, syncRunSelect+`
		WHERE sync_type = 'RESULT_RECOVERY' AND status IN ('QUEUED', 'RUNNING')
		  AND parameters->>'score_refresh_matchday' = $1
		  AND parameters->>'score_refresh_timezone' = $2
		  AND COALESCE(parameters->>'competition_id', '') IN ('', $3)
		ORDER BY (COALESCE(parameters->>'competition_id', '') = $3) DESC, requested_at DESC
		LIMIT 1`, day, timezone, competitionID))
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return SyncRun{}, false, nil
		}
		return SyncRun{}, false, err
	}
	return run, true, nil
}

// findScoreRefresh lets a page that was reloaded or reopened rejoin the running
// refresh of its scope instead of starting another. 204 when none is running.
func (application *App) findScoreRefresh(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "no-store")
	query := request.URL.Query()
	timezone := valueOrDefault(query.Get("timezone"), "UTC")
	if _, err := time.LoadLocation(timezone); err != nil || timezone == "Local" || len(timezone) > 64 {
		application.publicError(response, http.StatusBadRequest, "timezone must be an IANA time zone")
		return
	}
	if _, err := time.Parse("2006-01-02", query.Get("date")); err != nil {
		application.publicError(response, http.StatusBadRequest, "date must be YYYY-MM-DD")
		return
	}
	competition, err := application.resolveIntegrityCompetition(request.Context(), query.Get("competition_id"))
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	finder, ok := application.syncRunner.(activeScoreRefreshFinder)
	if !ok {
		response.WriteHeader(http.StatusNoContent)
		return
	}
	run, found, err := finder.ActiveScoreRefresh(request.Context(), query.Get("date"), timezone, competition)
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	if !found {
		response.WriteHeader(http.StatusNoContent)
		return
	}
	application.writeJSON(response, http.StatusOK, scoreRefreshView(run, true))
}

func isScoreRefreshOf(run SyncRun, input scoreRefreshInput) bool {
	if run.Type != SyncResultRecovery ||
		parameterString(run.Parameters, "score_refresh_matchday") != input.Date ||
		parameterString(run.Parameters, "score_refresh_timezone") != input.Timezone ||
		parameterString(run.Parameters, "competition_id") != input.CompetitionID {
		return false
	}
	rawIDs := parameterString(run.Parameters, "score_refresh_fixture_ids")
	if rawIDs == "" || len(input.FixtureIDs) == 0 {
		return true
	}
	activeSet := make(map[string]struct{})
	for _, id := range strings.Split(rawIDs, ",") {
		if trimmed := strings.TrimSpace(id); trimmed != "" {
			activeSet[trimmed] = struct{}{}
		}
	}
	for _, id := range input.FixtureIDs {
		if _, ok := activeSet[id]; !ok {
			return false
		}
	}
	return true
}

func parameterString(parameters map[string]interface{}, key string) string {
	value, _ := parameters[key].(string)
	return value
}

// scoreRefreshView exposes only the outcome a reader needs, never logs or
// provider diagnostics.
func scoreRefreshView(run SyncRun, reused bool) scoreRefreshStatus {
	view := scoreRefreshStatus{
		RunID: run.ID, Status: run.Status, Reused: reused,
		Date:          parameterString(run.Parameters, "score_refresh_matchday"),
		Timezone:      parameterString(run.Parameters, "score_refresh_timezone"),
		CompetitionID: parameterString(run.Parameters, "competition_id"),
		RequestedAt:   run.RequestedAt, FinishedAt: run.FinishedAt,
	}
	if recovered, ok := run.Summary["recovered"].(float64); ok {
		count := int(recovered)
		view.Recovered = &count
	}
	if states, ok := run.Summary["matchday"].(map[string]interface{}); ok {
		view.States = map[string]int{}
		for state, count := range states {
			if number, ok := count.(float64); ok {
				view.States[state] = int(number)
			}
		}
	}
	if run.Status == "QUEUED" || run.Status == "RUNNING" {
		view.Progress = safeSummaryBlock(run.Summary["progress"], "phase", scoreRefreshPhases, scoreRefreshProgressInts)
	} else {
		view.Result = safeSummaryBlock(run.Summary["result"], "outcome", scoreRefreshOutcomes, scoreRefreshResultInts)
		if rawResult, ok := run.Summary["result"].(map[string]interface{}); ok {
			if execStatus, ok := rawResult["execution_status"].(string); ok && scoreRefreshExecutionStatuses[execStatus] {
				view.ExecutionStatus = execStatus
				if view.Result != nil {
					view.Result["execution_status"] = execStatus
				}
			}
			if covStatus, ok := rawResult["coverage_status"].(string); ok && scoreRefreshCoverageStatuses[covStatus] {
				view.CoverageStatus = covStatus
				if view.Result != nil {
					view.Result["coverage_status"] = covStatus
				}
			}
		}
		if view.ExecutionStatus == "" {
			if execStatus, ok := run.Summary["execution_status"].(string); ok && scoreRefreshExecutionStatuses[execStatus] {
				view.ExecutionStatus = execStatus
			}
		}
		if view.CoverageStatus == "" {
			if covStatus, ok := run.Summary["coverage_status"].(string); ok && scoreRefreshCoverageStatuses[covStatus] {
				view.CoverageStatus = covStatus
			}
		}
	}
	if fixtures, ok := run.Summary["fixture_states"].(map[string]interface{}); ok {
		view.FixtureStates = map[string]string{}
		for fixture, state := range fixtures {
			if text, ok := state.(string); ok {
				view.FixtureStates[fixture] = text
			}
		}
	}
	if outcomes, ok := run.Summary["fixture_outcomes"].(map[string]interface{}); ok {
		view.FixtureOutcomes = map[string]scoreRefreshFixtureOutcome{}
		for fixture, raw := range outcomes {
			item, ok := raw.(map[string]interface{})
			if !ok {
				continue
			}
			disp, _ := item["disposition"].(string)
			if disp == "" {
				continue
			}
			fname, _ := item["fixture_name"].(string)
			reason, _ := item["reason"].(string)
			consensusApplied, _ := item["consensus_applied"].(bool)
			repairWorker, _ := item["repair_worker"].(string)
			repairStatus, _ := item["repair_status"].(string)
			view.FixtureOutcomes[fixture] = scoreRefreshFixtureOutcome{
				Disposition:      disp,
				FixtureName:      fname,
				Reason:           reason,
				ConsensusApplied: consensusApplied,
				RepairWorker:     repairWorker,
				RepairStatus:     repairStatus,
			}
		}
	}
	if problems, ok := run.Summary["problem_fixtures"].([]interface{}); ok {
		for _, raw := range problems {
			item, ok := raw.(map[string]interface{})
			if !ok {
				continue
			}
			fid, _ := item["fixture_id"].(string)
			fname, _ := item["fixture_name"].(string)
			disp, _ := item["disposition"].(string)
			if fid == "" && fname == "" {
				continue
			}
			view.ProblemFixtures = append(view.ProblemFixtures, scoreRefreshProblemFixture{
				FixtureID:   fid,
				FixtureName: valueOrDefault(fname, fid),
				Disposition: disp,
				Reason:      stringValue(item["reason"]),
			})
		}
	}
	if repairs, ok := run.Summary["repair_dispatches"].([]interface{}); ok {
		for _, raw := range repairs {
			item, ok := raw.(map[string]interface{})
			if !ok {
				continue
			}
			worker, _ := item["worker"].(string)
			status, _ := item["status"].(string)
			if worker == "" || status == "" {
				continue
			}
			rv := scoreRefreshRepairView{
				Worker:           worker,
				Status:           status,
				IssueTypes:       stringSlice(item["issue_types"]),
				FixtureCount:     intValue(item["fixture_count"]),
				FailureReason:    stringValue(item["failure_reason"]),
				AffectedFixtures: parseAffectedFixtures(item["affected_fixtures"]),
			}
			if runID, ok := item["run_id"].(string); ok && runID != "" {
				rv.RunID = runID
			}
			view.Repairs = append(view.Repairs, rv)
		}
	}
	return view
}

func stringValue(raw interface{}) string {
	text, _ := raw.(string)
	return text
}

func parseAffectedFixtures(raw interface{}) []scoreRefreshAffectedFixture {
	items, ok := raw.([]interface{})
	if !ok || len(items) == 0 {
		return nil
	}
	out := make([]scoreRefreshAffectedFixture, 0, len(items))
	for _, rawItem := range items {
		m, ok := rawItem.(map[string]interface{})
		if !ok {
			continue
		}
		fid, _ := m["fixture_id"].(string)
		fname, _ := m["fixture_name"].(string)
		if fid == "" && fname == "" {
			continue
		}
		out = append(out, scoreRefreshAffectedFixture{
			FixtureID:       fid,
			FixtureName:     valueOrDefault(fname, fid),
			CompetitionName: stringValue(m["competition_name"]),
			IssueType:       stringValue(m["issue_type"]),
			IssueLabel:      stringValue(m["issue_label"]),
		})
	}
	return out
}
