package app

import (
	"context"
	"errors"
	"log/slog"
	"slices"
	"testing"
	"time"
)

// scheduledRuns is a runner that keeps its runs by identity, as the database does.
type scheduledRuns struct {
	scheduleRunner
	runs  map[string]SyncRequest
	busy  int
	tried int
}

func (runner *scheduledRuns) Get(_ context.Context, id string) (SyncRun, error) {
	if _, ok := runner.runs[id]; !ok {
		return SyncRun{}, errSyncRunNotFound
	}
	return SyncRun{ID: id}, nil
}

func (runner *scheduledRuns) Start(_ context.Context, request SyncRequest) (SyncRun, error) {
	runner.tried++
	if runner.busy > 0 {
		runner.busy--
		return SyncRun{}, syncConflictError{ActiveRun: SyncRun{Type: SyncResultRecovery}}
	}
	id, err := syncRequestID(request)
	if err != nil {
		return SyncRun{}, err
	}
	runner.runs[id] = request
	return SyncRun{ID: id}, nil
}

func fullSyncScheduler(runner SyncRunner) *App {
	return NewWithSyncRunner(Config{FullSyncScheduleEnabled: true}, slog.New(slog.DiscardHandler),
		readinessStub{}, unavailableProductStore{}, runner)
}

func TestNextFullSyncIsOneOClockInLagosWhateverTheHostZone(t *testing.T) {
	newYork, err := time.LoadLocation("America/New_York")
	if err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct{ now, want time.Time }{
		{time.Date(2026, 12, 12, 23, 59, 0, 0, time.UTC), time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC)},
		{time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC), time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)},
		// The host's clocks change on 14 March 2027; Lagos does not follow.
		{time.Date(2027, 3, 13, 18, 59, 0, 0, newYork), time.Date(2027, 3, 14, 0, 0, 0, 0, time.UTC)},
		{time.Date(2027, 3, 14, 19, 59, 0, 0, newYork), time.Date(2027, 3, 15, 0, 0, 0, 0, time.UTC)},
	} {
		got := nextFullSync(test.now)
		if !got.Equal(test.want) || got.In(fullSyncScheduleLocation).Format("15:04") != "01:00" {
			t.Fatalf("next after %s = %s, want %s", test.now, got, test.want)
		}
	}
}

func TestDailyFullSyncStartsOncePerLagosDay(t *testing.T) {
	runner := &scheduledRuns{runs: map[string]SyncRequest{}}
	start := func(now time.Time) {
		// A new App each time: a restart must not start the day's run again.
		fullSyncScheduler(runner).startDailyFullSync(t.Context(), now)
	}
	start(time.Date(2026, 12, 12, 23, 59, 59, 0, time.UTC)) // 00:59:59 in Lagos
	if len(runner.runs) != 0 {
		t.Fatal("started before 01:00 in Lagos")
	}
	runner.busy = 1
	start(time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC)) // refused: the lanes are busy
	start(time.Date(2026, 12, 13, 0, 1, 0, 0, time.UTC))
	start(time.Date(2026, 12, 13, 0, 2, 0, 0, time.UTC))
	if len(runner.runs) != 1 || runner.tried != 2 {
		t.Fatalf("runs = %v after %d starts, want one run on the second", runner.runs, runner.tried)
	}
	start(time.Date(2026, 12, 14, 4, 59, 0, 0, time.UTC)) // 05:59 Lagos: the API was down at 01:00
	if len(runner.runs) != 2 {
		t.Fatalf("a missed start was not made up: %v", runner.runs)
	}
	// A deployment or restart later in the day starts no bulk run.
	start(time.Date(2026, 12, 15, 5, 1, 0, 0, time.UTC)) // 06:01 Lagos
	start(time.Date(2026, 12, 15, 13, 0, 0, 0, time.UTC))
	if _, started := runner.runs[fullSyncRunID("2026-12-15")]; started || len(runner.runs) != 2 {
		t.Fatalf("a late start began a Full Sync: %v", runner.runs)
	}
	for _, day := range []string{"2026-12-13", "2026-12-14"} {
		if request := runner.runs[fullSyncRunID(day)]; request.Date != day || request.Initiator != fullSyncScheduleInitiator {
			t.Fatalf("run of %s = %+v", day, request)
		}
	}
}

