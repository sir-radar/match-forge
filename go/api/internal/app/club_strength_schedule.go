package app

import (
	"context"
	"errors"
	"time"
)

const (
	clubStrengthScheduleInitiator = "CLUB_STRENGTH_SCHEDULE"
	clubStrengthScheduleHour      = 2
	clubStrengthScheduleMinute    = 30
	clubStrengthScheduleCheck     = time.Minute
	clubStrengthCatchUp           = 5 * time.Hour
)

// clubStrengthSlot is the moment the daily StatsUltra club-strength sync of now's Lagos day is due.
func clubStrengthSlot(now time.Time) time.Time {
	local := now.In(fullSyncScheduleLocation)
	return time.Date(
		local.Year(), local.Month(), local.Day(),
		clubStrengthScheduleHour, clubStrengthScheduleMinute, 0, 0,
		fullSyncScheduleLocation,
	)
}

func nextClubStrengthSync(now time.Time) time.Time {
	slot := clubStrengthSlot(now)
	if now.Before(slot) {
		return slot
	}
	return slot.AddDate(0, 0, 1)
}

func clubStrengthRunID(day string) string {
	return storageScheduleID(SyncClubStrength, day)
}

func (application *App) runClubStrengthSchedule(ctx context.Context) {
	for ctx.Err() == nil {
		now := time.Now()
		application.startDailyClubStrengthSync(ctx, now)
		select {
		case <-ctx.Done():
		case <-time.After(min(time.Until(nextClubStrengthSync(now)), clubStrengthScheduleCheck)):
		}
	}
}

// startDailyClubStrengthSync starts today's StatsUltra sync once 02:30 Africa/Lagos is reached,
// catching up missed starts within clubStrengthCatchUp and avoiding duplicate runs per day.
func (application *App) startDailyClubStrengthSync(ctx context.Context, now time.Time) {
	slot := clubStrengthSlot(now)
	if now.Before(slot) || now.Sub(slot) > clubStrengthCatchUp {
		return
	}
	day := slot.Format(time.DateOnly)
	_, err := application.syncRunner.Get(ctx, clubStrengthRunID(day))
	if errors.Is(err, errSyncRunNotFound) {
		_, err = application.syncRunner.Start(ctx, SyncRequest{
			Type:      SyncClubStrength,
			Date:      day,
			Initiator: clubStrengthScheduleInitiator,
		})
		if err == nil {
			application.logger.Info(
				"daily club-strength sync started",
				"day", day, "due", slot, "late", now.Sub(slot).Round(time.Second),
			)
		}
	}
	if err != nil && !routineStartRefusal(err) && ctx.Err() == nil {
		application.logger.Warn("daily club-strength sync failed to start", "day", day, "error", err)
	}
}

func (application *App) clubStrengthScheduleView(now time.Time) map[string]interface{} {
	view := map[string]interface{}{
		"enabled":     application.config.ClubStrengthScheduleEnabled,
		"timezone":    fullSyncScheduleTimezone,
		"hour":        clubStrengthScheduleHour,
		"minute":      clubStrengthScheduleMinute,
		"next_run_at": nil,
	}
	if application.config.ClubStrengthScheduleEnabled {
		view["next_run_at"] = nextClubStrengthSync(now)
	}
	return view
}
