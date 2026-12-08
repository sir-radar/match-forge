package app

import (
	"context"
	"testing"

	"github.com/jackc/pgx/v5/pgxpool"
)

// A run whose worker died is failed and frees its lanes even though no new run
// asks for them; runs with a live heartbeat are left alone.
func TestSyncLaneClaimsDatabaseReapsOrphanedRuns(t *testing.T) {
	fixture := newLaneClaimsFixture(t)
	ctx := context.Background()
	pool := fixture.runner.pool

	orphan := fixture.mustEnqueue(SyncHistoryBackfill)
	if !fixture.runner.markRunning(ctx, orphan) {
		t.Fatal("history backfill did not start")
	}
	queued := fixture.mustEnqueue(SyncExternalPredictions)
	live := fixture.mustEnqueue(SyncResultRecovery)
	if !fixture.runner.markRunning(ctx, live) {
		t.Fatal("result recovery did not start")
	}
	// The worker of orphan died mid-run and the worker of queued never started:
	// both heartbeats froze past the lease, and orphan's work lease expired.
	mustExec(t, pool, `UPDATE football.product_sync_runs
		SET heartbeat_at = clock_timestamp() - interval '10 minutes'
		WHERE run_id = ANY($1::uuid[])`, []string{orphan, queued})
	mustExec(t, pool, `UPDATE football.work_items
		SET lease_until = clock_timestamp() - interval '8 minutes',
		    heartbeat_at = clock_timestamp() - interval '10 minutes'
		WHERE work_id = $1`, orphan)

	// A manual Soccerway backfill waiting for its lane has no worker or heartbeat.
	waiting := "00000000-0000-4000-8000-000000000910"
	mustExec(t, pool, `INSERT INTO football.product_sync_runs
		(run_id, sync_type, status, parameters, log_path, requested_at)
		VALUES ($1, 'SOCCERWAY_BACKFILL', 'QUEUED', '{"soccerway_manual": true}', 'waiting.log',
		        clock_timestamp() - interval '10 minutes')`, waiting)

	if reaped, err := fixture.runner.ReapStaleSyncRuns(ctx); err != nil || reaped < 2 {
		t.Fatalf("reaped %d runs: %v", reaped, err)
	}
	requireReapedSyncRun(t, pool, orphan)
	requireReapedSyncRun(t, pool, queued)
	if status, _ := readTestSyncRun(t, pool, live); status != "RUNNING" {
		t.Fatalf("live run reaped: %s", status)
	}
	if status, _ := readTestSyncRun(t, pool, waiting); status != "QUEUED" {
		t.Fatalf("waiting manual Soccerway run reaped: %s", status)
	}
	if claims := syncRunLaneClaims(t, pool, live); claims != 1 {
		t.Fatalf("live run holds %d lane claims", claims)
	}

	if reaped, err := fixture.runner.ReapStaleSyncRuns(ctx); err != nil || reaped != 0 {
		t.Fatalf("second sweep reaped %d runs: %v", reaped, err)
	}
	fixture.mustEnqueue(SyncHistoryBackfill)
	fixture.requireConflict(SyncResultRecovery, live)
}

// requireReapedSyncRun checks that a reaped run, its work item and its lane
// claims all ended.
func requireReapedSyncRun(t *testing.T, pool *pgxpool.Pool, id string) {
	t.Helper()
	if status, message := readTestSyncRun(t, pool, id); status != "FAILED" || message != "worker lease expired; safe to retry" {
		t.Fatalf("stale run %s recorded as %s %q", id, status, message)
	}
	var workState string
	err := pool.QueryRow(context.Background(), `SELECT state FROM football.work_items WHERE work_id = $1`, id).Scan(&workState)
	if err != nil || workState != "FAILED" {
		t.Fatalf("stale run %s left work item %s: %v", id, workState, err)
	}
	if claims := syncRunLaneClaims(t, pool, id); claims != 0 {
		t.Fatalf("reaped run %s kept %d lane claims", id, claims)
	}
}

func syncRunLaneClaims(t *testing.T, pool *pgxpool.Pool, id string) int {
	t.Helper()
	return queryInt(t, pool, `SELECT count(*)::int FROM football.product_sync_run_lane_claims WHERE run_id = $1`, id)
}
