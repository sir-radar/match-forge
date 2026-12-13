package app

import (
	"context"
	"errors"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// Daily cycles open once per Africa/Lagos day. Lagos is UTC+1 all year, so each
// slot is a fixed UTC hour.
const (
	soccerVitalPostMatchMode = "post_match"
	// soccerVitalPostMatchSlot opens the retrieval of finished matches at 03:30
	// Lagos. The site's day is UTC, so a match that kicked off at 23:30 UTC has
	// ended by then; anything later stays in the queue for the next cycle.
	soccerVitalPostMatchSlot = "2 hours 30 minutes"
	// soccerVitalPostMatchAttempts bounds the failed runs tried in one cycle.
	soccerVitalPostMatchAttempts = 4
	soccerVitalPostMatchCheck    = 5 * time.Minute
	soccerVitalPostMatchStarter  = "scheduled-soccervital-post-match"
)

// soccerVitalPostMatchDue reports whether today's cycle still has to run: no run
// succeeded since the slot ($1) opened, none is queued or running, the last failure
// is 30 minutes old and fewer than $2 runs failed. The stored matches are the queue,
// so a retry continues where the failed run stopped.
const soccerVitalPostMatchDue = `WITH slot AS (
	SELECT (date_trunc('day', (statement_timestamp() AT TIME ZONE 'UTC') - $1::interval) + $1::interval)
		AT TIME ZONE 'UTC' AS opened_at)
	SELECT count(*) FILTER (WHERE r.status NOT IN ('FAILED','CANCELLED')) = 0
	   AND count(*) FILTER (WHERE r.status IN ('FAILED','CANCELLED')) < $2
	   AND coalesce(max(coalesce(r.finished_at, r.requested_at)), '-infinity')
		< statement_timestamp() - interval '30 minutes'
	FROM slot LEFT JOIN football.product_sync_runs r
	  ON r.sync_type='SOCCERVITAL_SYNC' AND r.parameters->>'mode'='post_match'
	 AND r.requested_at >= slot.opened_at`

func soccerVitalPostMatchIsDue(ctx context.Context, pool *pgxpool.Pool) (bool, error) {
	var due bool
	err := pool.QueryRow(ctx, soccerVitalPostMatchDue,
		soccerVitalPostMatchSlot, soccerVitalPostMatchAttempts).Scan(&due)
	return due, err
}

// runSoccerVitalPostMatchSchedule starts the daily retrieval of finished matches.
// A restart or a missed slot only delays the cycle: the ledger decides when it is due.
func (application *App) runSoccerVitalPostMatchSchedule(ctx context.Context) {
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok {
		return
	}
	ticker := time.NewTicker(soccerVitalPostMatchCheck)
	defer ticker.Stop()
	for ctx.Err() == nil {
		application.enqueueSoccerVitalPostMatch(ctx, runner)
		select {
		case <-ctx.Done():
		case <-ticker.C:
		}
	}
}

func (application *App) enqueueSoccerVitalPostMatch(ctx context.Context, runner *CommandSyncRunner) {
	cooling, err := providerAccessCoolingUntil(ctx, runner.pool, SyncSoccerVital, time.Now())
	if err == nil && !cooling.IsZero() {
		return // the site refused access; Data Sync shows the failed runs
	}
	due, err := soccerVitalPostMatchIsDue(ctx, runner.pool)
	if err == nil && due {
		_, err = runner.Start(ctx, SyncRequest{
			Type: SyncSoccerVital, Initiator: soccerVitalPostMatchStarter, SoccerVitalMode: soccerVitalPostMatchMode,
		})
	}
	var conflict syncConflictError
	if err != nil && !errors.As(err, &conflict) && !routineStartRefusal(err) && ctx.Err() == nil {
		application.logger.Warn("SoccerVital post-match retrieval failed to start", "error", err)
	}
}