func TestScheduledFullSyncRunsTheManualOperation(t *testing.T) {
	runner := &scheduledRuns{runs: map[string]SyncRequest{}}
	fullSyncScheduler(runner).startDailyFullSync(t.Context(), time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC))
	scheduled, err := syncCommandArgs(runner.runs[fullSyncRunID("2026-12-13")])
	if err != nil {
		t.Fatal(err)
	}
	manual, err := syncCommandArgs(SyncRequest{Type: SyncAllData, Date: "2026-12-13", Initiator: "ADMIN"})
	if err != nil || !slices.Equal(scheduled, manual) {
		t.Fatalf("scheduled = %v, manual = %v, %v", scheduled, manual, err)
	}
}

func TestARetryOfAScheduledFullSyncIsANewRun(t *testing.T) {
	day := "2026-12-13"
	run := SyncRun{
		ID: fullSyncRunID(day), Type: SyncAllData, RequestedDate: &day,
		Parameters: map[string]any{"initiator": fullSyncScheduleInitiator},
	}
	retry := retryRequest(run)
	retry.Initiator = fullSyncScheduleInitiator // what a resume after a restart keeps
	id, err := syncRequestID(retry)
	if err != nil || id == run.ID || retry.RetryOf != run.ID {
		t.Fatalf("retry %+v has identity %s, %v", retry, id, err)
	}
}

// The operational tick starts only score updates; fixtures, history, predictions and
// official sources keep their own schedules beside the daily Full Sync.
func TestOnlyScoreUpdatesRunOnTheShortTimer(t *testing.T) {
	everything := Config{
		FotMobEnabled: true, PitchAPIEnabled: true, SoccerwayLiveEnabled: true,
		SoccerVitalEnabled: true, SoccerVitalLiveEnabled: true,
	}
	want := []SyncType{SyncFotMob, SyncPitchAPI, SyncSoccerwayLive, SyncSoccerVitalLive}
	got := operationalProviderTypes(everything)
	slices.Sort(got)
	slices.Sort(want)
	if !slices.Equal(got, want) {
		t.Fatalf("scheduled provider runs = %v, want %v", got, want)
	}
}

func TestFullSyncScheduleSwitch(t *testing.T) {
	t.Setenv("DATABASE_URL", "test-database-url")
	t.Setenv("POSTGRES_ADDR", "127.0.0.1:1")
	t.Setenv("REDIS_ADDR", "127.0.0.1:2")
	for _, test := range []struct {
		interval, schedule string
		want               bool
	}{{"2m", "", true}, {"2m", "off", false}, {"0", "", false}} {
		t.Setenv("MATCHFORGE_OPERATIONAL_SYNC_INTERVAL", test.interval)
		t.Setenv("MATCHFORGE_FULL_SYNC_SCHEDULE", test.schedule)
		config, err := ConfigFromEnv("test")
		if err != nil || config.FullSyncScheduleEnabled != test.want {
			t.Fatalf("%+v: enabled = %v, %v", test, config.FullSyncScheduleEnabled, err)
		}
	}
	view := (&App{}).fullSyncScheduleView(time.Now())
	if view["enabled"] != false || view["next_run_at"] != nil {
		t.Fatalf("a schedule that is off promises a run: %v", view)
	}
}

func fullSyncRun(status string, step map[string]any) SyncRun {
	step["name"] = "provider"
	return SyncRun{ID: "full", Type: SyncAllData, Status: status, Summary: map[string]any{
		"pipeline": map[string]any{
			"window": map[string]any{"from_date": "2026-12-12", "date": "2026-12-13"},
			"stages": []any{map[string]any{"steps": []any{step}}},
		},
	}}
}

