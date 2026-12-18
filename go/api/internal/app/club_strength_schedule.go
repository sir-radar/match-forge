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

	optaPowerRankingsScheduleInitiator = "OPTA_POWER_RANKINGS_SCHEDULE"
	optaPowerRankingsDefaultHour       = 7
	optaPowerRankingsDefaultMinute     = 30
	optaPowerRankingsCatchUp           = 6 * time.Hour
)

type dailyStrengthScheduleSpec struct {
	syncType      SyncType
	initiator     string
	logLabel      string
	hour          int
	minute        int
	timezone      string
	catchUpWindow time.Duration
}

func (s dailyStrengthScheduleSpec) location() *time.Location {
	if s.timezone != "" {
		if loc, err := time.LoadLocation(s.timezone); err == nil {
			return loc
		}
	}
	return fullSyncScheduleLocation
}

func (s dailyStrengthScheduleSpec) slot(now time.Time) time.Time {
	loc := s.location()
	local := now.In(loc)
	return time.Date(
		local.Year(), local.Month(), local.Day(),
		s.hour, s.minute, 0, 0,
		loc,
	)
}

func (s dailyStrengthScheduleSpec) nextSync(now time.Time) time.Time {
	slot := s.slot(now)
	if now.Before(slot) {
		return slot
	}
	return slot.AddDate(0, 0, 1)
}

func (s dailyStrengthScheduleSpec) runID(day string) string {
	return storageScheduleID(s.syncType, day)
}

func statsUltraScheduleSpec() dailyStrengthScheduleSpec {
	return dailyStrengthScheduleSpec{
		syncType:      SyncClubStrength,
		initiator:     clubStrengthScheduleInitiator,
		logLabel:      "daily club-strength sync",
		hour:          clubStrengthScheduleHour,
		minute:        clubStrengthScheduleMinute,
		timezone:      fullSyncScheduleTimezone,
		catchUpWindow: clubStrengthCatchUp,
	}
}

func (application *App) optaPowerRankingsScheduleSpec() dailyStrengthScheduleSpec {
	hour := application.config.OptaPowerRankingsScheduleHour
	minute := application.config.OptaPowerRankingsScheduleMinute
	tz := application.config.OptaPowerRankingsScheduleTimezone
	if tz == "" {
		tz = fullSyncScheduleTimezone
	}
	return dailyStrengthScheduleSpec{
		syncType:      SyncOptaPowerRankings,
		initiator:     optaPowerRankingsScheduleInitiator,
		logLabel:      "daily opta power rankings sync",
		hour:          hour,
		minute:        minute,
		timezone:      tz,
		catchUpWindow: optaPowerRankingsCatchUp,
	}
}

// clubStrengthSlot is the moment the daily StatsUltra club-strength sync of now's Lagos day is due.
func clubStrengthSlot(now time.Time) time.Time {
	return statsUltraScheduleSpec().slot(now)
}

func nextClubStrengthSync(now time.Time) time.Time {
	return statsUltraScheduleSpec().nextSync(now)
}

func clubStrengthRunID(day string) string {
	return statsUltraScheduleSpec().runID(day)
}

func optaPowerRankingsSlot(now time.Time) time.Time {
	return dailyStrengthScheduleSpec{
		hour:     optaPowerRankingsDefaultHour,
		minute:   optaPowerRankingsDefaultMinute,
		timezone: fullSyncScheduleTimezone,
	}.slot(now)
}

func nextOptaPowerRankingsSync(now time.Time) time.Time {
	return dailyStrengthScheduleSpec{
		hour:     optaPowerRankingsDefaultHour,
		minute:   optaPowerRankingsDefaultMinute,
		timezone: fullSyncScheduleTimezone,
	}.nextSync(now)
}

func optaPowerRankingsRunID(day string) string {
	return storageScheduleID(SyncOptaPowerRankings, day)
}

func (application *App) runClubStrengthSchedule(ctx context.Context) {
	application.runDailyStrengthSchedule(ctx, statsUltraScheduleSpec())
}

func (application *App) runOptaPowerRankingsSchedule(ctx context.Context) {
	application.runDailyStrengthSchedule(ctx, application.optaPowerRankingsScheduleSpec())
}

func (application *App) runDailyStrengthSchedule(ctx context.Context, spec dailyStrengthScheduleSpec) {
	for ctx.Err() == nil {
		now := time.Now()
		application.startDailyStrengthSync(ctx, spec, now)
		select {
		case <-ctx.Done():
		case <-time.After(min(time.Until(spec.nextSync(now)), clubStrengthScheduleCheck)):
		}
	}
}

// startDailyClubStrengthSync starts today's StatsUltra sync once 02:30 Africa/Lagos is reached,
// catching up missed starts within clubStrengthCatchUp and avoiding duplicate runs per day.
func (application *App) startDailyClubStrengthSync(ctx context.Context, now time.Time) {
	application.startDailyStrengthSync(ctx, statsUltraScheduleSpec(), now)
}

func (application *App) startDailyOptaPowerRankingsSync(ctx context.Context, now time.Time) {
	application.startDailyStrengthSync(ctx, application.optaPowerRankingsScheduleSpec(), now)
}

func (application *App) startDailyStrengthSync(
	ctx context.Context,
	spec dailyStrengthScheduleSpec,
	now time.Time,
) {
	slot := spec.slot(now)
	if now.Before(slot) || now.Sub(slot) > spec.catchUpWindow {
		return
	}
	day := slot.Format(time.DateOnly)
	_, err := application.syncRunner.Get(ctx, spec.runID(day))
	if errors.Is(err, errSyncRunNotFound) {
		_, err = application.syncRunner.Start(ctx, SyncRequest{
			Type:      spec.syncType,
			Date:      day,
			Initiator: spec.initiator,
		})
		if err == nil {
			application.logger.Info(
				spec.logLabel+" started",
				"day", day, "due", slot, "late", now.Sub(slot).Round(time.Second),
			)
		}
	}
	if err != nil && !routineStartRefusal(err) && ctx.Err() == nil {
		application.logger.Warn(spec.logLabel+" failed to start", "day", day, "error", err)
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

func (application *App) optaPowerRankingsScheduleView(now time.Time) map[string]interface{} {
	spec := application.optaPowerRankingsScheduleSpec()
	view := map[string]interface{}{
		"enabled":     application.config.OptaPowerRankingsScheduleEnabled,
		"timezone":    spec.timezone,
		"hour":        spec.hour,
		"minute":      spec.minute,
		"next_run_at": nil,
	}
	if application.config.OptaPowerRankingsScheduleEnabled {
		view["next_run_at"] = spec.nextSync(now)
	}
	return view
}
