package app

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"time"

	"github.com/jackc/pgx/v5"
)

// Composed owner workflows. Each one runs the same transitions as the
// individual actions and leaves each stage on record: the access review and
// schedule as lifecycle events, the tests as source reviews, and the job as a
// sync run.

const externalDefaultTimezone = "Africa/Lagos"

var errExternalNotQualified = errors.New(
	"the qualification tests did not qualify this revision, or the source changed while it was tested; the source was not activated")

// onboardExternalSource registers a draft and starts its inspection, which
// detects a mapping and previews the predictions it finds.
func (application *App) onboardExternalSource(
	response http.ResponseWriter, request *http.Request, store *PostgresProductStore, code string, input externalSourceInput,
) {
	var existing string
	err := store.pool.QueryRow(request.Context(), `SELECT name FROM football.external_prediction_sources
		WHERE source_code=$1`, code).Scan(&existing)
	if err == nil {
		application.writeJSON(response, http.StatusConflict, map[string]string{
			"error": "This website is already registered as " + existing + ".", "source": code,
		})
		return
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		application.writeExternalSourceError(response, err)
		return
	}
	input.Action = "create"
	if err = store.changeExternalSource(request.Context(), code, input); err != nil {
		application.writeExternalSourceError(response, err)
		return
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type: SyncExternalPredictions, Date: input.Date, ExternalSource: code,
		ExternalOperation: "inspect", ExternalTimezone: externalTimezoneOrDefault(input.Timezone),
	})
	if err != nil {
		// The draft is kept; the registry offers Complete Setup to inspect it later.
		application.writeJSON(response, http.StatusCreated, map[string]string{
			"source": code, "error": "The source was added, but its website check could not start: " + err.Error(),
		})
		return
	}
	application.writeJSON(response, http.StatusAccepted, map[string]string{
		"source": code, "run_id": run.ID, "status": run.Status,
	})
}

// approveAndActivateSource records the owner's access declaration and the
// proposed schedule, then starts one qualification job. The runner activates
// the exact candidate only when both fresh tests qualify it.
func (application *App) approveAndActivateSource(
	response http.ResponseWriter, request *http.Request, code string, input externalSourceInput,
) {
	timezone := externalTimezoneOrDefault(input.Timezone)
	if !externalTimezone.MatchString(timezone) {
		application.writeExternalSourceError(response, errSourceRequest)
		return
	}
	version := ""
	if input.Version != nil {
		version = strconv.Itoa(*input.Version)
	}
	run, err := application.syncRunner.Start(request.Context(), SyncRequest{
		Type: SyncExternalPredictions, Date: input.Date, ExternalSource: code,
		ExternalOperation: "qualify", ExternalTimezone: timezone, ExternalVersion: version, externalApproval: &input,
	})
	if errors.Is(err, errSourceTransition) || errors.Is(err, errSourceRequest) || errors.Is(err, errProductNotFound) {
		application.writeExternalSourceError(response, err)
		return
	}
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	application.writeJSON(response, http.StatusAccepted, run)
}

func recordExternalApproval(ctx context.Context, tx pgx.Tx, code string, input externalSourceInput) error {
	state, err := loadExternalSettings(ctx, tx, code)
	if err != nil {
		return err
	}
	if !externalApprovalAllowed(state, input.Version) {
		return errSourceTransition
	}
	review := input
	review.Action = "review_access"
	if err = reviewExternalAccess(ctx, tx, code, state, review); err != nil {
		return err
	}
	if input.ScheduleHour != nil {
		schedule := input
		schedule.Action = "schedule"
		schedule.Reason = externalActionReasons["schedule"]
		if err = scheduleExternalSource(ctx, tx, code, state, schedule); err != nil {
			return err
		}
	}
	return nil
}

func externalApprovalAllowed(state externalSourceSettings, version *int) bool {
	lifecycle := ExternalLifecycle(state.Lifecycle)
	if lifecycle.IsRetired() || !sameExternalVersion(state.Candidate, version) {
		return false
	}
	if lifecycle == ExternalLifecycleActive && sameExternalVersion(state.Approved, version) {
		return false
	}
	return state.Engine == "CUSTOM" || (state.Engine == "DECLARATIVE" && version != nil)
}

func externalTimezoneOrDefault(timezone string) string {
	if timezone == "" {
		return externalDefaultTimezone
	}
	return timezone
}

// finishExternalQualification publishes the activation and terminal status
// together. A stop or lease loss that wins the run update cannot activate it.
func (runner *CommandSyncRunner) finishExternalQualification(ctx context.Context, runID string, request SyncRequest, summary []byte) error {
	tx, err := runner.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	result, err := tx.Exec(ctx, completeSyncRun, runID, "SUCCEEDED", summary, nil)
	if err != nil || result.RowsAffected() == 0 {
		return err
	}
	if err = activateQualifiedSource(ctx, tx, runID, request); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

// activateQualifiedSource finishes an Approve & Activate job. It reuses the
// manual activation transition, so the same access-review and two-test rule
// applies. A retried job finds the revision already active and does nothing.
func activateQualifiedSource(ctx context.Context, tx pgx.Tx, runID string, request SyncRequest) error {
	var version *int
	if request.ExternalVersion != "" {
		parsed, err := strconv.Atoi(request.ExternalVersion)
		if err != nil {
			return errSourceRequest
		}
		version = &parsed
	}
	state, err := loadExternalSettings(ctx, tx, request.ExternalSource)
	if err != nil {
		return err
	}
	if ExternalLifecycle(state.Lifecycle) == ExternalLifecycleActive && sameExternalVersion(state.Approved, version) {
		return nil
	}
	err = approveExternalSource(ctx, tx, request.ExternalSource, state, externalSourceInput{
		Action: "activate", Version: version,
		Reason: fmt.Sprintf("Owner approved with Approve & Activate; qualified by source job %s", runID),
	})
	if errors.Is(err, errSourceTransition) {
		return errExternalNotQualified
	}
	return err
}

// saveExternalSettings applies related edits together: a changed mapping
// becomes a new candidate revision and the schedule is updated in the same
// transaction. The approved revision keeps collecting until it is re-approved.
func saveExternalSettings(ctx context.Context, tx pgx.Tx, code string, state externalSourceSettings, input externalSourceInput) error {
	if len(input.Configuration) > 0 {
		if err := saveExternalConfiguration(ctx, tx, code, state, input); err != nil {
			return err
		}
	}
	return scheduleExternalSource(ctx, tx, code, state, input)
}

// externalRetryBlockedUntil returns when a rate-limited or cooling-down
// source may be requested again for a prediction day.
func externalRetryBlockedUntil(ctx context.Context, store *PostgresProductStore, code string) (*time.Time, error) {
	var until *time.Time
	err := store.pool.QueryRow(ctx, `SELECT max(collected_at)+interval '30 minutes'
		FROM (
			SELECT status,collected_at,operational_error FROM football.external_prediction_collection_attempts
			WHERE source_code=$1 AND attempted ORDER BY collected_at DESC,attempt_id DESC LIMIT 1
		) latest
		WHERE collected_at > clock_timestamp()-interval '30 minutes'
		  AND (status IN ('RATE_LIMITED','HTTP_TRANSIENT','TRANSPORT_FAILED','TECHNICALLY_UNAVAILABLE')
		    OR (status='PARTIAL' AND operational_error))`, code).Scan(&until)
	return until, err
}
