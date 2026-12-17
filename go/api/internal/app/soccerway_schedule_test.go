package app

import (
	"log/slog"
	"slices"
	"testing"
	"time"
)

func TestSoccerwaySchedulesDefaultOnAndFollowTheProviderSwitch(t *testing.T) {
	t.Setenv("MATCHFORGE_SOCCERWAY_ENABLED", "")
	t.Setenv("MATCHFORGE_SOCCERWAY_LIVE_ENABLED", "")
	t.Setenv("MATCHFORGE_SOCCERWAY_BACKFILL_INTERVAL", "")
	live, backfill, err := soccerwayScheduleFromEnv()
	if err != nil || !live || backfill != 0 {
		t.Fatalf("defaults = %v %v %v, want live enabled and automatic backfill permanently off", live, backfill, err)
	}
	t.Setenv("MATCHFORGE_SOCCERWAY_LIVE_ENABLED", "false")
	t.Setenv("MATCHFORGE_SOCCERWAY_BACKFILL_INTERVAL", "20m")
	live, backfill, err = soccerwayScheduleFromEnv()
	if err != nil || live || backfill != 0 {
		t.Fatalf("live off with stale backfill interval = %v %v %v, want both off", live, backfill, err)
	}
	t.Setenv("MATCHFORGE_SOCCERWAY_ENABLED", "false")
	live, backfill, err = soccerwayScheduleFromEnv()
	if err != nil || live || backfill != 0 {
		t.Fatalf("disabled = %v %v %v, want both off", live, backfill, err)
	}
}

func TestSoccerwayLiveRunsOnItsOwnLiveLane(t *testing.T) {
	if !liveSyncLane(SyncSoccerwayLive) || liveSyncLane(SyncSoccerwayBackfill) {
		t.Fatal("SOCCERWAY_LIVE is a live lane; SOCCERWAY_BACKFILL is not")
	}
	args, err := providerSyncCommandArgs(SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, FullHistory: true})
	if err != nil || !slices.Contains(args, "--manual") || !slices.Contains(args, "--full-history") || slices.Contains(args, "--yield-to-manual") {
		t.Fatalf("manual backfill command = %v %v", args, err)
	}
}

func TestSoccerwayLiveSessionsAreNotStoppedByTheFotMobDeadline(t *testing.T) {
	stopped := make(chan SyncType, 2)
	runner := &CommandSyncRunner{LiveRunDeadline: time.Millisecond, logger: slog.New(slog.DiscardHandler)}
	for _, syncType := range []SyncType{SyncSoccerwayLive, SyncFotMob} {
		control := &syncRunControl{cancel: func(error) { stopped <- syncType }}
		defer runner.startLiveDeadline("run", syncType, control)()
	}
	if got := <-stopped; got != SyncFotMob {
		t.Fatalf("deadline stopped %s, want only FotMob", got)
	}
	select {
	case got := <-stopped:
		t.Fatalf("a Soccerway live session bounds itself; the deadline stopped %s", got)
	case <-time.After(20 * time.Millisecond):
	}
}

func TestSoccerwayDateScope(t *testing.T) {
	now := time.Date(2026, 11, 24, 1, 0, 0, 0, time.UTC)
	tests := []struct {
		name      string
		request   SyncRequest
		wantError bool
	}{
		{"empty live", SyncRequest{Type: SyncSoccerwayLive, SoccerwayManual: true}, false},
		{"midnight live", SyncRequest{Type: SyncSoccerwayLive, FromDate: "2026-11-23", Date: "2026-11-24"}, false},
		{"historical live", SyncRequest{Type: SyncSoccerwayLive, Date: "2026-11-22"}, true},
		{"future live", SyncRequest{Type: SyncSoccerwayLive, Date: "2026-11-25"}, true},
		{"multiple seasons", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, FromDate: "2018-06-01", Date: "2025-12-01"}, false},
		{"single day", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, Date: "2020-02-29"}, false},
		{"invalid", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, Date: "2021-02-29"}, true},
		{"year zero", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, Date: "0000-01-01"}, true},
		{"reversed", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, FromDate: "2024-01-02", Date: "2024-01-01"}, true},
		{"open ended", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, FromDate: "2023-03-01"}, true},
		{"missing scope", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true}, true},
		{"full history", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, FullHistory: true}, false},
		{"conflicting full history", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, Date: "2020-01-01", FullHistory: true}, true},
		{"automatic rejected", SyncRequest{Type: SyncSoccerwayBackfill, FullHistory: true}, true},
		{"scheduled backlog rejected", SyncRequest{Type: SyncSoccerwayBackfill}, true},
		{"upcoming fixtures", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, FromDate: "2026-11-23", Date: "2026-12-01"}, false},
		{"beyond the listing", SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, Date: "2026-12-02"}, true},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if err := validateSoccerwayScope(tc.request, now); (err != nil) != tc.wantError {
				t.Fatalf("validation = %v, want error %v", err, tc.wantError)
			}
		})
	}
}

