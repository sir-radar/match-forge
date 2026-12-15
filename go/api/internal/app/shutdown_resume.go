package app

import (
	"context"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"
)

// Every deploy restarts the API, and Shutdown cancels its active runs as
// "interrupted by API shutdown; safe to retry". Scheduled work comes back on its
// next tick, but an operator-started run (Full data sync, an API-Football range,
// a provider history import, a manual Soccerway request) has no schedule and
// was lost until someone pressed Retry. At startup the API queues each such run
// again (refused while its lane is busy, then retried each minute), unless a newer run of the same type was requested since. The
// commands resume from their own checkpoints, so a resume repeats no finished
// work. A Full Sync whose worker died without a shutdown (a crash, or a lost lease)
// is resumed the same way. A bounded number of resumes per type and day stops a crash loop from
// restarting the same work forever.
const (
	shutdownResumeWindow   = "24 hours"
	shutdownResumesPerType = 5
	shutdownResumeInterval = time.Minute
)

// shutdownResumeTypes have no schedule that re-enqueues them. The daily Full Sync is
// one of them: its schedule starts a day's run once, and this resumes it.
var shutdownResumeTypes = []string{
	string(SyncAllData), string(SyncMVP), string(SyncOpenFootball), string(SyncFootballDataUK),
	string(SyncHistoryBackfill),
}

const interruptedOperatorRuns = `
SELECT r.run_id::text
FROM football.product_sync_runs r
WHERE r.finished_at > now() - $2::interval
  AND (
      (r.status = 'CANCELLED' AND r.error_message = $1
       AND ((r.sync_type = ANY($3) AND NOT r.parameters ? 'scheduled_history'
             AND (coalesce(r.parameters->>'initiator', '') NOT LIKE '%SCHEDULE%'
                  OR r.parameters->>'initiator' = 'FULL_SYNC_SCHEDULE'))
            OR r.parameters->>'soccerway_manual' = 'true'))
      OR (r.status = 'FAILED'
          AND (r.parameters->>'soccerway_manual' = 'true' OR r.sync_type = 'ALL_DATA')
          AND r.error_message IN ('worker lease expired; safe to retry', 'worker lease lost; safe to retry'))
  )
  AND NOT EXISTS (
      SELECT 1 FROM football.product_sync_runs n
      WHERE n.sync_type = r.sync_type AND n.requested_at > r.requested_at
        AND (n.parameters->>'retry_of_run_id' = r.run_id::text
             OR n.requested_date IS NOT DISTINCT FROM r.requested_date AND n.parameters - 'retry_of_run_id' - 'resumed_after_shutdown' - 'initiator'
                = r.parameters - 'retry_of_run_id' - 'resumed_after_shutdown' - 'initiator'))
  AND (SELECT count(*) FROM football.product_sync_runs p
       WHERE p.sync_type = r.sync_type AND p.parameters ? 'resumed_after_shutdown'
         AND p.requested_at > now() - $2::interval) < $4
ORDER BY r.requested_at`

// resumeInterruptedRuns checks at startup and then every minute: a resume the
// lane refuses (another run of the type is active) is retried once it is free.
func (application *App) resumeInterruptedRuns(ctx context.Context) {
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok {
		return
	}
	ticker := time.NewTicker(shutdownResumeInterval)
	defer ticker.Stop()
	for {
		resumed, err := runner.resumeInterruptedOperatorRuns(ctx)
		if err != nil && ctx.Err() == nil && !errors.Is(err, errSyncSchemaPending) {
			application.logger.Warn("resume interrupted operator runs", "error", err, "resumed", resumed)
		} else if resumed > 0 {
			application.logger.Info("resumed operator runs interrupted by an API shutdown", "resumed", resumed)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// resumeInterruptedOperatorRuns queues the operator runs the previous API
// process interrupted. It returns how many it queued.
func (runner *CommandSyncRunner) resumeInterruptedOperatorRuns(ctx context.Context) (int, error) {
	rows, err := runner.pool.Query(ctx, interruptedOperatorRuns,
		errRunInterruptedBySystem.Error(), shutdownResumeWindow, shutdownResumeTypes, shutdownResumesPerType)
	if err != nil {
		return 0, err
	}
	ids, err := pgx.CollectRows(rows, pgx.RowTo[string])
	if err != nil {
		return 0, err
	}
	resumed := 0
	for _, id := range ids {
		run, err := runner.Get(ctx, id)
		if err != nil {
			return resumed, err
		}
		request := retryRequest(run)
		request.Initiator = stringParameter(run.Parameters, "initiator")
		request.ResumedAfterShutdown = true
		if _, err := runner.Start(ctx, request); err != nil {
			if routineStartRefusal(err) || errors.Is(err, errSyncAlreadyRunning) {
				continue // the same work is already queued or running
			}
			return resumed, err
		}
		resumed++
	}
	return resumed, nil
}
