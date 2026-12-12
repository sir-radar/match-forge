package app

import (
	"context"
	"errors"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestDatabaseSoccerwayQueueKeepsIndependentWorkExecutable(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := t.Context()
	runner := soccerwayTestRunner(t, pool)
	// Legacy automatic backfill still running before deployment is safely cancelled
	// on dispatch so queued manual backfills never wait behind automatic runs.
	background := insertTestSyncRun(t, pool, string(SyncSoccerwayBackfill), "RUNNING", "")
	t.Cleanup(func() { runner.cancelled(background) })
	request := SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, FromDate: "2020-08-01", Date: "2024-02-29"}

	first := submitConcurrentSoccerwayRequests(t, runner, request)
	t.Cleanup(func() { runner.cancelled(first.ID) })
	second, err := runner.Start(ctx, SyncRequest{Type: SyncSoccerwayBackfill, SoccerwayManual: true, FullHistory: true})
	if err != nil || second.QueuePosition == nil || *second.QueuePosition != 2 {
		t.Fatalf("second submission = %+v, %v", second, err)
	}
	t.Cleanup(func() { runner.cancelled(second.ID) })
	requireIndependentSoccerwayRuns(t, runner, background)

	// Automatic backfill cannot be started or retried under the manual-only policy.
	if _, err := runner.Start(ctx, SyncRequest{Type: SyncSoccerwayBackfill, FullHistory: true}); !errors.Is(err, errSoccerwayBackfillManualOnly) {
		t.Fatalf("automatic backfill start = %v, want manual-only refusal", err)
	}
	restarted := restartAfterSoccerwayCheckpoint(t, runner, background, first)
	if _, err := restarted.Retry(ctx, background); !errors.Is(err, errSoccerwayBackfillManualOnly) {
		t.Fatalf("retry of cancelled automatic backfill = %v, want manual-only refusal", err)
	}
	if err := restarted.dispatchSoccerwayManual(ctx, SyncSoccerwayBackfill); err != nil {
		t.Fatal(err)
	}
	waitForSoccerwayTestRun(t, restarted, second.ID)
}

func TestDatabaseSoccerwaySharedCooldownDefersBothLanes(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := t.Context()
	runner := soccerwayTestRunner(t, pool)
	mustExec(t, pool, `INSERT INTO football.provider_request_budgets(provider_code,window_date,deferred_until)
        VALUES ('soccerway',current_date,clock_timestamp()+interval '10 minutes')`)
	t.Cleanup(func() {
		mustExec(t, pool, `DELETE FROM football.provider_request_budgets WHERE provider_code='soccerway'`)
	})
	requireSoccerwayCooldownDefers(t, runner)
	manual, err := runner.Start(ctx, SyncRequest{Type: SyncSoccerwayLive, SoccerwayManual: true})
	if err != nil {
		t.Fatal(err)
	}
	if err := runner.dispatchSoccerwayManual(ctx, SyncSoccerwayLive); err != nil {
		t.Fatal(err)
	}
	queued, err := runner.Get(ctx, manual.ID)
	if err != nil || queued.QueuePosition == nil || *queued.QueuePosition != 1 {
		t.Fatalf("manual live request did not stay queued: %+v, %v", queued, err)
	}
	mustExec(t, pool, `UPDATE football.provider_request_budgets SET deferred_until=clock_timestamp()
        WHERE provider_code='soccerway'`)
	if err := runner.dispatchSoccerwayManual(ctx, SyncSoccerwayLive); err != nil {
		t.Fatal(err)
	}
	waitForSoccerwayTestRun(t, runner, manual.ID)
}

// The fixture schedule must not read the listings Full Sync is reading itself, and
// starts again once that step ends although Full Sync goes on.
func TestDatabaseSoccerwayFixtureScheduleWaitsForFullSync(t *testing.T) {
	pool := servingDatabasePool(t)
	runner := soccerwayTestRunner(t, pool)
	fullSync := insertTestSyncRun(t, pool, string(SyncAllData), "RUNNING", "")
	t.Cleanup(func() { runner.cancelled(fullSync) })
	setStep := func(status string) {
		mustExec(t, pool, `UPDATE football.product_sync_runs SET summary=jsonb_build_object('pipeline',
			jsonb_build_object('stages',jsonb_build_array(
				jsonb_build_object('steps',jsonb_build_array(jsonb_build_object('name','mvp','status','SUCCEEDED'))),
				jsonb_build_object('steps',jsonb_build_array(jsonb_build_object('name','soccerway','status',$2::text))))))
			WHERE run_id=$1`, fullSync, status)
	}
	allowed := func(kind SyncType) error {
		tx, err := pool.Begin(t.Context())
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = tx.Rollback(t.Context()) }()
		return allowSoccerwaySchedule(t.Context(), tx, kind)
	}
	setStep("RUNNING")
	if err := allowed(SyncSoccerwayFixtures); !errors.Is(err, errSyncAlreadyRunning) {
		t.Fatalf("fixture schedule during Full Sync's Soccerway step = %v", err)
	}
	if err := allowed(SyncSoccerwayLive); err != nil {
		t.Fatalf("live schedule must not wait for Full Sync: %v", err)
	}
	setStep("SUCCEEDED")
	if err := allowed(SyncSoccerwayFixtures); err != nil {
		t.Fatalf("fixture schedule after the Soccerway step = %v", err)
	}
}

