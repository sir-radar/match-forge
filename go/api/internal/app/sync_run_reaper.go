package app

import (
	"context"
	"time"
)

// syncRunReapInterval is how often the API looks for sync runs whose worker
// died. Half the lease keeps an orphan's lane claim at most 1.5 leases old.
const syncRunReapInterval = syncRunLease / 2

// syncRunReapBatch bounds one sweep; the next tick takes any remainder.
const syncRunReapBatch = 100

// expireStaleSyncRun fails one run whose heartbeat is older than the lease.
// The status change goes through the z_drive_sync_run_work trigger, which
// settles the shared work item, and through product_sync_runs_claim_lanes,
// which releases the run's lane claims. The staleness test is repeated here
// so a run that heartbeats between the sweep's read and this write survives.
const expireStaleSyncRun = `UPDATE football.product_sync_runs
	SET worker_id = CASE WHEN status = 'QUEUED' AND parameters->>'soccerway_manual' = 'true' THEN NULL ELSE worker_id END,
	    heartbeat_at = CASE WHEN status = 'QUEUED' AND parameters->>'soccerway_manual' = 'true' THEN NULL ELSE heartbeat_at END,
	    status = CASE WHEN status = 'QUEUED' AND parameters->>'soccerway_manual' = 'true' THEN 'QUEUED' ELSE 'FAILED' END,
	    finished_at = CASE WHEN status = 'QUEUED' AND parameters->>'soccerway_manual' = 'true' THEN NULL ELSE clock_timestamp() END,
	    error_message = CASE WHEN status = 'QUEUED' AND parameters->>'soccerway_manual' = 'true' THEN NULL ELSE 'worker lease expired; safe to retry' END
	WHERE run_id = $1 AND status IN ('QUEUED', 'RUNNING')
	  AND NOT (` + manualSoccerwayWaiting + `)
	  AND COALESCE(heartbeat_at, requested_at) <
	      clock_timestamp() - $2 * interval '1 second'`

type staleSyncRunReaper interface {
	ReapStaleSyncRuns(context.Context) (int, error)
}

// ReapStaleSyncRuns fails every QUEUED or RUNNING run whose worker stopped
// heartbeating, whatever lane it holds. A manual Soccerway run waiting for its
// lane has no worker yet and is not an orphan: dispatchSoccerwayManual starts it
// when the lane frees, and expireSoccerwayLease requeues it (#910). Enqueue reaps only the lanes a new
// request needs, so without this sweep an orphan keeps its lane until another
// run asks for it. It is idempotent: a reaped run is no longer active, and a
// run with a live heartbeat is never selected.
func (runner *CommandSyncRunner) ReapStaleSyncRuns(ctx context.Context) (int, error) {
	leaseSeconds := int64(syncRunLease / time.Second)
	candidates, err := runner.staleSyncRunCandidates(ctx, leaseSeconds)
	if err != nil {
		return 0, err
	}
	reaped := 0
	var firstErr error
	// One statement per run: a run whose work item cannot be settled must not
	// keep the other orphans holding their lanes.
	for _, id := range candidates {
		result, execErr := runner.pool.Exec(ctx, expireStaleSyncRun, id, leaseSeconds)
		if execErr != nil {
			if ctx.Err() != nil {
				return reaped, ctx.Err()
			}
			runner.logger.Warn("reap stale sync run", "run_id", id, "error", execErr)
			if firstErr == nil {
				firstErr = execErr
			}
			continue
		}
		if result.RowsAffected() == 1 {
			reaped++
			runner.logger.Warn("reaped sync run whose worker lease expired", "run_id", id)
		}
	}
	if reaped > 0 {
		runner.wakeSoccerwayDispatch()
	}
	return reaped, firstErr
}

func (runner *CommandSyncRunner) staleSyncRunCandidates(ctx context.Context, leaseSeconds int64) ([]string, error) {
	rows, err := runner.pool.Query(ctx, `SELECT run_id::text FROM football.product_sync_runs
		WHERE status IN ('QUEUED', 'RUNNING') AND NOT (`+manualSoccerwayWaiting+`)
		  AND COALESCE(heartbeat_at, requested_at) < clock_timestamp() - $1 * interval '1 second'
		ORDER BY requested_at, run_id LIMIT $2`, leaseSeconds, syncRunReapBatch)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var candidates []string
	for rows.Next() {
		var id string
		if err = rows.Scan(&id); err != nil {
			return nil, err
		}
		candidates = append(candidates, id)
	}
	return candidates, rows.Err()
}

// runSyncRunReaper sweeps at startup and then on a ticker. A runner without
// durable sync runs has nothing to reap.
func (application *App) runSyncRunReaper(ctx context.Context) {
	reaper, ok := application.syncRunner.(staleSyncRunReaper)
	if !ok {
		return
	}
	ticker := time.NewTicker(syncRunReapInterval)
	defer ticker.Stop()
	for {
		if _, err := reaper.ReapStaleSyncRuns(ctx); err != nil && ctx.Err() == nil {
			application.logger.Warn("stale sync run sweep incomplete", "error", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}
