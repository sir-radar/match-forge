package app

import (
	"context"
	"errors"
	"path/filepath"
	"time"

	"github.com/jackc/pgx/v5"
)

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

const manualSoccerwayWaiting = `status='QUEUED' AND worker_id IS NULL AND parameters->>'soccerway_manual'='true'`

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
	return runner.Get(ctx, id)
}

func (runner *CommandSyncRunner) dispatchSoccerwayManual(ctx context.Context, kind SyncType) error {
	if err := requireSoccerwayQueueSchema(ctx, runner.pool); err != nil {
		return err
	}
	if err := runner.expireSoccerwayLease(ctx, kind); err != nil {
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
	if err := lockSoccerwayDispatch(ctx, tx, kind); err != nil {
		return err
	}
	var manualPriority bool
	err := tx.QueryRow(ctx, `SELECT EXISTS (
		SELECT 1 FROM football.product_sync_runs WHERE sync_type=$1 AND `+manualSoccerwayWaiting+`
	) AND ($1<>'SOCCERWAY_BACKFILL' OR NOT coalesce((
		SELECT parameters->>'soccerway_manual'='true'
		FROM football.product_sync_runs WHERE sync_type=$1 AND started_at IS NOT NULL
		ORDER BY started_at DESC LIMIT 1
	),false))`, kind).Scan(&manualPriority)
	if err != nil {
		return err
	}
	if manualPriority {
		return errSyncAlreadyRunning
	}
	return soccerwayCoolingDown(ctx, tx, kind)
}

// Carry the last checkpoint's spacing across process boundaries and leave the
// normal automatic scheduling interval after a provider-wide throttling stop.
const soccerwayBackfillRetryAt = `
	SELECT finished_at + CASE
	    WHEN summary->>'ended' IN ('SOCCERWAY_HTTP_403','SOCCERWAY_HTTP_429') THEN $1 * interval '1 second'
	    ELSE coalesce((summary->'pacing'->>'spacing_seconds')::double precision,0) * interval '1 second'
	END AS retry_at
	FROM football.product_sync_runs
	WHERE sync_type='SOCCERWAY_BACKFILL' AND started_at IS NOT NULL AND finished_at IS NOT NULL
	ORDER BY finished_at DESC LIMIT 1`

const soccerwayProviderRetryAt = `
    SELECT max(deferred_until) FROM football.provider_request_budgets
    WHERE provider_code='soccerway'`

func soccerwayCoolingDown(ctx context.Context, tx pgx.Tx, kind SyncType) error {
	var cooling bool
	err := tx.QueryRow(ctx, `SELECT coalesce(GREATEST((`+soccerwayProviderRetryAt+`),
        CASE WHEN $2='SOCCERWAY_BACKFILL' THEN (`+soccerwayBackfillRetryAt+`) END
    ) > clock_timestamp(),false)`, int64(soccerwayBackfillInterval/time.Second), kind).Scan(&cooling)
	if err == nil && cooling {
		return errSyncAlreadyRunning
	}
	return err
}

func (runner *CommandSyncRunner) soccerwayBackfillResumeDue(ctx context.Context) (bool, error) {
	var due bool
	err := runner.pool.QueryRow(ctx, `SELECT coalesce((
		SELECT finished_at IS NOT NULL AND parameters->>'soccerway_manual'='true'
		       AND EXISTS (
		            SELECT 1 FROM (
		                SELECT summary FROM football.product_sync_runs
		                WHERE sync_type='SOCCERWAY_BACKFILL' AND started_at IS NOT NULL
		                  AND parameters->>'soccerway_manual' IS DISTINCT FROM 'true'
		                ORDER BY started_at DESC LIMIT 1
		            ) last_background WHERE summary->>'ended'='MANUAL_QUEUED'
		       )
		FROM football.product_sync_runs WHERE sync_type='SOCCERWAY_BACKFILL' AND started_at IS NOT NULL
		ORDER BY started_at DESC LIMIT 1
	),false)`).Scan(&due)
	return due, err
}

// soccerwayDispatchWaits keeps a queued request waiting through a cooldown and
// while Soccerway may not fetch; it is dispatched once fetching is permitted again.
func soccerwayDispatchWaits(ctx context.Context, tx pgx.Tx, kind SyncType) error {
	if err := soccerwayCoolingDown(ctx, tx, kind); err != nil {
		return err
	}
	return requireProviderFetch(ctx, tx, "soccerway")
}
