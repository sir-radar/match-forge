package app

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"time"

	"github.com/jackc/pgx/v5"
)

// Resolve Duplicates: the Fixtures page asks the governed duplicate rules
// (same-day, cross-kickoff and Mark as Duplicate's assessment) to settle one local
// matchday now. It reuses the Score Sync run machinery: a RESULT_RECOVERY run
// carrying duplicate_resolution_matchday, which runs `resolve-duplicates` and claims
// its own DUPLICATE_RESOLUTION lane, so it neither waits behind nor blocks Score Sync
// or scheduled recovery. Corrected fixtures reach the page through the existing
// fixture events; the run summary lists what changed and what remains.

const (
	duplicateResolutionInitiator = "fixtures-duplicate-resolution"
	// Repeated clicks within this window share one finished run.
	duplicateResolutionReuseWindow = 15 * time.Second
)

// The daily incremental run (AUTONOMOUS_DUPLICATE_PREREQUISITES_V1): yesterday to
// two days ahead, so new copies, late results and evidence that arrived since the
// last run are settled without a click. One day at a time on the same lane.
const (
	duplicateResolutionScheduleInitiator = "scheduled-duplicate-resolution"
	duplicateResolutionScheduleTimezone  = "UTC"
	duplicateResolutionScheduleRetry     = time.Minute
	duplicateResolutionScheduleAttempts  = 120
	// Governed duplicate deletion after the last day's run: a bounded nightly cycle
	// that resumes where the previous one stopped (AUTHORIZE_AUTOMATED_GOVERNED_DUPLICATE_DELETION_V1).
	duplicateResolutionDeletionMinutes = 45
)

var duplicateResolutionScheduleDays = []int{-1, 0, 1, 2}