func TestSoccerwayRetryPreservesScope(t *testing.T) {
	date := "2026-01-30"
	run := SyncRun{
		ID: "original", Type: SyncSoccerwayBackfill, RequestedDate: &date,
		Parameters: map[string]any{"soccerway_manual": true, "from_date": "2019-07-01"},
	}
	request := syncRequestFromRun(run)
	args, err := providerSyncCommandArgs(request)
	if err != nil || request.RetryOf != run.ID ||
		!slices.Equal(args[5:], []string{"soccerway-backfill", "--date", date, "--from-date", "2019-07-01", "--manual"}) {
		t.Fatalf("scoped retry = %+v, %v, %v", request, args, err)
	}
}

func TestSoccerwayHandoffOnlyContinuesSuccessfulActiveSessions(t *testing.T) {
	runner := &CommandSyncRunner{soccerwayLiveHandoff: make(chan struct{}, 1)}
	tests := []struct {
		request SyncRequest
		status  string
		ended   string
		want    bool
	}{
		{SyncRequest{Type: SyncSoccerwayLive}, "SUCCEEDED", "SESSION_LIMIT", true},
		{SyncRequest{Type: SyncSoccerwayLive, SoccerwayManual: true}, "SUCCEEDED", "NO_TARGETS", true},
		{SyncRequest{Type: SyncSoccerwayLive}, "SUCCEEDED", "NO_TARGETS", false},
		{SyncRequest{Type: SyncSoccerwayLive}, "FAILED", "LISTING_UNAVAILABLE", false},
		{SyncRequest{Type: SyncSoccerwayBackfill}, "SUCCEEDED", "TIME_BUDGET", false},
	}
	for _, test := range tests {
		t.Run(string(test.request.Type)+"/"+test.status+"/"+test.ended, func(t *testing.T) {
			runner.notifySoccerwayLiveHandoff(test.request, test.status, test.ended)
			runner.notifySoccerwayLiveHandoff(test.request, test.status, test.ended)
			select {
			case <-runner.soccerwayLiveHandoff:
				if !test.want || len(runner.soccerwayLiveHandoff) != 0 {
					t.Fatal("unexpected or duplicate handoff")
				}
			default:
				if test.want {
					t.Fatal("missing handoff")
				}
			}
		})
	}
}

func TestSoccerwayFixtureSyncRunsOnItsOwnLane(t *testing.T) {
	if liveSyncLane(SyncSoccerwayFixtures) {
		t.Fatal("SOCCERWAY_FIXTURES is not a live lane")
	}
	if syncProvider(SyncRequest{Type: SyncSoccerwayFixtures}) != "soccerway" {
		t.Fatal("SOCCERWAY_FIXTURES fetches from Soccerway")
	}
	args, err := providerSyncCommandArgs(SyncRequest{Type: SyncSoccerwayFixtures})
	if err != nil || !slices.Contains(args, "soccerway-fixtures") || slices.Contains(args, "--yield-to-manual") {
		t.Fatalf("fixture command = %v %v", args, err)
	}
}

