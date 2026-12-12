package app

import (
	"context"
	"errors"
	"fmt"
	"math"
	"path/filepath"
	"time"

	"github.com/jackc/pgx/v5"
)

const errAutoBackfillCancelled = "cancelled: automatic Soccerway historical backfill is disabled (manual-only policy)"

// A completed active session returns the live lane to the scheduler promptly.
// Empty automatic sessions and provider failures keep the normal cadence.
func (runner *CommandSyncRunner) notifySoccerwayLiveHandoff(request SyncRequest, status, ended string) {
	if request.Type != SyncSoccerwayLive || status != string(SyncRunSucceeded) || (!request.SoccerwayManual && ended != "SESSION_LIMIT") {
		return
	}
	select {
	case runner.soccerwayLiveHandoff <- struct{}{}:
	default:
	}
}

func (runner *CommandSyncRunner) wakeSoccerwayDispatch() {
	if runner == nil || runner.soccerwayDispatchWake == nil {
		return
	}
	select {
	case runner.soccerwayDispatchWake <- struct{}{}:
	default:
	}
}

const manualSoccerwayWaiting = `status='QUEUED' AND worker_id IS NULL AND parameters->>'soccerway_manual'='true'`

func isManualSoccerwayRun(parameters map[string]interface{}) bool {
	manual, _ := parameters["soccerway_manual"].(bool)
	return manual
}

func lockSoccerwayDispatch(ctx context.Context, tx pgx.Tx, kind SyncType) error {
	_, err := tx.Exec(ctx, `SELECT pg_advisory_xact_lock(hashtextextended('matchforge/soccerway/' || $1, 0))`, kind)
	return err
}

