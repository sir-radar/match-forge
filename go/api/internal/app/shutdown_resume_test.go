package app

import (
	"context"
	"io"
	"log/slog"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// An operator's API-Football range interrupted by a deploy restart is queued again
// by the next API process, keeps its request, and is not queued a second time.
func TestShutdownResumeRequeuesInterruptedOperatorRunDatabase(t *testing.T) {
	pool := servingDatabasePool(t)
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	ctx := context.Background()

	run := interruptOperatorRun(t, NewCommandSyncRunner(ctx, pool, delayedSyncRepository(t, "30"), logger))

	second := NewCommandSyncRunner(ctx, pool, delayedSyncRepository(t, "0.05"), logger)
	defer second.Shutdown(context.Background())
	// Another interrupted MVP run may hold the lane first; each pass resumes what the lane allows.
	eventually(t, 20*time.Second, func() bool {
		if _, err := second.resumeInterruptedOperatorRuns(ctx); err != nil {
			t.Fatal(err)
		}
		return resumeIsFaithful(t, pool, run.ID)
	})
	if again, err := second.resumeInterruptedOperatorRuns(ctx); err != nil || again != 0 {
		t.Fatalf("second resume = %d, error = %v", again, err)
	}
}

// interruptOperatorRun starts an operator run and stops its API process mid-run.
func interruptOperatorRun(t *testing.T, runner *CommandSyncRunner) SyncRun {
	t.Helper()
	ctx := context.Background()
	run, err := runner.Start(ctx, SyncRequest{Type: SyncMVP, FromDate: "2026-09-03", Date: "2026-09-05", Initiator: "ADMIN"})
	if err != nil {
		t.Fatal(err)
	}
	eventually(t, 10*time.Second, func() bool {
		current, err := runner.Get(ctx, run.ID)
		return err == nil && current.Status == "RUNNING"
	})
	stop, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	runner.Shutdown(stop)
	interrupted, err := runner.Get(ctx, run.ID)
	if err != nil || interrupted.ErrorMessage == nil || *interrupted.ErrorMessage != errRunInterruptedBySystem.Error() {
		t.Fatalf("interrupted run: %+v %v", interrupted, err)
	}
	return interrupted
}

// resumeIsFaithful reports whether a resume of id exists and repeats its request.
func resumeIsFaithful(t *testing.T, pool *pgxpool.Pool, id string) bool {
	t.Helper()
	var resumes, faithful int
	err := pool.QueryRow(context.Background(), `SELECT count(*), count(*) FILTER (WHERE
		n.parameters ? 'resumed_after_shutdown'
		AND n.requested_date IS NOT DISTINCT FROM o.requested_date
		AND n.parameters - 'retry_of_run_id' - 'resumed_after_shutdown' = o.parameters)
		FROM football.product_sync_runs n JOIN football.product_sync_runs o ON o.run_id::text = $1::text
		WHERE n.parameters->>'retry_of_run_id' = $1::text`, id).Scan(&resumes, &faithful)
	if err != nil || resumes > 1 || faithful != resumes {
		t.Fatalf("resumes of %s: %d, faithful %d, error %v", id, resumes, faithful, err)
	}
	return resumes == 1
}

func eventually(t *testing.T, limit time.Duration, done func() bool) {
	t.Helper()
	deadline := time.Now().Add(limit)
	for !done() {
		if time.Now().After(deadline) {
			t.Fatal("condition not reached")
		}
		time.Sleep(100 * time.Millisecond)
	}
}
