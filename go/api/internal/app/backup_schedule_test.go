package app

import (
	"testing"
	"time"
)

func TestBackupScheduleFindsTheNextStartInItsTimeZone(t *testing.T) {
	at := func(value string) time.Time {
		parsed, err := time.Parse(time.RFC3339, value)
		if err != nil {
			t.Fatal(err)
		}
		return parsed
	}
	daily := BackupSchedule{Enabled: true, Frequency: backupDaily, Time: "02:30", Timezone: "Africa/Lagos"}
	weekly := BackupSchedule{Enabled: true, Frequency: backupWeekly, Time: "02:30", Weekdays: []int{7, 3}, Timezone: "UTC"}
	custom := BackupSchedule{Enabled: true, Frequency: backupCustom, Time: "00:00", IntervalDays: 10, Anchor: "2026-12-01", Timezone: "UTC"}
	clockChange := BackupSchedule{Enabled: true, Frequency: backupDaily, Time: "01:30", Timezone: "Europe/London"}
	for name, item := range map[string]struct {
		schedule    BackupSchedule
		after, want string
	}{
		"later today":        {daily, "2026-12-12T00:00:00Z", "2026-12-12T01:30:00Z"},
		"exactly now":        {daily, "2026-12-12T01:30:00Z", "2026-12-13T01:30:00Z"},
		"Sunday is 7":        {weekly, "2026-12-10T00:00:00Z", "2026-12-13T02:30:00Z"},
		"then Wednesday":     {weekly, "2026-12-13T02:30:00Z", "2026-12-16T02:30:00Z"},
		"every ten days":     {custom, "2026-12-01T00:00:00Z", "2026-12-11T00:00:00Z"},
		"before the anchor":  {custom, "2026-11-28T09:00:00Z", "2026-12-01T00:00:00Z"},
		"skipped clock time": {clockChange, "2027-03-27T12:00:00Z", "2027-03-28T01:30:00Z"},
	} {
		next, ok := item.schedule.next(at(item.after))
		if !ok || !next.Equal(at(item.want)) {
			t.Errorf("%s: got %s, want %s", name, next, item.want)
		}
	}
	daily.Enabled = false
	if _, ok := daily.next(time.Now()); ok {
		t.Error("a disabled schedule has no next start")
	}
	for name, invalid := range map[string]BackupSchedule{
		"no weekday":   {Frequency: backupWeekly, Time: "02:30", Timezone: "UTC"},
		"wrong day":    {Frequency: backupWeekly, Time: "02:30", Weekdays: []int{8}, Timezone: "UTC"},
		"no interval":  {Frequency: backupCustom, Time: "02:30", Anchor: "2026-12-01", Timezone: "UTC"},
		"server zone":  {Frequency: backupDaily, Time: "02:30", Timezone: "Local"},
		"unknown zone": {Frequency: backupDaily, Time: "02:30", Timezone: "Mars/Base"},
	} {
		if invalid.validate() == nil {
			t.Errorf("%s was accepted", name)
		}
	}
}