func TestSoccerwayStandingsSyncRunsOnItsOwnLane(t *testing.T) {
	if liveSyncLane(SyncSoccerwayStandings) {
		t.Fatal("SOCCERWAY_STANDINGS is not a live lane")
	}
	if syncProvider(SyncRequest{Type: SyncSoccerwayStandings}) != "soccerway" {
		t.Fatal("SOCCERWAY_STANDINGS fetches from Soccerway")
	}
	args, err := providerSyncCommandArgs(SyncRequest{Type: SyncSoccerwayStandings})
	if err != nil || !slices.Contains(args, "soccerway-standings") || !slices.Contains(args, "--limit") {
		t.Fatalf("standings command = %v %v", args, err)
	}
	t.Setenv("MATCHFORGE_SOCCERWAY_ENABLED", "")
	t.Setenv("MATCHFORGE_SOCCERWAY_STANDINGS_SECONDS", "")
	if interval, err := soccerwayStandingsIntervalFromEnv(); err != nil || interval != 15*time.Minute {
		t.Fatalf("default = %v %v, want fifteen minutes", interval, err)
	}
	t.Setenv("MATCHFORGE_SOCCERWAY_STANDINGS_SECONDS", "0")
	if interval, err := soccerwayStandingsIntervalFromEnv(); err != nil || interval != 0 {
		t.Fatalf("zero = %v %v, want off", interval, err)
	}
}

func TestSoccerwayFixtureScheduleDefaultsOnAndFollowsTheProviderSwitch(t *testing.T) {
	t.Setenv("MATCHFORGE_SOCCERWAY_ENABLED", "")
	t.Setenv("MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL", "")
	if interval, err := soccerwayFixturesIntervalFromEnv(); err != nil || interval != 15*time.Minute {
		t.Fatalf("default = %v %v, want fifteen minutes", interval, err)
	}
	t.Setenv("MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL", "0")
	if interval, err := soccerwayFixturesIntervalFromEnv(); err != nil || interval != 0 {
		t.Fatalf("zero = %v %v, want off", interval, err)
	}
	t.Setenv("MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL", "5m")
	t.Setenv("MATCHFORGE_SOCCERWAY_ENABLED", "false")
	if interval, err := soccerwayFixturesIntervalFromEnv(); err != nil || interval != 0 {
		t.Fatalf("provider off = %v %v, want off", interval, err)
	}
}

func requireDurationPtr(t *testing.T, label string, got *float64, want float64) {
	t.Helper()
	if got == nil || *got != want {
		t.Fatalf("%s = %v, want %v", label, got, want)
	}
}

func TestAnnotateSyncRunExplainsQueuedManualBackfillAndDurations(t *testing.T) {
	now := time.Date(2026, 12, 8, 15, 10, 0, 0, time.UTC)
	started := now.Add(-45 * time.Second)
	blocker := "b4e40ed8-f8ba-4ebc-b9a1-7d1006a739fe"
	pos := 1
	runs := []SyncRun{
		{
			ID: "0638220c-3e92-443b-a058-af97e1ea882e", Type: SyncSoccerwayBackfill, Status: "QUEUED",
			RequestedAt: now.Add(-30 * time.Second), QueuePosition: &pos,
			Parameters: map[string]any{"soccerway_manual": true, "resumed_after_shutdown": true},
		},
		{
			ID: blocker, Type: SyncSoccerwayBackfill, Status: "RUNNING",
			RequestedAt: now.Add(-50 * time.Second), StartedAt: &started,
			Parameters: map[string]any{"soccerway_manual": true},
		},
	}
	eligibility := &syncEligibility{
		Operations: map[SyncType]syncOperationEligibility{
			SyncSoccerwayBackfill: {
				Lanes:     []string{"SOCCERWAY_BACKFILL"},
				Conflicts: []syncLaneClaim{{Lane: "SOCCERWAY_BACKFILL", RunID: blocker, Type: SyncSoccerwayBackfill, Status: "RUNNING"}},
				Eligible:  true, Queues: true,
			},
		},
	}
	annotateSyncRuns(runs, eligibility, now)
	requireDurationPtr(t, "queued duration", runs[0].QueueDurationSeconds, 30)
	if runs[0].BlockingRunID == nil || *runs[0].BlockingRunID != blocker || runs[0].BlockingReason == "" {
		t.Fatalf("queued blocking diagnostics missing: %+v", runs[0])
	}
	if runs[0].RecoveryState != "AUTO_RESUMED" {
		t.Fatalf("recovery state = %q, want AUTO_RESUMED", runs[0].RecoveryState)
	}
	requireDurationPtr(t, "running queue duration", runs[1].QueueDurationSeconds, 5)
	requireDurationPtr(t, "running execution duration", runs[1].ExecutionDurationSeconds, 45)
}
