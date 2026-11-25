package app

import (
	"context"
	"io"
	"log/slog"
	"testing"
	"time"
)

func TestLiveRecoveryWatchCoalescesGapUntilDatabaseRestores(t *testing.T) {
	start := time.Date(2026, 11, 25, 18, 0, 0, 0, time.UTC)
	watch := liveRecoveryWatch{last: start}
	tests := []struct {
		elapsed time.Duration
		ready   bool
		reason  string
	}{
		{2 * time.Second, true, ""},
		{4 * time.Second, true, ""},
		{time.Hour, false, ""},
		{time.Hour + 2*time.Second, false, ""},
		{time.Hour + 4*time.Second, true, "host_gap"},
		{time.Hour + 6*time.Second, true, ""},
		{time.Hour + 8*time.Second, false, ""},
		{time.Hour + 10*time.Second, true, "database_restored"},
		{time.Hour + 12*time.Second, true, ""},
	}

	for _, test := range tests {
		if reason := watch.observe(start.Add(test.elapsed), test.ready); reason != test.reason {
			t.Fatalf("at %s with ready=%v, reason=%q, want %q", test.elapsed, test.ready, reason, test.reason)
		}
	}
}

func TestLiveRecoveryWakeReusesProviderAndResultSchedules(t *testing.T) {
	requests := make(chan SyncRequest, 8)
	application := NewWithSyncRunner(
		Config{
			OperationalSyncInterval: time.Hour, ResultRecoveryInterval: time.Hour,
			SoccerwayLiveEnabled: true,
		},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, unavailableProductStore{},
		scheduleRunner{requests: requests},
	)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	live := make(chan struct{}, 1)
	results := make(chan struct{}, 1)
	go application.runOperationalSyncSchedule(ctx, live)
	go application.runResultRecoverySchedule(ctx, results)

	for _, cycle := range []string{"startup", "wake"} {
		if cycle == "wake" {
			signalLiveRecovery(live)
			signalLiveRecovery(results)
		}
		seen := map[SyncType]int{}
		for range 2 {
			select {
			case request := <-requests:
				seen[request.Type]++
			case <-time.After(time.Second):
				t.Fatalf("%s submitted %v", cycle, seen)
			}
		}
		if len(seen) != 2 || seen[SyncSoccerwayLive] != 1 || seen[SyncResultRecovery] != 1 {
			t.Fatalf("%s submitted %v, want one Soccerway live and one result recovery request", cycle, seen)
		}
	}
}

func TestLiveRecoverySignalsCoalesceWhileScheduleIsBusy(t *testing.T) {
	wake := make(chan struct{}, 1)
	signalLiveRecovery(wake)
	signalLiveRecovery(wake)
	if len(wake) != 1 {
		t.Fatalf("queued %d recovery signals, want one", len(wake))
	}
}