func (runner *CommandSyncRunner) enqueueSoccerwayManual(
	ctx context.Context, request SyncRequest, id, path string, end *time.Time, parameters []byte,
) (SyncRun, error) {
	if err := requireSoccerwayQueueSchema(ctx, runner.pool); err != nil {
		return SyncRun{}, err
	}
	tx, err := runner.pool.Begin(ctx)
	if err != nil {
		return SyncRun{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	if err = lockSoccerwayDispatch(ctx, tx, request.Type); err != nil {
		return SyncRun{}, err
	}
	// Equivalent active scopes join even if one used the end date as an explicit start.
	err = tx.QueryRow(ctx, `
		SELECT run_id::text FROM football.product_sync_runs
		WHERE sync_type=$1 AND status IN ('QUEUED','RUNNING')
		  AND parameters->>'soccerway_manual'='true'
		  AND requested_date IS NOT DISTINCT FROM $2::date
		  AND coalesce(nullif(parameters->>'from_date','')::date,requested_date)
		    IS NOT DISTINCT FROM coalesce(nullif($3,'')::date,$2::date)
		ORDER BY requested_at,run_id LIMIT 1`, request.Type, end, request.FromDate).Scan(&id)
	if errors.Is(err, pgx.ErrNoRows) {
		_, err = tx.Exec(ctx, `
			INSERT INTO football.product_sync_runs
			    (run_id,sync_type,status,requested_date,parameters,log_path)
			VALUES ($1,$2,'QUEUED',$3,$4,$5)`, id, request.Type, end, parameters, path)
	}
	if err != nil {
		return SyncRun{}, err
	}
	if err = tx.Commit(ctx); err != nil {
		return SyncRun{}, err
	}
	runner.wakeSoccerwayDispatch()
	return runner.Get(ctx, id)
}

// cancelAutomaticSoccerwayBackfills cancels any legacy queued or running
// automatic SOCCERWAY_BACKFILL runs without discarding committed data.
func (runner *CommandSyncRunner) cancelAutomaticSoccerwayBackfills(ctx context.Context) (int, error) {
	if err := requireSoccerwayQueueSchema(ctx, runner.pool); err != nil {
		return 0, err
	}
	rows, err := runner.pool.Query(ctx, `
		UPDATE football.product_sync_runs
		SET status = 'CANCELLED', finished_at = clock_timestamp(), error_message = $1
		WHERE sync_type = 'SOCCERWAY_BACKFILL'
		  AND status IN ('QUEUED', 'RUNNING')
		  AND coalesce(parameters->>'soccerway_manual', 'false') <> 'true'
		RETURNING run_id::text`, errAutoBackfillCancelled)
	if err != nil {
		return 0, err
	}
	cancelledIDs, err := pgx.CollectRows(rows, pgx.RowTo[string])
	if err != nil {
		return 0, err
	}
	for _, id := range cancelledIDs {
		runner.mu.Lock()
		control := runner.active[id]
		runner.mu.Unlock()
		if control != nil {
			control.cancel(errRunStoppedByOperator)
		}
	}
	if len(cancelledIDs) > 0 {
		runner.wakeSoccerwayDispatch()
	}
	return len(cancelledIDs), nil
}

func (runner *CommandSyncRunner) prepareSoccerwayLane(ctx context.Context, kind SyncType) error {
	if err := requireSoccerwayQueueSchema(ctx, runner.pool); err != nil {
		return err
	}
	if kind == SyncSoccerwayBackfill {
		if _, err := runner.cancelAutomaticSoccerwayBackfills(ctx); err != nil {
			return err
		}
	}
	return runner.expireSoccerwayLease(ctx, kind)
}

func (runner *CommandSyncRunner) dispatchSoccerwayManual(ctx context.Context, kind SyncType) error {
	if err := runner.prepareSoccerwayLane(ctx, kind); err != nil {
		return err
	}
	tx, err := runner.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	if err = lockSoccerwayDispatch(ctx, tx, kind); err != nil {
		return err
	}
	run, err := scanSyncRun(tx.QueryRow(ctx, syncRunSelect+` WHERE sync_type=$1 AND `+manualSoccerwayWaiting+`
		AND NOT EXISTS (SELECT 1 FROM football.product_sync_run_lane_claims
		                WHERE lane=ANY(football.sync_run_lanes($1,'{}')))
		ORDER BY requested_at,run_id LIMIT 1 FOR UPDATE`, kind))
	if errors.Is(err, pgx.ErrNoRows) {
		return tx.Commit(ctx)
	}
	if err != nil {
		return err
	}
	if err = soccerwayDispatchWaits(ctx, tx, kind); routineStartRefusal(err) {
		return tx.Commit(ctx)
	} else if err != nil {
		return err
	}
	return runner.reserveSoccerwayRun(ctx, tx, run)
}

func (runner *CommandSyncRunner) reserveSoccerwayRun(ctx context.Context, tx pgx.Tx, run SyncRun) error {
	request := syncRequestFromRun(run)
	args, err := syncCommandArgs(request)
	if err != nil {
		return err
	}
	if _, err = tx.Exec(ctx, `UPDATE football.product_sync_runs
		SET worker_id=run_id::text, heartbeat_at=clock_timestamp() WHERE run_id=$1`, run.ID); err != nil {
		return err
	}
	if err = tx.Commit(ctx); err != nil {
		return err
	}
	logPath := filepath.Join(".local", "sync-runs", run.ID+".log")
	if run.LogPath != nil && *run.LogPath != "" {
		logPath = *run.LogPath
	}
	runner.launch(run.ID, logPath, args, request)
	return nil
}

// Revoke stale ownership in its own transaction. Publishing a run status can
// take locks that the sync-run control guard forbids in a later write.
func (runner *CommandSyncRunner) expireSoccerwayLease(ctx context.Context, kind SyncType) error {
	_, err := runner.pool.Exec(ctx, `
		UPDATE football.product_sync_runs AS r
		SET worker_id=CASE WHEN waiting.can_requeue THEN NULL ELSE r.worker_id END,
		    heartbeat_at=CASE WHEN waiting.can_requeue THEN NULL ELSE r.heartbeat_at END,
		    status=CASE WHEN waiting.can_requeue THEN 'QUEUED' ELSE 'FAILED' END,
		    finished_at=CASE WHEN waiting.can_requeue THEN NULL ELSE clock_timestamp() END,
		    error_message=CASE WHEN waiting.can_requeue THEN NULL ELSE 'worker lease expired; safe to retry' END
		FROM (
		    SELECT run_id, status='QUEUED' AND parameters->>'soccerway_manual'='true' AS can_requeue
		    FROM football.product_sync_runs
		    WHERE sync_type=$1 AND status IN ('QUEUED','RUNNING')
		      AND run_id IN (SELECT run_id FROM football.product_sync_run_lane_claims
		                     WHERE lane=ANY(football.sync_run_lanes($1,'{}')))
		      AND coalesce(heartbeat_at,requested_at)<clock_timestamp()-$2 * interval '1 second'
		) waiting
		WHERE r.run_id=waiting.run_id AND r.status IN ('QUEUED','RUNNING')
		  AND coalesce(r.heartbeat_at,r.requested_at)<clock_timestamp()-$2 * interval '1 second'`,
		kind, int64(syncRunLease/time.Second))
	return err
}

func allowSoccerwaySchedule(ctx context.Context, tx pgx.Tx, kind SyncType) error {
	if kind == SyncSoccerwayBackfill {
		return errSoccerwayBackfillManualOnly
	}
	if err := lockSoccerwayDispatch(ctx, tx, kind); err != nil {
		return err
	}
	var busy bool
	err := tx.QueryRow(ctx, `SELECT EXISTS (
		SELECT 1 FROM football.product_sync_runs WHERE sync_type=$1 AND `+manualSoccerwayWaiting+`
	) OR ($1='SOCCERWAY_FIXTURES' AND `+fullSyncReading("soccerway")+`)`, kind).Scan(&busy)
	if err != nil {
		return err
	}
	if busy {
		return errSyncAlreadyRunning
	}
	return soccerwayCoolingDown(ctx, tx, kind)
}

// Only a provider-wide HTTP 403/429 stop imposes a backfill cooldown; normal
// pacing from prior runs never delays manually authorized backfills.
const soccerwayBackfillRetryAt = `
	SELECT finished_at + ($1 * interval '1 second') AS retry_at
	FROM football.product_sync_runs
	WHERE sync_type='SOCCERWAY_BACKFILL' AND started_at IS NOT NULL AND finished_at IS NOT NULL
	  AND summary->>'ended' IN ('SOCCERWAY_HTTP_403','SOCCERWAY_HTTP_429')
	ORDER BY finished_at DESC LIMIT 1`

const soccerwayProviderRetryAt = `
    SELECT max(deferred_until) FROM football.provider_request_budgets
    WHERE provider_code='soccerway'`

func soccerwayCoolingDown(ctx context.Context, tx pgx.Tx, kind SyncType) error {
	var cooling bool
	err := tx.QueryRow(ctx, `SELECT coalesce(GREATEST((`+soccerwayProviderRetryAt+`),
        CASE WHEN $2='SOCCERWAY_BACKFILL' THEN (`+soccerwayBackfillRetryAt+`) END
    ) > clock_timestamp(),false)`, int64(soccerwayBackfillCooldown/time.Second), kind).Scan(&cooling)
	if err == nil && cooling {
		return errSyncAlreadyRunning
	}
	return err
}

// soccerwayDispatchWaits keeps a queued request waiting through a provider
// deferral or HTTP 403/429 cooldown and while Soccerway may not fetch.
func soccerwayDispatchWaits(ctx context.Context, tx pgx.Tx, kind SyncType) error {
	if err := soccerwayCoolingDown(ctx, tx, kind); err != nil {
		return err
	}
	return requireProviderFetch(ctx, tx, "soccerway")
}

func annotateSyncRuns(runs []SyncRun, eligibility *syncEligibility, now time.Time) {
	for index := range runs {
		annotateSyncRun(&runs[index], eligibility, now)
	}
}

func annotateSyncRun(run *SyncRun, eligibility *syncEligibility, now time.Time) {
	queueEnd := now
	if run.StartedAt != nil {
		queueEnd = *run.StartedAt
	} else if run.FinishedAt != nil {
		queueEnd = *run.FinishedAt
	}
	if queueSec := roundDurationSeconds(queueEnd.Sub(run.RequestedAt)); queueSec >= 0 {
		run.QueueDurationSeconds = &queueSec
	}
	if run.StartedAt != nil {
		execEnd := now
		if run.FinishedAt != nil {
			execEnd = *run.FinishedAt
		}
		if execSec := roundDurationSeconds(execEnd.Sub(*run.StartedAt)); execSec >= 0 {
			run.ExecutionDurationSeconds = &execSec
		}
	}
	run.RecoveryState = syncRunRecoveryState(*run)
	if run.Status == string(SyncRunQueued) && isSoccerwaySync(run.Type) {
		annotateQueuedSoccerwayRun(run, eligibility)
	}
}

func roundDurationSeconds(d time.Duration) float64 {
	if d < 0 {
		return 0
	}
	return math.Round(d.Seconds()*10) / 10
}

func syncRunRecoveryState(run SyncRun) string {
	if resumed, _ := run.Parameters["resumed_after_shutdown"].(bool); resumed {
		return "AUTO_RESUMED"
	}
	if stringParameter(run.Parameters, "retry_of_run_id") != "" {
		return "MANUAL_RETRY"
	}
	return ""
}

func annotateQueuedSoccerwayRun(run *SyncRun, eligibility *syncEligibility) {
	if eligibility == nil {
		run.BlockingReason = "Waiting for next worker dispatch cycle."
		return
	}
	operation, ok := eligibility.Operations[run.Type]
	if !ok {
		run.BlockingReason = "Waiting for next worker dispatch cycle."
		return
	}
	for _, claim := range operation.Conflicts {
		if claim.RunID != run.ID {
			run.BlockingRunID = &claim.RunID
			run.BlockingReason = fmt.Sprintf("Waiting for %s (%s, %s) to release lane %s.",
				claim.Type, shortRunID(claim.RunID), claim.Status, claim.Lane)
			return
		}
	}
	if operation.Reason != "" {
		run.BlockingReason = operation.Reason
		return
	}
	if run.QueuePosition != nil && *run.QueuePosition > 1 {
		run.BlockingReason = fmt.Sprintf("Queued behind %d earlier manual request(s) on this lane.", *run.QueuePosition-1)
		return
	}
	run.BlockingReason = "Lane is clear; starting worker dispatch."
}

func shortRunID(runID string) string {
	if len(runID) > 8 {
		return runID[:8]
	}
	return runID
}
