package app

import (
	"context"
	"errors"
	"net/http"
	"time"

	"github.com/jackc/pgx/v5"
)

// Correct Fixture Dates: the Fixtures page asks the governed kickoff-authority,
// reschedule-twin and duplicate-consolidation rules to verify and relocate wrong-day
// fixtures on one local matchday. It reuses the RESULT_RECOVERY sync run machinery
// on the DUPLICATE_RESOLUTION lane so it serializes cleanly with duplicate merges,
// backups and storage lifecycle without blocking Score Sync or scheduled recovery.

const (
	fixtureDateCorrectionInitiator   = "fixtures-date-correction"
	fixtureDateCorrectionReuseWindow = 15 * time.Second
)

var errFixtureDateCorrectionBusy = errors.New("another matchday's fixture correction or duplicate resolution is running; try again shortly")

type fixtureDateCorrectionStatus struct {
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

type recentFixtureDateCorrectionRunner interface {
	RecentFixtureDateCorrection(ctx context.Context, day, timezone string, within time.Duration) (SyncRun, bool, error)
}

type recentScopedFixtureDateCorrectionRunner interface {
	RecentScopedFixtureDateCorrection(ctx context.Context, day, timezone, competitionID string, within time.Duration) (SyncRun, bool, error)
}

func (runner *CommandSyncRunner) RecentFixtureDateCorrection(ctx context.Context, day, timezone string, within time.Duration) (SyncRun, bool, error) {
	return runner.RecentScopedFixtureDateCorrection(ctx, day, timezone, "", within)
}

func (runner *CommandSyncRunner) RecentScopedFixtureDateCorrection(ctx context.Context, day, timezone, competitionID string, within time.Duration) (SyncRun, bool, error) {
	run, err := scanSyncRun(runner.pool.QueryRow(ctx, syncRunSelect+`
		WHERE sync_type = 'RESULT_RECOVERY' AND status = 'SUCCEEDED'
		  AND parameters->>'date_correction_matchday' = $1
		  AND parameters->>'date_correction_timezone' = $2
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

func (application *App) findExistingFixtureDateCorrection(ctx context.Context, input scoreRefreshInput) (fixtureDateCorrectionStatus, int, bool, error) {
	if input.CompetitionID != "" {
		if finder, ok := application.syncRunner.(activeMatchdayRunFinder); ok {
			active, found, err := finder.ActiveMatchdayIntegrityRun(ctx, "date_correction", input.Date, input.Timezone)
			if err != nil || found {
				return fixtureDateCorrectionView(active, true), http.StatusAccepted, found, err
			}
		}
	}
	if recent, ok := application.syncRunner.(recentScopedFixtureDateCorrectionRunner); ok {
		run, found, err := recent.RecentScopedFixtureDateCorrection(ctx, input.Date, input.Timezone, input.CompetitionID, fixtureDateCorrectionReuseWindow)
		return fixtureDateCorrectionView(run, true), http.StatusOK, found, err
	}
	if input.CompetitionID == "" {
		if recent, ok := application.syncRunner.(recentFixtureDateCorrectionRunner); ok {
			run, found, err := recent.RecentFixtureDateCorrection(ctx, input.Date, input.Timezone, fixtureDateCorrectionReuseWindow)
			return fixtureDateCorrectionView(run, true), http.StatusOK, found, err
		}
	}
	return fixtureDateCorrectionStatus{}, 0, false, nil
}

func (application *App) startFixtureDateCorrection(response http.ResponseWriter, request *http.Request) {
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
	if view, status, found, err := application.findExistingFixtureDateCorrection(request.Context(), input); err != nil {
		application.writeSyncError(response, err)
		return
	} else if found {
		application.writeJSON(response, status, view)
		return
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type:                   SyncResultRecovery,
		Initiator:              fixtureDateCorrectionInitiator,
		DateCorrectionMatchday: input.Date,
		DateCorrectionTimezone: input.Timezone,
		IntegrityCompetitionID: input.CompetitionID,
	})
	var conflict syncConflictError
	if errors.As(err, &conflict) {
		if isFixtureDateCorrectionOf(conflict.ActiveRun, input) {
			application.writeJSON(response, http.StatusAccepted, fixtureDateCorrectionView(conflict.ActiveRun, true))
			return
		}
		response.Header().Set("Retry-After", "5")
		application.publicError(response, http.StatusConflict, errFixtureDateCorrectionBusy.Error())
		return
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, fixtureDateCorrectionView(run, false))
}

func (application *App) fixtureDateCorrectionStatus(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "no-store")
	run, err := application.syncRunner.Get(request.Context(), request.PathValue("run_id"))
	if err == nil && (run.Type != SyncResultRecovery || parameterString(run.Parameters, "date_correction_matchday") == "") {
		err = errSyncRunNotFound
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusOK, fixtureDateCorrectionView(run, false))
}

func isFixtureDateCorrectionOf(run SyncRun, input scoreRefreshInput) bool {
	return run.Type == SyncResultRecovery &&
		parameterString(run.Parameters, "date_correction_matchday") == input.Date &&
		parameterString(run.Parameters, "date_correction_timezone") == input.Timezone &&
		parameterString(run.Parameters, "competition_id") == input.CompetitionID
}

// fixtureDateCorrectionView exposes only the governed correction summary, never logs.
func fixtureDateCorrectionView(run SyncRun, reused bool) fixtureDateCorrectionStatus {
	view := fixtureDateCorrectionStatus{
		RunID:         run.ID,
		Status:        run.Status,
		Reused:        reused,
		Date:          parameterString(run.Parameters, "date_correction_matchday"),
		Timezone:      parameterString(run.Parameters, "date_correction_timezone"),
		CompetitionID: parameterString(run.Parameters, "competition_id"),
		RequestedAt:   run.RequestedAt,
		StartedAt:     run.StartedAt,
		FinishedAt:    run.FinishedAt,
	}
	if _, ok := run.Summary["policy_version"]; ok {
		view.Result = map[string]interface{}{}
		for _, key := range []string{
			"status",
			"fixtures_examined",
			"awaiting_results_examined",
			"awaiting_results_resolved",
			"suspicious_detected",
			"incorrectly_dated_identified",
			"relocated",
			"duplicates_consolidated",
			"unconfirmed_resolved",
			"missing_results_recovered",
			"statuses_corrected",
			"confirmed_correct",
			"inconclusive_unverified",
			"awaiting_evidence",
			"owner_intervention_required",
			"remaining_actionable",
			"deferred_work",
			"unique_fixtures_remediated",
			"duration_ms",
			"relocations",
			"unresolved_cases",
			"affected_dates",
			"provider_errors",
			"errors",
			"window",
		} {
			if value, ok := run.Summary[key]; ok {
				view.Result[key] = value
			}
		}
	}
	return view
}
