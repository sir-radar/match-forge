package app

import (
	"errors"
	"slices"
	"time"
)

// BackupSchedule says when a backup starts by itself, in the administrator's time zone.
type BackupSchedule struct {
	Enabled   bool   `json:"enabled"`
	Frequency string `json:"frequency"`
	// Time is a 24-hour clock time, such as 02:30.
	Time string `json:"time"`
	// Weekdays applies to WEEKLY. Monday is 1 and Sunday is 7.
	Weekdays []int `json:"weekdays,omitempty"`
	// IntervalDays applies to CUSTOM, counted from Anchor.
	IntervalDays int    `json:"interval_days,omitempty"`
	Anchor       string `json:"anchor,omitempty"`
	Timezone     string `json:"timezone"`
}

const (
	backupDaily  = "DAILY"
	backupWeekly = "WEEKLY"
	backupCustom = "CUSTOM"
	// A CUSTOM interval is at most this long, so the search below always ends.
	backupMaxIntervalDays = 90
)

var errBackupSchedule = errors.New("choose a frequency, a time and a valid time zone")

func (schedule BackupSchedule) validate() error {
	_, clockErr := time.Parse("15:04", schedule.Time)
	_, zoneErr := time.LoadLocation(schedule.Timezone)
	// "" and "Local" would load the server's own zone.
	named := schedule.Timezone != "" && schedule.Timezone != "Local"
	if clockErr != nil || zoneErr != nil || !named || !schedule.validDays() {
		return errBackupSchedule
	}
	return nil
}

func (schedule BackupSchedule) validDays() bool {
	switch schedule.Frequency {
	case backupDaily:
		return true
	case backupWeekly:
		return len(schedule.Weekdays) > 0 && len(schedule.Weekdays) <= 7 &&
			!slices.ContainsFunc(schedule.Weekdays, func(day int) bool { return day < 1 || day > 7 })
	case backupCustom:
		_, err := time.Parse(time.DateOnly, schedule.Anchor)
		return err == nil && schedule.IntervalDays >= 1 && schedule.IntervalDays <= backupMaxIntervalDays
	}
	return false
}

// next returns the first start after a moment. A clock time that a daylight-saving
// change skips starts when the clock resumes, so no day is missed.
func (schedule BackupSchedule) next(after time.Time) (time.Time, bool) {
	if !schedule.Enabled || schedule.validate() != nil {
		return time.Time{}, false
	}
	zone, _ := time.LoadLocation(schedule.Timezone)
	clock, _ := time.Parse("15:04", schedule.Time)
	local := after.In(zone)
	for offset := range backupMaxIntervalDays + 1 {
		candidate := time.Date(local.Year(), local.Month(), local.Day()+offset, clock.Hour(), clock.Minute(), 0, 0, zone)
		if candidate.After(after) && schedule.runsOn(candidate) {
			return candidate.UTC(), true
		}
	}
	return time.Time{}, false
}

func (schedule BackupSchedule) runsOn(day time.Time) bool {
	switch schedule.Frequency {
	case backupWeekly:
		return slices.Contains(schedule.Weekdays, (int(day.Weekday())+6)%7+1)
	case backupCustom:
		anchor, _ := time.Parse(time.DateOnly, schedule.Anchor)
		date := time.Date(day.Year(), day.Month(), day.Day(), 0, 0, 0, 0, time.UTC)
		days := int(date.Sub(anchor).Hours() / 24)
		return days >= 0 && days%schedule.IntervalDays == 0
	}
	return true
}

// BackupRetention keeps the latest backups and one per recent day, week and month.
type BackupRetention struct {
	Enabled     bool `json:"enabled"`
	KeepLast    int  `json:"keep_last"`
	KeepDaily   int  `json:"keep_daily"`
	KeepWeekly  int  `json:"keep_weekly"`
	KeepMonthly int  `json:"keep_monthly"`
}

func (retention BackupRetention) validate() error {
	if retention.KeepLast < 1 {
		return errors.New("keep at least the latest backup")
	}
	for _, count := range []int{retention.KeepLast, retention.KeepDaily, retention.KeepWeekly, retention.KeepMonthly} {
		if count < 0 || count > 366 {
			return errors.New("each retention count must be between 0 and 366")
		}
	}
	return nil
}
