package app

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type scheduleRunner struct {
	requests chan SyncRequest
}

type forecastScheduleRunner struct {
	scheduleRunner
	pending bool
}

type contextReportScheduleRunner struct {
	scheduleRunner
	pending bool
}

func (runner forecastScheduleRunner) PendingForecastRefresh(context.Context) (bool, error) {
	return runner.pending, nil
}

func (runner contextReportScheduleRunner) PendingPublicReports(context.Context) (bool, error) {
	return runner.pending, nil
}

func (runner scheduleRunner) Start(_ context.Context, request SyncRequest) (SyncRun, error) {
	runner.requests <- request
	return SyncRun{}, nil
}
func (scheduleRunner) Stop(context.Context, string) (SyncRun, error)  { return SyncRun{}, nil }
func (scheduleRunner) Retry(context.Context, string) (SyncRun, error) { return SyncRun{}, nil }
func (scheduleRunner) List(context.Context) ([]SyncRun, error)        { return nil, nil }
func (scheduleRunner) Get(context.Context, string) (SyncRun, error)   { return SyncRun{}, nil }
func (scheduleRunner) Coverage(context.Context) (Coverage, error)     { return Coverage{}, nil }

// busyLaneRunner refuses the first starts as if another bulk-lane job held the lane.
type busyLaneRunner struct {
	scheduleRunner
	busy *atomic.Int32
}

func (runner busyLaneRunner) Start(ctx context.Context, request SyncRequest) (SyncRun, error) {
	if runner.busy.Add(-1) >= 0 {
		return SyncRun{}, syncConflictError{ActiveRun: SyncRun{Type: SyncForecastRefresh}}
	}
	return runner.scheduleRunner.Start(ctx, request)
}

func TestResultRecoveryRetriesWhenTheBulkLaneIsBusy(t *testing.T) {
	previous := resultRecoveryRetryDelay
	resultRecoveryRetryDelay = 10 * time.Millisecond
	t.Cleanup(func() { resultRecoveryRetryDelay = previous })
	requests := make(chan SyncRequest, 1)
	busy := &atomic.Int32{}
	busy.Store(2)
	application := NewWithSyncRunner(
		Config{ResultRecoveryInterval: time.Hour},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, unavailableProductStore{},
		busyLaneRunner{scheduleRunner: scheduleRunner{requests: requests}, busy: busy},
	)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go application.runResultRecoverySchedule(ctx, nil)

	select {
	case request := <-requests:
		if request.Type != SyncResultRecovery {
			t.Fatalf("started %s, want RESULT_RECOVERY", request.Type)
		}
	case <-time.After(time.Second):
		t.Fatal("recovery was not retried after the bulk lane was busy; it waited for the interval")
	}
	select {
	case request := <-requests:
		t.Fatalf("unexpected second start %s before the next interval", request.Type)
	case <-time.After(50 * time.Millisecond):
	}
}

func TestOperationalScheduleStartsEveryEnabledProviderWithoutBrowserTraffic(t *testing.T) {
	requests := make(chan SyncRequest, 2)
	application := NewWithSyncRunner(
		Config{OperationalSyncInterval: time.Hour, FotMobEnabled: true, PitchAPIEnabled: true},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, unavailableProductStore{},
		scheduleRunner{requests: requests},
	)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go application.runOperationalSyncSchedule(ctx, nil)

	seen := map[SyncType]bool{}
	for len(seen) < 2 {
		select {
		case request := <-requests:
			seen[request.Type] = true
			if request.Date == "" {
				t.Fatal("scheduled request date is empty")
			}
			lagos := time.FixedZone("Africa/Lagos", 60*60)
			if request.FromDate != time.Now().In(lagos).AddDate(0, 0, -1).Format("2006-01-02") {
				t.Fatalf("scheduled range starts at %q, want yesterday", request.FromDate)
			}
		case <-time.After(time.Second):
			t.Fatalf("scheduled providers = %v, want FotMob and PitchAPI", seen)
		}
	}
	if !seen[SyncFotMob] || !seen[SyncPitchAPI] {
		t.Fatalf("scheduled providers = %v, want FotMob and PitchAPI", seen)
	}
}

func TestScheduledOperationalSyncCoversYesterdayThroughTomorrowInLagos(t *testing.T) {
	// 23:30 UTC on 14 November is 00:30 on 15 November in Lagos.
	request := scheduledOperationalSyncRequest(SyncFotMob, time.Date(2026, 11, 14, 23, 30, 0, 0, time.UTC))
	if request.Type != SyncFotMob || request.FromDate != "2026-11-14" || request.Date != "2026-11-16" {
		t.Fatalf("scheduled request = %+v, want FotMob from 2026-11-14 through 2026-11-16", request)
	}
}