func (application *App) runDuplicateResolutionSchedule(ctx context.Context) {
	if _, durable := application.syncRunner.(*CommandSyncRunner); !durable {
		return
	}
	ticker := time.NewTicker(time.Hour)
	defer ticker.Stop()
	swept := ""
	for {
		if today := time.Now().UTC().Format("2006-01-02"); today != swept {
			application.sweepRecentDuplicates(ctx)
			swept = today
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// sweepRecentDuplicates starts each day's run once the lane is free; a day still
// busy after the bounded retries waits for tomorrow's sweep or a click.
func (application *App) sweepRecentDuplicates(ctx context.Context) {
	now := time.Now().UTC()
	for index, offset := range duplicateResolutionScheduleDays {
		day := now.AddDate(0, 0, offset).Format("2006-01-02")
		last := index == len(duplicateResolutionScheduleDays)-1
		for attempt := 0; attempt < duplicateResolutionScheduleAttempts && ctx.Err() == nil; attempt++ {
			_, err := application.syncRunner.Start(ctx, SyncRequest{
				Type: SyncResultRecovery, Initiator: duplicateResolutionScheduleInitiator,
				DuplicateResolutionMatchday: day, DuplicateResolutionTimezone: duplicateResolutionScheduleTimezone,
				DuplicateResolutionDeletion: last,
			})
			if err == nil {
				break
			}
			var conflict syncConflictError
			if !errors.As(err, &conflict) && !errors.Is(err, errSyncAlreadyRunning) {
				application.logger.Warn("scheduled duplicate resolution failed to start", "date", day, "error", err)
				break
			}
			select {
			case <-ctx.Done():
				return
			case <-time.After(duplicateResolutionScheduleRetry):
			}
		}
	}
}

var errDuplicateResolutionBusy = errors.New("another matchday's duplicates are being resolved; try again shortly")

type duplicateResolutionStatus struct {
	RunID         string                 `json:"run_id"`
	Status        string                 `json:"status"`
	Date          string                 `json:"date"`
	Timezone      string                 `json:"timezone"`
	CompetitionID string                 `json:"competition_id,omitempty"`
	Reused        bool                   `json:"reused"`
	RequestedAt   time.Time              `json:"requested_at"`
	StartedAt     *time.Time             `json:"started_at"`
	FinishedAt    *time.Time             `json:"finished_at"`
	Result        map[string]interface{} `json:"result,omitempty"`
}

type recentDuplicateResolutionRunner interface {
	RecentDuplicateResolution(ctx context.Context, day, timezone string, within time.Duration) (SyncRun, bool, error)
}

type recentScopedDuplicateResolutionRunner interface {
	RecentScopedDuplicateResolution(ctx context.Context, day, timezone, competitionID string, within time.Duration) (SyncRun, bool, error)
}

func (runner *CommandSyncRunner) RecentDuplicateResolution(ctx context.Context, day, timezone string, within time.Duration) (SyncRun, bool, error) {
	return runner.RecentScopedDuplicateResolution(ctx, day, timezone, "", within)
}

func (runner *CommandSyncRunner) RecentScopedDuplicateResolution(ctx context.Context, day, timezone, competitionID string, within time.Duration) (SyncRun, bool, error) {
	run, err := scanSyncRun(runner.pool.QueryRow(ctx, syncRunSelect+`
		WHERE sync_type = 'RESULT_RECOVERY' AND status = 'SUCCEEDED'
		  AND parameters->>'duplicate_resolution_matchday' = $1
		  AND parameters->>'duplicate_resolution_timezone' = $2
		  AND (COALESCE(parameters->>'competition_id', '') = $3
		       OR ($3 <> '' AND COALESCE(parameters->>'competition_id', '') = ''))
		  AND COALESCE(parameters->>'date_correction_matchday', '') = ''
		  AND COALESCE(parameters->>'duplicate_submit_payload', '') = ''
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

// readMatchdayInput accepts any historical, current or upcoming day.
func readMatchdayInput(request *http.Request) (scoreRefreshInput, error) {
	var input scoreRefreshInput
	decoder := json.NewDecoder(http.MaxBytesReader(nil, request.Body, 4*1024))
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
	if _, err := time.ParseInLocation("2006-01-02", input.Date, location); err != nil {
		return input, errors.New("date must be YYYY-MM-DD")
	}
	return input, nil
}

func (application *App) findExistingDuplicateResolution(ctx context.Context, input scoreRefreshInput) (duplicateResolutionStatus, int, bool, error) {
	if input.CompetitionID != "" {
		if finder, ok := application.syncRunner.(activeMatchdayRunFinder); ok {
			active, found, err := finder.ActiveMatchdayIntegrityRun(ctx, "duplicate_resolution", input.Date, input.Timezone)
			if err != nil || found {
				return duplicateResolutionView(active, true), http.StatusAccepted, found, err
			}
		}
	}
	if recent, ok := application.syncRunner.(recentScopedDuplicateResolutionRunner); ok {
		run, found, err := recent.RecentScopedDuplicateResolution(ctx, input.Date, input.Timezone, input.CompetitionID, duplicateResolutionReuseWindow)
		return duplicateResolutionView(run, true), http.StatusOK, found, err
	}
	if input.CompetitionID == "" {
		if recent, ok := application.syncRunner.(recentDuplicateResolutionRunner); ok {
			run, found, err := recent.RecentDuplicateResolution(ctx, input.Date, input.Timezone, duplicateResolutionReuseWindow)
			return duplicateResolutionView(run, true), http.StatusOK, found, err
		}
	}
	return duplicateResolutionStatus{}, 0, false, nil
}

func (application *App) startDuplicateResolution(response http.ResponseWriter, request *http.Request) {
	input, err := readMatchdayInput(request)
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
	if view, status, found, err := application.findExistingDuplicateResolution(request.Context(), input); err != nil {
		application.writeSyncError(response, err)
		return
	} else if found {
		application.writeJSON(response, status, view)
		return
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type: SyncResultRecovery, Initiator: duplicateResolutionInitiator,
		DuplicateResolutionMatchday: input.Date, DuplicateResolutionTimezone: input.Timezone,
		IntegrityCompetitionID: input.CompetitionID,
	})
	var conflict syncConflictError
	if errors.As(err, &conflict) {
		if isDuplicateResolutionOf(conflict.ActiveRun, input) {
			application.writeJSON(response, http.StatusAccepted, duplicateResolutionView(conflict.ActiveRun, true))
			return
		}
		response.Header().Set("Retry-After", "5")
		application.publicError(response, http.StatusConflict, errDuplicateResolutionBusy.Error())
		return
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, duplicateResolutionView(run, false))
}

func (application *App) duplicateResolutionStatus(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "no-store")
	run, err := application.syncRunner.Get(request.Context(), request.PathValue("run_id"))
	if err == nil && (run.Type != SyncResultRecovery || parameterString(run.Parameters, "duplicate_resolution_matchday") == "" || parameterString(run.Parameters, "date_correction_matchday") != "" || parameterString(run.Parameters, "duplicate_submit_payload") != "") {
		err = errSyncRunNotFound
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusOK, duplicateResolutionView(run, false))
}

func isDuplicateResolutionOf(run SyncRun, input scoreRefreshInput) bool {
	return run.Type == SyncResultRecovery &&
		parameterString(run.Parameters, "date_correction_matchday") == "" &&
		parameterString(run.Parameters, "duplicate_submit_payload") == "" &&
		parameterString(run.Parameters, "duplicate_resolution_matchday") == input.Date &&
		parameterString(run.Parameters, "duplicate_resolution_timezone") == input.Timezone &&
		parameterString(run.Parameters, "competition_id") == input.CompetitionID
}

// duplicateResolutionView exposes the resolution summary, never logs.
func duplicateResolutionView(run SyncRun, reused bool) duplicateResolutionStatus {
	view := duplicateResolutionStatus{
		RunID: run.ID, Status: run.Status, Reused: reused,
		Date:          parameterString(run.Parameters, "duplicate_resolution_matchday"),
		Timezone:      parameterString(run.Parameters, "duplicate_resolution_timezone"),
		CompetitionID: parameterString(run.Parameters, "competition_id"),
		RequestedAt:   run.RequestedAt, StartedAt: run.StartedAt, FinishedAt: run.FinishedAt,
	}
	if _, ok := run.Summary["policy_version"]; ok {
		view.Result = map[string]interface{}{}
		for _, key := range []string{"status", "fixtures_examined", "awaiting_results_examined",
			"awaiting_results_resolved", "reassigned_orphans_consolidated", "reschedule_twins_consolidated",
			"scores_recovered", "statuses_corrected", "unique_fixtures_remediated", "resolved", "outcomes",
			"kickoff_corrections", "aliases", "remaining", "dismissed", "dispositions", "team_identity",
			"unexamined_clusters", "cluster_errors", "failures", "failure_counts", "permission_refusals",
			"duration_ms", "affected_dates", "window"} {
			if value, ok := run.Summary[key]; ok {
				view.Result[key] = value
			}
		}
	}
	return view
}
