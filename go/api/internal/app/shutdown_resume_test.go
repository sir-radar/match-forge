package app

import (
	"context"
	"io"
	"log/slog"

	"testing"
	"time"
)

// An operator's API-Football range interrupted by a deploy restart is queued again
// once by the next API process, keeps its range, and is not queued a second time.
func TestShutdownResumeRequeuesInterruptedOperatorRunDatabase(t *testing.T) {
	pool := servingDatabasePool(t)
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	ctx := context.Background()

	first := NewCommandSyncRunner(ctx, pool, delayedSyncRepository(t, "30"), logger)
	run, err := first.Start(ctx, SyncRequest{Type: SyncMVP, FromDate: "2026-09-03", Date: "2026-09-05", Initiator: "ADMIN"})
	if err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(10 * time.Second)
	for current, _ := first.Get(ctx, run.ID); current.Status != "RUNNING"; current, _ = first.Get(ctx, run.ID) {
		if time.Now().After(deadline) {
			t.Fatalf("run never started: %+v", current)
		}
		time.Sleep(50 * time.Millisecond)
	}
	stop, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	first.Shutdown(stop)
	interrupted, err := first.Get(ctx, run.ID)
	if err != nil || interrupted.Status != "CANCELLED" || interrupted.ErrorMessage == nil ||
		*interrupted.ErrorMessage != errRunInterruptedBySystem.Error() {
		t.Fatalf("interrupted run: %+v %v", interrupted, err)
	}

	second := NewCommandSyncRunner(ctx, pool, delayedSyncRepository(t, "0.05"), logger)
	defer second.Shutdown(context.Background())
	// Another interrupted MVP run may hold the lane first; each pass resumes what the lane allows.
	deadline = time.Now().Add(20 * time.Second)
	for {
		if _, err := second.resumeInterruptedOperatorRuns(ctx); err != nil {
			t.Fatal(err)
		}
		var queued bool
		if err := pool.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM football.product_sync_runs
			WHERE parameters->>'retry_of_run_id' = $1::text)`, run.ID).Scan(&queued); err != nil {
			t.Fatal(err)
		}
		if queued {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("interrupted operator run was never resumed")
		}
		time.Sleep(200 * time.Millisecond)
	}
	var flagged, sameRequest bool
	if err := pool.QueryRow(ctx, `SELECT n.parameters ? 'resumed_after_shutdown',
		n.requested_date IS NOT DISTINCT FROM o.requested_date
		AND n.parameters - 'retry_of_run_id' - 'resumed_after_shutdown' = o.parameters
		FROM football.product_sync_runs n JOIN football.product_sync_runs o ON o.run_id::text = $1::text
		WHERE n.parameters->>'retry_of_run_id' = $1::text`, run.ID,
	).Scan(&flagged, &sameRequest); err != nil {
		t.Fatal(err)
	}
	if !flagged || !sameRequest {
		t.Fatalf("resume request: flagged=%v same=%v", flagged, sameRequest)
	}
	if again, err := second.resumeInterruptedOperatorRuns(ctx); err != nil || again != 0 {
		t.Fatalf("second resume = %d, error = %v", again, err)
	}
}