func TestHistoryScheduleRequiresEnablementAndSubmitsBoundedDurableWork(t *testing.T) {
	requests := make(chan SyncRequest, 2)
	application := NewWithSyncRunner(
		Config{HistorySyncInterval: time.Hour, PitchAPIEnabled: true},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, unavailableProductStore{},
		scheduleRunner{requests: requests},
	)
	application.runHistorySyncSchedule(context.Background())
	select {
	case <-requests:
		t.Fatal("disabled history acquisition submitted work")
	default:
	}
	application.config.HistorySyncEnabled = true
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go application.runHistorySyncSchedule(ctx)
	select {
	case request := <-requests:
		if request.Type != SyncHistoryBackfill || !request.ScheduledHistory {
			t.Fatalf("scheduled history request = %+v", request)
		}
		args, err := syncCommandArgs(request)
		if err != nil || !strings.Contains(strings.Join(args, " "), "--scheduled") {
			t.Fatalf("scheduled command = %v, error = %v", args, err)
		}
		retry := syncRequestFromRun(SyncRun{Type: request.Type, Parameters: syncParameters(request)})
		if !retry.ScheduledHistory {
			t.Fatal("durable retry lost scheduled acquisition limits")
		}
	case <-time.After(time.Second):
		t.Fatal("enabled history acquisition did not progress without browser traffic")
	}
}

func TestPendingForecastScheduleUsesDurableBoundedJob(t *testing.T) {
	requests := make(chan SyncRequest, 1)
	application := NewWithSyncRunner(
		Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)),
		readinessStub{}, unavailableProductStore{},
		forecastScheduleRunner{scheduleRunner: scheduleRunner{requests: requests}, pending: true},
	)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go application.runForecastRefreshSchedule(ctx)
	select {
	case request := <-requests:
		if request.Type != SyncForecastRefresh || !request.PendingOnly {
			t.Fatalf("scheduled forecast request = %+v", request)
		}
		args, err := syncCommandArgs(request)
		if err != nil || !strings.Contains(strings.Join(args, " "), "--pending-only") {
			t.Fatalf("scheduled command = %v, error = %v", args, err)
		}
		retry := syncRequestFromRun(SyncRun{Type: request.Type, Parameters: syncParameters(request)})
		if !retry.PendingOnly {
			t.Fatal("durable retry lost pending-only scope")
		}
	case <-time.After(time.Second):
		t.Fatal("pending forecast work did not progress without browser traffic")
	}
}

func TestPendingContextReportScheduleUsesDurableJob(t *testing.T) {
	requests := make(chan SyncRequest, 1)
	application := NewWithSyncRunner(
		Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)),
		readinessStub{}, unavailableProductStore{},
		contextReportScheduleRunner{scheduleRunner: scheduleRunner{requests: requests}, pending: true},
	)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go application.runPublicReportSchedule(ctx)
	select {
	case request := <-requests:
		if request.Type != SyncPublicReports {
			t.Fatalf("scheduled context report request = %+v", request)
		}
		args, err := syncCommandArgs(request)
		if err != nil || !strings.Contains(strings.Join(args, " "), "refresh-public-reports") {
			t.Fatalf("scheduled command = %v, error = %v", args, err)
		}
	case <-time.After(time.Second):
		t.Fatal("pending public reports did not progress without browser traffic")
	}
}

func TestExternalSettlementQueueWakesWithoutPublicReportWork(t *testing.T) {
	requests := make(chan SyncRequest, 1)
	application := NewWithSyncRunner(
		Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)),
		readinessStub{}, unavailableProductStore{}, scheduleRunner{requests: requests},
	)
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	wake := make(chan struct{}, 1)
	checked := make(chan struct{}, 1)
	var pending atomic.Bool
	check := func(context.Context) (bool, error) {
		ready := pending.Load()
		select {
		case checked <- struct{}{}:
		default:
		}
		return ready, nil
	}
	go application.runPendingSyncSchedule(ctx, SyncExternalSettlement, check, wake)
	select {
	case <-checked:
	case <-ctx.Done():
		t.Fatal("scheduler did not check the durable queue on startup")
	}
	pending.Store(true)
	wake <- struct{}{}
	select {
	case request := <-requests:
		if request.Type != SyncExternalSettlement || !request.PendingOnly {
			t.Fatalf("automatic settlement request = %+v", request)
		}
	case <-ctx.Done():
		t.Fatal("settlement was not started after the queue notification")
	}
}

func TestHistoryThroughputRequiresAnObservedSchedulingInterval(t *testing.T) {
	progress := []ProviderHistoryProgress{
		{Pending: 4, Completions24Hours: 2, ObservedSeconds: 3599},
		{Pending: 4, Completions24Hours: 2, ObservedSeconds: 3600},
		{Pending: 4, ObservedSeconds: 3600},
	}
	calculateHistoryThroughput(progress, time.Hour)
	if progress[0].EstimatedDrainHours != nil || progress[2].CompletionsPerHour != nil {
		t.Fatal("unmeasured throughput was estimated")
	}
	if progress[1].CompletionsPerHour == nil || *progress[1].CompletionsPerHour != 2 ||
		progress[1].EstimatedDrainHours == nil || *progress[1].EstimatedDrainHours != 2 {
		t.Fatalf("measured throughput = %+v", progress[1])
	}
}