// requireSoccerwayCooldownDefers: both lanes queue while the provider cools down;
// automatic live waits for cooldown while automatic backfill is always refused.
func requireSoccerwayCooldownDefers(t *testing.T, runner *CommandSyncRunner) {
	t.Helper()
	ctx := t.Context()
	eligibility, err := runner.Eligibility(ctx)
	if err != nil {
		t.Fatal(err)
	}
	for _, kind := range []SyncType{SyncSoccerwayLive, SyncSoccerwayBackfill} {
		if operation := eligibility.Operations[kind]; !operation.Queues || !strings.Contains(operation.Reason, "deferred") {
			t.Fatalf("%s eligibility = %+v", kind, operation)
		}
	}
	if _, err := runner.Start(ctx, SyncRequest{Type: SyncSoccerwayLive}); !errors.Is(err, errSyncAlreadyRunning) {
		t.Fatalf("SOCCERWAY_LIVE started during provider cooldown: %v", err)
	}
	if _, err := runner.Start(ctx, SyncRequest{Type: SyncSoccerwayBackfill}); !errors.Is(err, errSoccerwayBackfillManualOnly) {
		t.Fatalf("automatic SOCCERWAY_BACKFILL = %v, want manual-only refusal", err)
	}
}

func soccerwayTestRunner(t *testing.T, pool *pgxpool.Pool) *CommandSyncRunner {
	t.Helper()
	root := t.TempDir()
	if err := os.MkdirAll(filepath.Join(root, ".tools", "bin"), 0o755); err != nil {
		t.Fatal(err)
	}
	// Use the real runner, claims and scheduler with a deterministic stand-in
	// for provider acquisition. Arguments are retained so the test proves scope.
	if err := os.WriteFile(filepath.Join(root, ".tools", "bin", "uv"),
		[]byte("#!/bin/sh\nprintf '%s\\n' \"$*\"\nprintf '%s\\n' '{}'\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	return NewCommandSyncRunner(t.Context(), pool, root, slog.New(slog.DiscardHandler))
}

func requireIndependentSoccerwayRuns(t *testing.T, runner *CommandSyncRunner, background string) {
	t.Helper()
	ctx := t.Context()
	eligibility, err := runner.Eligibility(ctx)
	if err != nil {
		t.Fatal(err)
	}
	backfill := eligibility.Operations[SyncSoccerwayBackfill]
	if !backfill.Eligible || !backfill.Queues || len(backfill.Conflicts) != 1 || backfill.Conflicts[0].RunID != background {
		t.Fatalf("backfill eligibility = %+v", backfill)
	}
	unrelated := []SyncType{SyncFotMob, SyncPitchAPI, SyncSoccerwayLive, SyncResultRecovery,
		SyncForecastRefresh, SyncExternalPredictions, SyncExternalSettlement}
	for _, kind := range unrelated {
		if got := eligibility.Operations[kind]; !got.Eligible || len(got.Conflicts) > 0 {
			t.Fatalf("%s blocked by Soccerway backfill: %+v", kind, got)
		}
		run, startErr := runner.Start(ctx, SyncRequest{Type: kind})
		if startErr != nil {
			t.Fatalf("%s start: %v", kind, startErr)
		}
		waitForSoccerwayTestRun(t, runner, run.ID)
	}
}

func requireSoccerwayCooldownHoldsManualRun(t *testing.T, runner *CommandSyncRunner, first SyncRun) {
	t.Helper()
	ctx, pool := t.Context(), runner.pool
	// A recent HTTP 429 stop holds dispatch until its cooldown window expires.
	throttled := insertTestSyncRun(t, pool, string(SyncSoccerwayBackfill), "RUNNING", "")
	t.Cleanup(func() { runner.cancelled(throttled) })
	mustExec(t, pool, `UPDATE football.product_sync_runs
		SET status='FAILED',
		    requested_at=clock_timestamp()-interval '2 minutes',
		    started_at=clock_timestamp()-interval '1 minute',
		    finished_at=clock_timestamp(),
		    error_message='rate limited',
		    summary='{"ended":"SOCCERWAY_HTTP_429","pacing":{"spacing_seconds":60}}'
		WHERE run_id=$1`, throttled)
	if err := runner.dispatchSoccerwayManual(ctx, SyncSoccerwayBackfill); err != nil {
		t.Fatal(err)
	}
	waiting, err := runner.Get(ctx, first.ID)
	if err != nil || waiting.QueuePosition == nil || *waiting.QueuePosition != 1 {
		t.Fatalf("HTTP 429 cooldown must keep the request queued: %+v, %v", waiting, err)
	}
	mustExec(t, pool, `UPDATE football.product_sync_runs
		SET requested_at=clock_timestamp()-interval '20 minutes',
		    started_at=clock_timestamp()-interval '19 minutes',
		    finished_at=clock_timestamp()-interval '15 minutes' WHERE run_id=$1`, throttled)
}

func restartAfterSoccerwayCheckpoint(t *testing.T, runner *CommandSyncRunner, background string, first SyncRun) *CommandSyncRunner {
	t.Helper()
	ctx, pool := t.Context(), runner.pool
	cancelled, err := runner.cancelAutomaticSoccerwayBackfills(ctx)
	if err != nil || cancelled != 1 {
		t.Fatalf("cancel automatic backfills = %d, %v", cancelled, err)
	}
	if got, _ := runner.Get(ctx, background); got.Status != "CANCELLED" {
		t.Fatalf("legacy automatic backfill status = %s, want CANCELLED", got.Status)
	}
	requireSoccerwayCooldownHoldsManualRun(t, runner, first)
	// A process died after reserving the job and before marking it RUNNING.
	mustExec(t, pool, `UPDATE football.product_sync_runs
		SET worker_id=run_id::text, heartbeat_at=clock_timestamp()-interval '3 minutes'
		WHERE run_id=$1`, first.ID)
	restarted := NewCommandSyncRunner(ctx, pool, runner.repoRoot, slog.New(slog.DiscardHandler))
	if err := restarted.dispatchSoccerwayManual(ctx, SyncSoccerwayBackfill); err != nil {
		t.Fatal(err)
	}
	finished := waitForSoccerwayTestRun(t, restarted, first.ID)
	log, err := os.ReadFile(filepath.Join(runner.repoRoot, *finished.LogPath))
	if err != nil || !strings.Contains(string(log), "--date 2024-02-29 --from-date 2020-08-01 --manual") {
		t.Fatalf("recovered run did not execute its original scope: %q, %v", log, err)
	}
	return restarted
}

func submitConcurrentSoccerwayRequests(t *testing.T, runner *CommandSyncRunner, request SyncRequest) SyncRun {
	t.Helper()
	type response struct {
		run SyncRun
		err error
	}
	replies := make(chan response, 2)
	start := make(chan struct{})
	for range 2 {
		go func() {
			<-start
			run, err := runner.Start(t.Context(), request)
			replies <- response{run, err}
		}()
	}
	close(start)
	first, duplicate := <-replies, <-replies
	if first.err != nil || first.run.Status != "QUEUED" || first.run.QueuePosition == nil || *first.run.QueuePosition != 1 {
		t.Fatalf("manual submission = %+v, %v", first.run, first.err)
	}
	if duplicate.err != nil || duplicate.run.ID != first.run.ID {
		t.Fatalf("duplicate joined %s, %v, want %s", duplicate.run.ID, duplicate.err, first.run.ID)
	}
	return first.run
}

func waitForSoccerwayTestRun(t *testing.T, runner *CommandSyncRunner, id string) SyncRun {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	ticker := time.NewTicker(10 * time.Millisecond)
	defer ticker.Stop()
	for {
		run, err := runner.Get(ctx, id)
		if err != nil {
			t.Fatal(err)
		}
		switch run.Status {
		case "SUCCEEDED":
			return run
		case "FAILED", "CANCELLED":
			t.Fatalf("unexpected terminal status: %+v", run)
		}
		select {
		case <-ticker.C:
		case <-ctx.Done():
			t.Fatalf("run %s did not finish: %s", id, run.Status)
		}
	}
}
