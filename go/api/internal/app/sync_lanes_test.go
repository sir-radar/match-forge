package app

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"slices"
	"strings"
	"sync"
	"testing"
)

func TestSyncConflictNamesTheBlockingRun(t *testing.T) {
	err := error(syncConflictError{ActiveRun: SyncRun{Type: SyncHistoryBackfill, Status: "RUNNING"}})
	if !errors.Is(err, errSyncAlreadyRunning) || !strings.Contains(err.Error(), "HISTORY_BACKFILL is running") {
		t.Fatalf("conflict message = %q", err)
	}
	if (syncConflictError{}).Error() != errSyncAlreadyRunning.Error() {
		t.Fatal("conflict without a known run changed the base message")
	}
}

type laneClaimsFixture struct {
	t       *testing.T
	runner  *CommandSyncRunner
	started []string
}

func newLaneClaimsFixture(t *testing.T) *laneClaimsFixture {
	t.Helper()
	pool := servingDatabasePool(t)
	var ready bool
	if err := pool.QueryRow(context.Background(), "SELECT EXISTS(SELECT 1 FROM public.goose_db_version WHERE version_id=202611150300 AND is_applied)").Scan(&ready); err != nil {
		t.Fatal(err)
	}
	if !ready {
		t.Skip("sync lane claim migration is not applied")
	}
	fixture := &laneClaimsFixture{t: t, runner: &CommandSyncRunner{ctx: context.Background(), pool: pool, logger: slog.New(slog.NewTextHandler(io.Discard, nil))}}
	t.Cleanup(func() {
		for _, id := range fixture.started {
			_, _ = pool.Exec(context.Background(), `UPDATE football.product_sync_runs
				SET status='CANCELLED', finished_at=clock_timestamp(), error_message='test cleanup'
				WHERE run_id=$1 AND status IN ('QUEUED','RUNNING')`, id)
		}
	})
	return fixture
}

func (fixture *laneClaimsFixture) enqueue(syncType SyncType) (string, error) {
	return fixture.enqueueRequest(SyncRequest{Type: syncType})
}

func (fixture *laneClaimsFixture) enqueueRequest(request SyncRequest) (string, error) {
	id, err := newUUID()
	if err != nil {
		fixture.t.Fatal(err)
	}
	params, err := json.Marshal(syncParameters(request))
	if err != nil {
		fixture.t.Fatal(err)
	}
	err = fixture.runner.enqueueOrExplain(context.Background(), request, id, "/private/example.log", nil, params)
	if err == nil {
		fixture.started = append(fixture.started, id)
	}
	return id, err
}

func (fixture *laneClaimsFixture) mustEnqueue(syncType SyncType) string {
	fixture.t.Helper()
	id, err := fixture.enqueue(syncType)
	if err != nil {
		fixture.t.Fatalf("%s blocked: %v", syncType, err)
	}
	return id
}

func (fixture *laneClaimsFixture) requireConflict(syncType SyncType, blocking string) {
	fixture.t.Helper()
	var conflict syncConflictError
	if _, err := fixture.enqueue(syncType); !errors.As(err, &conflict) || conflict.ActiveRun.ID != blocking {
		fixture.t.Fatalf("%s conflict = %v, want blocking run %s", syncType, err, blocking)
	}
}

func (fixture *laneClaimsFixture) finish(id string) {
	fixture.t.Helper()
	if _, err := fixture.runner.pool.Exec(context.Background(), `UPDATE football.product_sync_runs
		SET status='FAILED', finished_at=clock_timestamp(), error_message='test' WHERE run_id=$1`, id); err != nil {
		fixture.t.Fatal(err)
	}
}

// Syncs on different data run together; syncs that share a lane still exclude
// each other and the conflict names the run holding the lane.
func TestSyncLaneClaimsDatabase(t *testing.T) {
	fixture := newLaneClaimsFixture(t)
	history := fixture.mustEnqueue(SyncHistoryBackfill)
	for _, syncType := range []SyncType{SyncResultRecovery, SyncExternalPredictions, SyncFotMob} {
		fixture.mustEnqueue(syncType)
	}
	fixture.requireConflict(SyncMVP, history)
	forecasts := fixture.mustEnqueue(SyncForecastRefresh)
	fixture.finish(history)
	fixture.requireConflict(SyncMVP, forecasts)
	fixture.finish(forecasts)
	fixture.mustEnqueue(SyncMVP)
	var claims int
	if err := fixture.runner.pool.QueryRow(context.Background(), `SELECT count(*) FROM football.product_sync_run_lane_claims
		WHERE run_id = ANY($1::uuid[])`, []string{history, forecasts}).Scan(&claims); err != nil || claims != 0 {
		t.Fatalf("finished runs kept %d lane claims: %v", claims, err)
	}
}

func TestSyncLaneClaimsDatabaseExternalSources(t *testing.T) {
	fixture := newLaneClaimsFixture(t)
	ctx := context.Background()
	bulk := fixture.mustEnqueue(SyncExternalPredictions)
	if !fixture.runner.markRunning(ctx, bulk) {
		t.Fatal("bulk collection did not start")
	}
	fixture.requireConflict(SyncExternalSettlement, bulk)

	results := raceExternalSourceClaims(ctx, fixture.runner)
	var winners []string
	var blocked string
	for result := range results {
		if result.err == nil {
			fixture.started = append(fixture.started, result.id)
			winners = append(winners, result.id)
			continue
		}
		var conflict syncConflictError
		if !errors.As(result.err, &conflict) || conflict.ActiveRun.Parameters["source"] != "example_a" {
			t.Errorf("wrong source conflict: %v", result.err)
			continue
		}
		blocked = conflict.ActiveRun.ID
	}
	if len(winners) != 2 || !slices.Contains(winners, blocked) {
		t.Fatalf("wanted one winner per source and one same-source conflict: winners=%v blocker=%s", winners, blocked)
	}
	fixture.finish(bulk)
	fixture.mustEnqueue(SyncExternalSettlement)
	if !fixture.runner.markRunning(ctx, blocked) {
		t.Fatal("source could not start alongside settlement")
	}
}

type sourceClaimAttempt struct {
	id  string
	err error
}

func raceExternalSourceClaims(ctx context.Context, runner *CommandSyncRunner) <-chan sourceClaimAttempt {
	start := make(chan struct{})
	results := make(chan sourceClaimAttempt, 3)
	var workers sync.WaitGroup
	for _, code := range []string{"example_a", "example_a", "example_b"} {
		workers.Go(func() {
			<-start
			req := SyncRequest{Type: SyncExternalPredictions, ExternalSource: code, ExternalOperation: "qualify"}
			params, _ := json.Marshal(syncParameters(req))
			id, err := newUUID()
			if err == nil {
				err = runner.enqueueOrExplain(ctx, req, id, "/private/example.log", nil, params)
			}
			results <- sourceClaimAttempt{id: id, err: err}
		})
	}
	close(start)
	workers.Wait()
	close(results)
	return results
}