type readinessStub struct {
	err error
}

func (stub readinessStub) Ready(context.Context) error {
	return stub.err
}

func TestOperationalEndpoints(t *testing.T) {
	tests := []struct {
		name       string
		path       string
		readiness  error
		statusCode int
		body       string
	}{
		{name: "health", path: "/healthz", statusCode: http.StatusOK, body: `{"status":"ok"}`},
		{name: "ready", path: "/readyz", statusCode: http.StatusOK, body: `{"status":"ready"}`},
		{name: "not ready", path: "/readyz", readiness: errors.New("offline"), statusCode: http.StatusServiceUnavailable, body: `{"status":"unavailable"}`},
		{name: "version", path: "/version", statusCode: http.StatusOK, body: `{"built_at":"unknown","code_commit_sha":"unknown","dependency_lock_sha256":"unknown","deployed_at":"2026-11-17T05:00:00Z","migration_version":"","release_id":"","version":"test-version","worktree_state":"unknown"}`},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			application := New(
				Config{Version: "test-version", DeployedAt: "2026-11-17T05:00:00Z"},
				slog.New(slog.NewTextHandler(io.Discard, nil)),
				readinessStub{err: test.readiness},
			)
			request := httptest.NewRequest(http.MethodGet, test.path, nil)
			response := httptest.NewRecorder()

			application.Handler().ServeHTTP(response, request)

			if response.Code != test.statusCode {
				t.Fatalf("status = %d, want %d", response.Code, test.statusCode)
			}
			if strings.TrimSpace(response.Body.String()) != test.body {
				t.Fatalf("body = %q, want %q", response.Body.String(), test.body)
			}
			if contentType := response.Header().Get("Content-Type"); contentType != "application/json" {
				t.Fatalf("Content-Type = %q, want application/json", contentType)
			}
		})
	}
}

func TestConfigFromEnvRejectsInvalidAddress(t *testing.T) {
	t.Setenv("DATABASE_URL", "test-database-url")
	t.Setenv("POSTGRES_ADDR", "127.0.0.1:1")
	t.Setenv("REDIS_ADDR", "127.0.0.1:2")
	t.Setenv("API_ADDR", "missing-port")

	_, err := ConfigFromEnv("test")

	if err == nil || !strings.Contains(err.Error(), "API_ADDR must be host:port") {
		t.Fatalf("error = %v, want API_ADDR validation error", err)
	}
}

func TestConfigFromEnvRejectsNonPositiveDuration(t *testing.T) {
	t.Setenv("DATABASE_URL", "test-database-url")
	t.Setenv("POSTGRES_ADDR", "127.0.0.1:1")
	t.Setenv("REDIS_ADDR", "127.0.0.1:2")
	t.Setenv("DEPENDENCY_TIMEOUT", "0s")

	_, err := ConfigFromEnv("test")

	if err == nil || err.Error() != "DEPENDENCY_TIMEOUT must be a positive duration" {
		t.Fatalf("error = %v, want positive duration validation error", err)
	}
}

func TestHistorySyncIntervalAcceptsSubHourlyCadence(t *testing.T) {
	for _, value := range []string{"0s", "-1m", "invalid"} {
		t.Setenv("MATCHFORGE_HISTORY_SYNC_INTERVAL", value)
		if _, err := durationFromEnv("MATCHFORGE_HISTORY_SYNC_INTERVAL", time.Hour); err == nil {
			t.Fatalf("interval %q was accepted", value)
		}
	}
	t.Setenv("MATCHFORGE_HISTORY_SYNC_INTERVAL", "30m")
	interval, err := durationFromEnv("MATCHFORGE_HISTORY_SYNC_INTERVAL", time.Hour)
	if err != nil || interval != 30*time.Minute {
		t.Fatalf("configured interval = %s, error = %v", interval, err)
	}
}

func TestConfigFromEnvRequiresDatabaseURL(t *testing.T) {
	t.Setenv("DATABASE_URL", "")

	_, err := ConfigFromEnv("test")

	if err == nil || err.Error() != "DATABASE_URL is required" {
		t.Fatalf("error = %v, want required DATABASE_URL error", err)
	}
}

// stallingRunner blocks its first start, standing in for a machine asleep or a
// process paused while many schedule ticks pass.
type stallingRunner struct {
	scheduleRunner
	stall  time.Duration
	starts *atomic.Int32
	times  chan time.Time
}

