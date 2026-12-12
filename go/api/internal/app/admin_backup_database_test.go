package app

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// backupFixture runs the real job control against a disposable database. Only the worker
// is replaced: a script that waits for the test and then reports the chosen result.
type backupFixture struct {
	*testing.T
	runner     *CommandSyncRunner
	reconciler *backupReconciler
	root       string
}

const backupFakeWorker = `#!/bin/sh
action=$6
if [ "$action" = run ]; then
  trap 'exit 1' TERM
  while [ ! -f finish ]; do sleep 0.05; done
  rm finish
fi
cat "$action.json"
grep -q '"status":"FAILED"' "$action.json" && exit 1
exit 0
`

func newBackupFixture(t *testing.T, runner *CommandSyncRunner) *backupFixture {
	t.Helper()
	fixture := &backupFixture{T: t, runner: runner, root: t.TempDir()}
	runner.repoRoot = fixture.root
	fixture.reconciler = &backupReconciler{runner: runner, slow: make(chan struct{}, 1)}
	if err := os.MkdirAll(filepath.Join(fixture.root, ".tools", "bin"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(fixture.root, ".tools", "bin", "uv"), []byte(backupFakeWorker), 0o700); err != nil {
		t.Fatal(err)
	}
	return fixture
}

func (fixture *backupFixture) must(err error) {
	fixture.Helper()
	if err != nil {
		fixture.Fatal(err)
	}
}

func (fixture *backupFixture) answer(action string, result map[string]any) {
	fixture.Helper()
	encoded, err := json.Marshal(result)
	fixture.must(err)
	fixture.must(os.WriteFile(filepath.Join(fixture.root, action+".json"), append(encoded, '\n'), 0o600))
}

func (fixture *backupFixture) job(id string) backupJob {
	fixture.Helper()
	job, err := scanBackupJob(fixture.runner.pool.QueryRow(context.Background(), backupJobSelect+"WHERE job_id = $1", id))
	fixture.must(err)
	return job
}

// settleAndDispatch is one pass of the loop without the slow work beside it.
func (fixture *backupFixture) settleAndDispatch() {
	fixture.Helper()
	fixture.must(errors.Join(fixture.reconciler.settle(context.Background()), fixture.reconciler.dispatch(context.Background())))
}

func (fixture *backupFixture) expect(id, state string) backupJob {
	fixture.Helper()
	job := fixture.job(id)
	if job.State != state {
		fixture.Fatalf("job is %s, want %s (%v)", job.State, state, job.ErrorMessage)
	}
	return job
}

// start dispatches the job and marks it running, as the worker's first write does.
func (fixture *backupFixture) start(id string) {
	fixture.Helper()
	ctx := context.Background()
	_, err := fixture.runner.pool.Exec(ctx, "UPDATE football.backup_jobs SET next_attempt_at = clock_timestamp() WHERE job_id = $1", id)
	fixture.must(err)
	fixture.settleAndDispatch()
	if fixture.job(id).RunID == nil {
		fixture.Fatalf("job did not start: %+v", fixture.job(id).WaitingReason)
	}
	_, err = fixture.runner.pool.Exec(ctx, `UPDATE football.backup_jobs SET state = 'RUNNING', stage = 'UPLOADING',
		overall_progress = 0.4, heartbeat_at = clock_timestamp(), sequence = sequence + 1 WHERE job_id = $1`, id)
	fixture.must(err)
}

// end lets the worker report a result and waits until its run is recorded.
func (fixture *backupFixture) end(id string, result map[string]any) {
	fixture.Helper()
	fixture.answer("run", result)
	fixture.must(os.WriteFile(filepath.Join(fixture.root, "finish"), nil, 0o600))
	fixture.waitForRun(*fixture.job(id).RunID)
	fixture.must(fixture.reconciler.settle(context.Background()))
}

func (fixture *backupFixture) waitForRun(runID string) {
	fixture.Helper()
	deadline := time.Now().Add(20 * time.Second)
	for time.Now().Before(deadline) {
		run, err := fixture.runner.Get(context.Background(), runID)
		fixture.must(err)
		if !SyncRunStatus(run.Status).IsActive() {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	fixture.Fatal("the run did not finish")
}

func (fixture *backupFixture) control(id, action string) {
	fixture.Helper()
	fixture.must(fixture.runner.controlBackup(context.Background(), id, action, "test"))
}

func (fixture *backupFixture) create() string {
	fixture.Helper()
	id, err := newUUID()
	fixture.must(err)
	fixture.must(fixture.runner.createBackup(context.Background(),
		backupRequest{RequestID: id, Confirmed: true, Scope: backupFullRecovery}, "MANUAL", "test"))
	return id
}

func (fixture *backupFixture) view(health string) BackupView {
	fixture.Helper()
	view, err := fixture.runner.BackupView(context.Background())
	fixture.must(err)
	if view.Health != health {
		fixture.Fatalf("health is %s, want %s: %v", view.Health, health, view.Reasons)
	}
	return view
}

func failedBackup(code string, retryable bool) map[string]any {
	return map[string]any{"status": "FAILED", "state": code, "message": "Reason for " + code, "retryable": retryable, "stage": "UPLOADING"}
}

func TestBackupDatabaseContracts(t *testing.T) {
	pool := servingDatabasePool(t)
	runner := NewCommandSyncRunner(context.Background(), pool, t.TempDir(), slog.New(slog.NewTextHandler(io.Discard, nil)))
	ready, err := runner.backupReady(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	fixture := newBackupFixture(t, runner)
	if !ready {
		if view := fixture.view(backupAttention); view.Ready {
			t.Fatal("backups are offered before their migration")
		}
		return
	}
	// The steps build on one another, like the history they leave behind.
	for _, step := range []struct {
		name string
		run  func(*testing.T, *backupFixture)
	}{
		{"pause, resume and recovery finish one job", backupJourney},
		{"failure, retry and cancellation", backupFailureAndCancel},
		{"a claim without a run is released", backupOrphanedClaim},
		{"schedule", backupScheduleContracts},
		{"history and retention", backupHistoryContracts},
	} {
		if !t.Run(step.name, func(t *testing.T) {
			fixture.T = t
			step.run(t, fixture)
		}) {
			return
		}
	}
}

func backupJourney(t *testing.T, fixture *backupFixture) {
	ctx := context.Background()
	if view := fixture.view(backupAttention); view.Latest != nil || !view.ReminderDue {
		t.Fatal("an empty history must ask for a backup")
	}
	id := fixture.create()
	other, _ := newUUID()
	if err := fixture.runner.createBackup(ctx, backupRequest{RequestID: other, Scope: backupFullRecovery}, "MANUAL", "test"); !errors.Is(err, errBackupInProgress) {
		t.Fatalf("a second backup was accepted: %v", err)
	}
	fixture.start(id)
	backupPauseAndResume(t, fixture, id)
	backupRestartAndRetry(t, fixture, id)
	fixture.start(id)
	fixture.end(id, verifiedBackupSummary(backupFullRecovery, time.Now()))
	if job := fixture.expect(id, backupCompleted); job.OverallProgress != 1 || job.ErrorCode != nil {
		t.Fatalf("completed job: %+v", job)
	}
	backupJourneyRecord(t, fixture, id)
}

func backupPauseAndResume(t *testing.T, fixture *backupFixture, id string) {
	ctx := context.Background()
	// Pausing waits for the worker to stop; only then is the job paused.
	fixture.control(id, "pause")
	fixture.expect(id, backupPausing)
	if err := fixture.runner.controlBackup(ctx, id, "pause", "test"); !errors.Is(err, errBackupState) {
		t.Fatal("a second pause was accepted")
	}
	fixture.end(id, failedBackup(backupPaused, false))
	if job := fixture.expect(id, backupPaused); job.PausedAt == nil || job.RunID != nil || job.OverallProgress != 0.4 {
		t.Fatalf("paused job lost its state: %+v", job)
	}
	fixture.control(id, "resume")
	fixture.start(id)
}

func backupRestartAndRetry(t *testing.T, fixture *backupFixture, id string) {
	ctx := context.Background()
	// The API stops while the backup runs. The next process continues the same job.
	runID := *fixture.job(id).RunID
	fixture.runner.Shutdown(ctx)
	fixture.waitForRun(runID)
	fixture.must(fixture.reconciler.settle(ctx))
	if job := fixture.expect(id, backupQueued); job.AttemptKind != "RECOVER" {
		t.Fatalf("interrupted job restarts as %s", job.AttemptKind)
	}
	fixture.start(id)
	fixture.end(id, failedBackup("REPOSITORY_LOCKED", true))
	if job := fixture.expect(id, backupQueued); job.AutomaticRetries != 1 || !job.NextAttemptAt.After(time.Now().Add(30*time.Second)) || job.WaitingReason == nil {
		t.Fatalf("a passing failure was not scheduled again: %+v", job)
	}
}

func backupJourneyRecord(t *testing.T, fixture *backupFixture, id string) {
	detail, err := fixture.runner.backupDetail(context.Background(), id)
	fixture.must(err)
	var attempts []string
	for _, attempt := range detail.Attempts {
		attempts = append(attempts, attempt.Kind+":"+*attempt.Outcome)
	}
	if got := strings.Join(attempts, " "); got != "START:PAUSED RESUME:INTERRUPTED RECOVER:FAILED RETRY:COMPLETED" {
		t.Fatalf("attempt history: %s", got)
	}
	if detail.Verification["globals_restored"] != true || detail.Verification["verified_at"] == nil {
		t.Fatalf("verification facts: %v", detail.Verification)
	}
	if view := fixture.view(backupHealthy); view.Latest == nil || view.Latest.ID != id || view.Stored.Backups != 1 || view.Active != nil {
		t.Fatalf("view after success: %+v", view)
	}
}

func backupFailureAndCancel(t *testing.T, fixture *backupFixture) {
	id := fixture.create()
	fixture.start(id)
	fixture.end(id, failedBackup("CREDENTIALS", false))
	if job := fixture.expect(id, backupFailed); *job.ErrorCode != "CREDENTIALS" || *job.ErrorStage != "UPLOADING" || *job.ErrorMessage != "Reason for CREDENTIALS" {
		t.Fatalf("failure: %+v", job)
	}
	if view := fixture.view(backupFailed); view.Latest == nil || view.Latest.State != backupCompleted {
		t.Fatal("a failure replaced the last good backup")
	}
	fixture.control(id, "retry")
	fixture.start(id)
	fixture.control(id, "cancel")
	fixture.end(id, failedBackup(backupCancelled, false))
	fixture.expect(id, backupCancelling)
	fixture.answer("cleanup", map[string]any{"state": "CLEANED"})
	fixture.must(fixture.reconciler.cleanUp(context.Background()))
	fixture.expect(id, backupCancelled)
	fixture.view(backupHealthy)

	// A backup that finishes before it sees the cancellation is a good backup.
	id = fixture.create()
	fixture.start(id)
	fixture.control(id, "cancel")
	fixture.end(id, verifiedBackupSummary(backupFullRecovery, time.Now()))
	fixture.expect(id, backupCompleted)
	fixture.view(backupHealthy)

	// Nothing to clean up when no worker started.
	id = fixture.create()
	fixture.control(id, "cancel")
	fixture.expect(id, backupCancelled)
}

func backupOrphanedClaim(_ *testing.T, fixture *backupFixture) {
	ctx := context.Background()
	id := fixture.create()
	runID, err := newUUID()
	fixture.must(err)
	fixture.must(fixture.runner.changeBackup(ctx, id, claimBackup(runID)))
	fixture.must(fixture.reconciler.settle(ctx))
	if fixture.job(id).RunID == nil {
		fixture.Fatal("a fresh claim was released")
	}
	_, err = fixture.runner.pool.Exec(ctx, "UPDATE football.backup_attempts SET started_at = started_at - interval '1 hour' WHERE run_id = $1", runID)
	fixture.must(err)
	fixture.must(fixture.reconciler.settle(ctx))
	if fixture.expect(id, backupQueued).RunID != nil {
		fixture.Fatal("an abandoned claim blocks the job")
	}
	fixture.control(id, "cancel")
	fixture.answer("cleanup", failedBackup("DISCONNECTED", false))
	fixture.must(fixture.reconciler.cleanUp(ctx))
	fixture.expect(id, backupCancelled)
}

func backupScheduleContracts(t *testing.T, fixture *backupFixture) {
	ctx := context.Background()
	schedule := BackupSchedule{Enabled: true, Frequency: backupDaily, Time: "02:30", Timezone: "UTC"}
	fixture.must(fixture.runner.saveBackupSchedule(ctx, schedule, "test"))
	fixture.must(fixture.reconciler.startScheduled(ctx))
	if view := fixture.view(backupHealthy); view.Active != nil || view.Schedule.Source != "SETTINGS" || !view.Schedule.NextRunAt.After(time.Now()) {
		t.Fatalf("schedule before its time: %+v", view.Schedule)
	}
	due := func() {
		_, err := fixture.runner.pool.Exec(ctx, "UPDATE football.backup_settings SET next_run_at = clock_timestamp() - interval '1 minute'")
		fixture.must(err)
		fixture.must(fixture.reconciler.startScheduled(ctx))
	}
	fixture.answer("preview", map[string]any{"state": "DISCONNECTED", "message": "Connect the enrolled drive."})
	due()
	due()
	view := fixture.view(backupAttention)
	if view.Active != nil || len(view.Schedule.Skipped) != 1 || view.Schedule.Skipped[0].Detail["reason"] != "Connect the enrolled drive." {
		t.Fatalf("a skipped start was not explained once: %+v", view.Schedule)
	}
	if wait := time.Until(*view.Schedule.NextRunAt); wait <= 0 || wait > backupBlockedRetry {
		t.Fatalf("a skipped start waits %s", wait)
	}
	fixture.answer("preview", map[string]any{"state": "READY", "scope": backupFullRecovery})
	due()
	backupScheduledRun(t, fixture)
}

func backupScheduledRun(t *testing.T, fixture *backupFixture) {
	active := fixture.view(backupAttention).Active
	if active == nil || active.Trigger != "SCHEDULED" {
		t.Fatal("the scheduled backup did not start")
	}
	fixture.start(active.ID)
	fixture.end(active.ID, verifiedBackupSummary(backupFullRecovery, time.Now()))
	fixture.view(backupHealthy)
}

func backupHistoryContracts(t *testing.T, fixture *backupFixture) {
	ctx := context.Background()
	// Seven includes the run from before backup jobs existed.
	for filter, total := range map[string]int{"": 7, "successful": 3, "failed": 0, "in_progress": 0} {
		page, err := fixture.runner.backupHistory(ctx, filter, "", 1)
		fixture.must(err)
		if page.Total != total || len(page.Backups) != total {
			t.Fatalf("filter %q returned %d backups, want %d", filter, page.Total, total)
		}
	}
	latest := fixture.view(backupHealthy).Latest
	page, err := fixture.runner.backupHistory(ctx, "", latest.ID[:13], 1)
	if err != nil || page.Total != 1 {
		t.Fatalf("search: %+v %v", page, err)
	}
	backupRetentionContracts(t, fixture, latest)
	backupVisibility(t, fixture)
}

func backupRetentionContracts(t *testing.T, fixture *backupFixture, latest *BackupRecord) {
	ctx := context.Background()
	fixture.control(latest.ID, "protect")
	if err := fixture.runner.controlBackup(ctx, latest.ID, "protect", "test"); !errors.Is(err, errBackupState) {
		t.Fatal("protecting twice was recorded twice")
	}
	_, err := fixture.runner.pool.Exec(ctx, "UPDATE football.backup_jobs SET repository_id = 'repository'")
	fixture.must(err)
	fixture.must(fixture.runner.saveBackupRetention(ctx, BackupRetention{Enabled: true, KeepLast: 1}, "test"))
	plan, err := fixture.runner.backupRetentionPlan(ctx, BackupRetention{KeepLast: 1})
	if err != nil || len(plan) != 3 || !plan[0].Keep || plan[0].Reason != "PROTECTED" || plan[1].Keep {
		t.Fatalf("retention plan: %+v %v", plan, err)
	}
	detail, err := fixture.runner.backupDetail(ctx, latest.ID)
	if err != nil || detail.RetentionReason == nil || *detail.RetentionReason != "PROTECTED" {
		t.Fatalf("retention reason: %v %v", detail.RetentionReason, err)
	}
}

func backupVisibility(t *testing.T, fixture *backupFixture) {
	ctx := context.Background()
	signature, err := fixture.runner.backupSignature(ctx)
	fixture.must(err)
	fixture.create()
	if changed, err := fixture.runner.backupSignature(ctx); err != nil || changed == signature {
		t.Fatal("a new backup does not update open pages")
	}
	legacy, err := fixture.runner.List(ctx)
	fixture.must(err)
	for _, run := range legacy {
		if run.Type == SyncManualBackup {
			t.Fatal("backup runs leaked into the data sync list")
		}
	}
}