func TestFullSyncStepRetryRunsOnlyThatProvidersOwnSync(t *testing.T) {
	for _, test := range []struct {
		name, syncType, status, run string
		date                        string
		allowed                     bool
	}{
		{"failed provider", "PITCHAPI_SYNC", "FAILED", "SUCCEEDED", "2026-12-13", true},
		{"while the others still run", "FOTMOB_SYNC", "FAILED", "RUNNING", "2026-12-13", true},
		{"no date range", "FORECAST_REFRESH", "TIMED_OUT", "FAILED", "", true},
		{"cut off with its run", "FOTMOB_SYNC", "RUNNING", "CANCELLED", "2026-12-13", true},
		{"still running", "FOTMOB_SYNC", "RUNNING", "RUNNING", "", false},
		{"succeeded", "FOTMOB_SYNC", "SUCCEEDED", "SUCCEEDED", "", false},
		{"suspended or disabled", "OPENFOOTBALL", "SKIPPED", "SUCCEEDED", "", false},
		{"no operation of its own", "", "FAILED", "FAILED", "", false},
		{"not a provider", "STORAGE_LIFECYCLE", "FAILED", "FAILED", "", false},
	} {
		t.Run(test.name, func(t *testing.T) {
			run := fullSyncRun(test.run, map[string]any{"status": test.status, "sync_type": test.syncType})
			request, err := fullSyncStepRequest(run, "provider")
			if !test.allowed {
				if !errors.Is(err, errFullSyncStepNotRetryable) {
					t.Fatalf("request = %+v, %v, want a refusal", request, err)
				}
				return
			}
			if err != nil || request.Type != SyncType(test.syncType) || request.RetryOf != "full" || request.Date != test.date {
				t.Fatalf("request = %+v, %v", request, err)
			}
			if _, err := syncCommandArgs(request); err != nil {
				t.Fatal(err)
			}
		})
	}
	if _, err := fullSyncStepRequest(fullSyncRun("FAILED", map[string]any{"status": "FAILED"}), "other"); !errors.Is(err, errSyncRunNotFound) {
		t.Fatalf("unknown step = %v", err)
	}
}

func TestBTFScoresOperationalSchedulingAndArgs(t *testing.T) {
	got := operationalProviderTypes(Config{BTFScoresEnabled: true})
	if !slices.Equal(got, []SyncType{SyncBTFScoresLive}) {
		t.Fatalf("operationalProviderTypes(BTFScoresEnabled=true) = %v, want [BTFSCORES_LIVE]", got)
	}
	if !liveSyncLane(SyncBTFScoresLive) || liveSyncLane(SyncBTFScores) {
		t.Fatalf("unexpected liveSyncLane for BTFScores: live=%v sync=%v", liveSyncLane(SyncBTFScoresLive), liveSyncLane(SyncBTFScores))
	}
	req := scheduledOperationalSyncRequest(SyncBTFScoresLive, time.Date(2026, 12, 16, 12, 0, 0, 0, time.UTC))
	if req.Type != SyncBTFScoresLive || req.Date != "" || req.FromDate != "" {
		t.Fatalf("scheduledOperationalSyncRequest(BTFSCORES_LIVE) = %+v, want no date range", req)
	}
	liveArgs, err := syncCommandArgs(SyncRequest{Type: SyncBTFScoresLive})
	if err != nil || !slices.Contains(liveArgs, "btfscores-live") || slices.Contains(liveArgs, "--date") {
		t.Fatalf("btfscores-live args = %v, err=%v", liveArgs, err)
	}
	syncArgs, err := syncCommandArgs(SyncRequest{Type: SyncBTFScores, FromDate: "2026-12-15", Date: "2026-12-16"})
	if err != nil || !slices.Contains(syncArgs, "btfscores-sync") || !slices.Contains(syncArgs, "--from-date") || !slices.Contains(syncArgs, "--date") {
		t.Fatalf("btfscores-sync args = %v, err=%v", syncArgs, err)
	}
}
