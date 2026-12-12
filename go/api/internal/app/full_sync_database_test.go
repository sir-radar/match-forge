package app

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func setFullSyncStep(t *testing.T, pool *pgxpool.Pool, run, provider, status string) {
	t.Helper()
	mustExec(t, pool, `UPDATE football.product_sync_runs SET summary=jsonb_build_object('pipeline',
		jsonb_build_object('stages',jsonb_build_array(
			jsonb_build_object('steps',jsonb_build_array(jsonb_build_object('name','mvp','status','SUCCEEDED'))),
			jsonb_build_object('steps',jsonb_build_array(jsonb_build_object('name',$2::text,'status',$3::text))))))
		WHERE run_id=$1`, run, provider, status)
}

// A fixture schedule must not read the listings Full Sync is reading itself, and
// starts again once that step ends although Full Sync goes on.
func TestDatabaseFixtureSchedulesWaitForFullSync(t *testing.T) {
	pool := servingDatabasePool(t)
	runner := soccerwayTestRunner(t, pool)
	fullSync := insertTestSyncRun(t, pool, string(SyncAllData), "RUNNING", "")
	t.Cleanup(func() { runner.cancelled(fullSync) })
	// Started for real: the guard only counts on the path the schedules take.
	for kind, step := range fullSyncReads {
		setFullSyncStep(t, pool, fullSync, step, "RUNNING")
		if _, err := runner.Start(t.Context(), SyncRequest{Type: kind}); !errors.Is(err, errSyncAlreadyRunning) {
			t.Fatalf("%s during its Full Sync step = %v", kind, err)
		}
		setFullSyncStep(t, pool, fullSync, step, "SUCCEEDED")
		run, err := runner.Start(t.Context(), SyncRequest{Type: kind})
		if err != nil {
			t.Fatalf("%s after its Full Sync step = %v", kind, err)
		}
		waitForSyncRun(t, runner, run.ID)
	}
	setFullSyncStep(t, pool, fullSync, "soccerway", "RUNNING")
	run, err := runner.Start(t.Context(), SyncRequest{Type: SyncSoccerwayLive})
	if err != nil {
		t.Fatalf("live schedule must not wait for Full Sync: %v", err)
	}
	waitForSyncRun(t, runner, run.ID)
}

func waitForSyncRun(t *testing.T, runner *CommandSyncRunner, id string) {
	t.Helper()
	eventually(t, 20*time.Second, func() bool {
		run, err := runner.Get(t.Context(), id)
		return err == nil && run.Status != "QUEUED" && run.Status != "RUNNING"
	})
}

// A Full Sync whose worker died is offered for resume; any other failure is not.
func TestDatabaseCrashedFullSyncIsResumed(t *testing.T) {
	pool := servingDatabasePool(t)
	offered := func(message string) bool {
		run := insertTestSyncRun(t, pool, string(SyncAllData), "RUNNING", "")
		mustExec(t, pool, `UPDATE football.product_sync_runs SET status='FAILED',
			finished_at=clock_timestamp(),error_message=$2 WHERE run_id=$1`, run, message)
		t.Cleanup(func() {
			mustExec(t, pool, `DELETE FROM football.product_sync_runs WHERE run_id=$1`, run)
		})
		var found bool
		if err := pool.QueryRow(context.Background(), `SELECT EXISTS (SELECT 1 FROM (`+interruptedOperatorRuns+`) due WHERE run_id=$5)`,
			errRunInterruptedBySystem.Error(), shutdownResumeWindow, shutdownResumeTypes, shutdownResumesPerType, run).Scan(&found); err != nil {
			t.Fatal(err)
		}
		return found
	}
	if !offered("worker lease expired; safe to retry") || !offered(errRunLeaseLost.Error()) {
		t.Fatal("a Full Sync that lost its worker must be resumed")
	}
	if offered("one or more data synchronization operations failed; see the run summary for details") {
		t.Fatal("a Full Sync with failed providers is retried by the operator, not resumed")
	}
}

// Repeated refusals that hold a provider's schedule hold its Full Sync step too.
func TestDatabaseFullSyncReceivesProviderHolds(t *testing.T) {
	pool := servingDatabasePool(t)
	runner := soccerwayTestRunner(t, pool)
	for range accessDeniedThreshold {
		run := insertTestSyncRun(t, pool, string(SyncPitchAPI), "RUNNING", "")
		mustExec(t, pool, `UPDATE football.product_sync_runs SET status='FAILED',
			finished_at=clock_timestamp(),error_message='exit status 1: error: PitchAPI HTTP 403' WHERE run_id=$1`, run)
		t.Cleanup(func() {
			mustExec(t, pool, `DELETE FROM football.product_sync_runs WHERE run_id=$1`, run)
		})
	}
	environment := strings.Join(runner.fullSyncEnvironment(t.Context()), " ")
	if !strings.Contains(environment, `"pitchapi":"`+time.Now().UTC().Format("2006")) || strings.Contains(environment, "fotmob") {
		t.Fatalf("holds = %s", environment)
	}
}
