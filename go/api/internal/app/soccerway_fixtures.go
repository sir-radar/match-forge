package app

import (
	"context"
	"errors"
	"time"
)

// Soccerway Fixture Sync (#910): current, upcoming and selected-date fixtures on
// their own SOCCERWAY_FIXTURES lane. Historical backfill and identity reconciliation
// never run on it, so they cannot delay the fixture pages. Full Sync reads Soccerway
// after API-Football: it waits for a run already on this lane, or acquires inline
// while the schedule holds off. A start while a run holds the lane joins it.

const soccerwayFixturesScheduleInitiator = "scheduled-soccerway-fixtures"

// fullSyncReadingSoccerway matches a Full Sync whose Soccerway step is running.
const fullSyncReadingSoccerway = `EXISTS (
	SELECT 1 FROM football.product_sync_runs
	WHERE sync_type='ALL_DATA' AND status='RUNNING'
	  AND summary @> '{"pipeline":{"stages":[{"steps":[{"name":"soccerway","status":"RUNNING"}]}]}}')`

func (application *App) runSoccerwayFixtureSchedule(ctx context.Context) {
	if _, durable := application.syncRunner.(*CommandSyncRunner); !durable {
		return
	}
	ticker := time.NewTicker(application.config.SoccerwayFixturesInterval)
	defer ticker.Stop()
	tick := 0
	for {
		// Run 3 of 4 routine ticks incrementally (yesterday/today/tomorrow) and
		// every 4th tick over the full lookahead window for comprehensive discovery.
		application.startSoccerwayFixtures(ctx, soccerwayFixturesScheduleInitiator, tick%4 != 0)
		tick++
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// startSoccerwayFixtures starts one acquisition run; a busy lane, a pending
// migration or a provider that may not fetch now leaves it to the next tick.
func (application *App) startSoccerwayFixtures(ctx context.Context, initiator string, incremental bool) {
	_, err := application.syncRunner.Start(ctx, SyncRequest{Type: SyncSoccerwayFixtures, Initiator: initiator, Incremental: incremental})
	var conflict syncConflictError
	if err != nil && !errors.Is(err, errSyncAlreadyRunning) && !errors.As(err, &conflict) &&
		!routineStartRefusal(err) && ctx.Err() == nil {
		application.logger.Warn("Soccerway fixture sync failed to start", "initiator", initiator, "error", err)
	}
}