func (runner stallingRunner) Start(context.Context, SyncRequest) (SyncRun, error) {
	if runner.starts.Add(1) == 1 {
		time.Sleep(runner.stall)
	}
	runner.times <- time.Now()
	return SyncRun{}, nil
}

// After a stall covering ten intervals the schedule starts once more, not ten
// times: missed ticks coalesce instead of replaying.
func TestOperationalScheduleCoalescesTicksMissedDuringSleep(t *testing.T) {
	starts := &atomic.Int32{}
	times := make(chan time.Time, 64)
	application := NewWithSyncRunner(
		Config{OperationalSyncInterval: 20 * time.Millisecond, FotMobEnabled: true},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, unavailableProductStore{},
		stallingRunner{stall: 200 * time.Millisecond, starts: starts, times: times},
	)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go application.runOperationalSyncSchedule(ctx, nil)
	woke := <-times
	burst := 0
	deadline := time.After(10 * time.Millisecond)
	for collecting := true; collecting; {
		select {
		case <-times:
			burst++
		case <-deadline:
			collecting = false
		}
	}
	if burst > 2 {
		t.Fatalf("%d starts within 10ms of waking at %v; missed ticks were replayed", burst, woke)
	}
}

func TestConfigFromEnvReadsAPIDatabasePoolSize(t *testing.T) {
	t.Setenv("DATABASE_URL", "test-database-url")
	t.Setenv("POSTGRES_ADDR", "127.0.0.1:1")
	t.Setenv("REDIS_ADDR", "127.0.0.1:2")
	for value, want := range map[string]int32{"": 0, "20": 20} {
		t.Setenv("MATCHFORGE_API_DB_MAX_CONNS", value)
		config, err := ConfigFromEnv("test")
		if err != nil || config.DatabaseMaxConns != want {
			t.Fatalf("%q: max conns %d, error %v", value, config.DatabaseMaxConns, err)
		}
	}
	for _, value := range []string{"3", "201", "many", "-5"} {
		t.Setenv("MATCHFORGE_API_DB_MAX_CONNS", value)
		if _, err := ConfigFromEnv("test"); err == nil || !strings.Contains(err.Error(), "MATCHFORGE_API_DB_MAX_CONNS") {
			t.Fatalf("%q accepted: %v", value, err)
		}
	}
}

func TestNewDatabasePoolAppliesAPISettings(t *testing.T) {
	// pgxpool connects lazily, so no database is needed.
	pool, err := NewDatabasePool(context.Background(), Config{DatabaseURL: "postgres://user:secret@127.0.0.1:1/db?sslmode=disable", DatabaseMaxConns: 20})
	if err != nil {
		t.Fatal(err)
	}
	defer pool.Close()
	if pool.Config().MaxConns != 20 {
		t.Fatalf("max conns %d", pool.Config().MaxConns)
	}
	if jit := pool.Config().ConnConfig.RuntimeParams["jit"]; jit != "off" {
		t.Fatalf("jit %q", jit)
	}
}

func TestFormMatchStatsJSON(t *testing.T) {
	intPtr := func(v int) *int { return &v }
	full := FormMatch{
		Opponent:        "Arsenal",
		Venue:           "HOME",
		GoalsFor:        2,
		GoalsAgainst:    1,
		Result:          "W",
		FixtureID:       "00000000-0000-0000-0000-000000000001",
		HTHomeGoals:     intPtr(1),
		HTAwayGoals:     intPtr(0),
		HTHomeCorners:   intPtr(3),
		HTAwayCorners:   intPtr(2),
		FTHomeCorners:   intPtr(7),
		FTAwayCorners:   intPtr(4),
		HomeYellowCards: intPtr(2),
		AwayYellowCards: intPtr(3),
		HomeRedCards:    intPtr(0),
		AwayRedCards:    intPtr(1),
	}
	encoded, err := json.Marshal(full)
	if err != nil {
		t.Fatal(err)
	}
	var decoded map[string]any
	if err := json.Unmarshal(encoded, &decoded); err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"ht_home_goals", "ht_away_goals", "ht_home_corners", "ht_away_corners", "ft_home_corners", "ft_away_corners", "home_yellow_cards", "away_yellow_cards", "home_red_cards", "away_red_cards"} {
		if _, ok := decoded[key]; !ok {
			t.Fatalf("missing expected key %q in %s", key, string(encoded))
		}
	}

	minimal := FormMatch{Opponent: "Chelsea", Venue: "AWAY", GoalsFor: 0, GoalsAgainst: 0, Result: "D"}
	minEncoded, err := json.Marshal(minimal)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(minEncoded), "ht_home_goals") || strings.Contains(string(minEncoded), "ft_home_corners") {
		t.Fatalf("unexpected nil stat fields serialized: %s", string(minEncoded))
	}
}
