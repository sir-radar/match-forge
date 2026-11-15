package app

import (
	"context"
	"io"
	"log/slog"
	"testing"

	"github.com/jackc/pgx/v5/pgxpool"
)

// An interruption is recorded only while the worker still owns the run; it
// never overwrites a lease sweep, an operator stop or a successor.
func TestDatabaseSyncRunInterruptionRespectsOwnership(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	runner := NewCommandSyncRunner(ctx, pool, t.TempDir(), slog.New(slog.NewTextHandler(io.Discard, nil)))
	insert := func(syncType, status, worker string) string {
		return insertTestSyncRun(t, pool, syncType, status, worker)
	}
	read := func(id string) (string, string) { return readTestSyncRun(t, pool, id) }

	owned := insert("FOTMOB_SYNC", "RUNNING", "")
	runner.interrupted(owned, errRunInterruptedBySystem)
	if status, message := read(owned); status != "CANCELLED" || message != errRunInterruptedBySystem.Error() {
		t.Fatalf("shutdown recorded as %s %q", status, message)
	}

	lost := insert("FOTMOB_SYNC", "RUNNING", "")
	runner.interrupted(lost, errRunLeaseLost)
	if status, message := read(lost); status != "FAILED" || message != errRunLeaseLost.Error() {
		t.Fatalf("lease loss recorded as %s %q", status, message)
	}

	foreign := insert("PITCHAPI_SYNC", "RUNNING", "another-worker")
	runner.interrupted(foreign, errRunLeaseLost)
	if status, _ := read(foreign); status != "RUNNING" {
		t.Fatalf("interruption overwrote a run this worker does not own: %s", status)
	}

	stopped := insert("FOTMOB_SYNC", "RUNNING", "")
	runner.cancelled(stopped)
	runner.interrupted(stopped, errRunInterruptedBySystem)
	if status, message := read(stopped); status != "CANCELLED" || message != errRunStoppedByOperator.Error() {
		t.Fatalf("operator stop replaced by %s %q", status, message)
	}
}

func insertTestSyncRun(t *testing.T, pool *pgxpool.Pool, syncType, status, worker string) string {
	t.Helper()
	id, err := newUUID()
	if err != nil {
		t.Fatal(err)
	}
	if worker == "" {
		worker = id
	}
	mustExec(t, pool, `INSERT INTO football.product_sync_runs
		(run_id,sync_type,status,parameters,log_path,worker_id,heartbeat_at,started_at)
		VALUES ($1,$2,$3,'{}'::jsonb,'x.log',$4,clock_timestamp(),clock_timestamp())`,
		id, syncType, status, worker)
	return id
}

func readTestSyncRun(t *testing.T, pool *pgxpool.Pool, id string) (string, string) {
	t.Helper()
	var status, message string
	if err := pool.QueryRow(context.Background(), `SELECT status,coalesce(error_message,'') FROM football.product_sync_runs WHERE run_id=$1`, id).Scan(&status, &message); err != nil {
		t.Fatal(err)
	}
	return status, message
}
