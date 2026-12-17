package app

import (
	"context"
	"errors"
	"time"
)

const soccerwayStandingsScheduleInitiator = "scheduled-soccerway-standings"

func (application *App) runSoccerwayStandingsSchedule(ctx context.Context) {
	if _, durable := application.syncRunner.(*CommandSyncRunner); !durable {
		return
	}
	ticker := time.NewTicker(application.config.SoccerwayStandingsInterval)
	defer ticker.Stop()
	for {
		application.startSoccerwayStandings(ctx, soccerwayStandingsScheduleInitiator)
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (application *App) startSoccerwayStandings(ctx context.Context, initiator string) {
	_, err := application.syncRunner.Start(ctx, SyncRequest{
		Type:      SyncSoccerwayStandings,
		Initiator: initiator,
	})
	var conflict syncConflictError
	if err != nil && !errors.Is(err, errSyncAlreadyRunning) && !errors.As(err, &conflict) &&
		!routineStartRefusal(err) && ctx.Err() == nil {
		application.logger.Warn("Soccerway standings sync failed to start", "initiator", initiator, "error", err)
	}
}
