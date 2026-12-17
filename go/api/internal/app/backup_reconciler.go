package app

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"time"

	"football-forecasting/go/api/internal/storage"

	"github.com/jackc/pgx/v5"
)

const (
	backupReconcileInterval = 10 * time.Second
	backupLaneRetry         = 10 * time.Second
	backupBlockedRetry      = time.Hour
	backupCheckInterval     = time.Hour
	backupCleanupTimeout    = 30 * time.Minute
)

// backupReconciler moves backup jobs forward: it records how each run ended, starts the
// next attempt, cleans up after a cancellation and starts scheduled backups. Everything
// it decides from is in the database, so a restarted API continues where the last one
// stopped. Each change is made under the job's row lock, which makes it safe to repeat.
type backupReconciler struct {
	runner *CommandSyncRunner
	// The storage policy's interval applies until an administrator saves a schedule.
	policyInterval time.Duration
	slow           chan struct{}
	blockedUntil   time.Time
	lastCheck      time.Time
}

func (runner *CommandSyncRunner) wakeBackups() {
	if runner.backupWake != nil {
		signalLiveRecovery(runner.backupWake)
	}
}

func (application *App) runBackupReconciler(ctx context.Context) {
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok {
		return
	}
	reconciler := &backupReconciler{runner: runner, slow: make(chan struct{}, 1), policyInterval: backupPolicyInterval()}
	ticker := time.NewTicker(backupReconcileInterval)
	defer ticker.Stop()
	for {
		if err := reconciler.reconcile(ctx); err != nil && ctx.Err() == nil {
			application.logger.Warn("backup reconciliation incomplete", "error", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		case <-runner.backupWake:
		}
	}
}

func backupPolicyInterval() time.Duration {
	path := os.Getenv("MATCHFORGE_STORAGE_POLICY")
	if path == "" {
		return 0
	}
	policy, err := storage.LoadPolicy(path)
	if err != nil {
		return 0 // runStorageSchedule reports an invalid policy.
	}
	return time.Duration(policy.BackupIntervalSeconds) * time.Second
}

func (runner *CommandSyncRunner) backupReady(ctx context.Context) (bool, error) {
	var ready bool
	err := runner.pool.QueryRow(ctx, gooseMigrationAppliedProbe(backupJobsMigration)).Scan(&ready)
	return ready, err
}

func (reconciler *backupReconciler) reconcile(ctx context.Context) error {
	if ready, err := reconciler.runner.backupReady(ctx); err != nil || !ready {
		return err
	}
	return errors.Join(
		reconciler.settle(ctx), reconciler.expireCheckpoints(ctx), reconciler.dispatch(ctx),
		reconciler.startSlowWork(ctx),
	)
}

// backupRunResult is how a job's current run ended.
type backupRunResult struct {
	status  string
	message string
	summary map[string]any
}

func (result backupRunResult) code() string {
	if code, _ := result.summary["state"].(string); code != "" {
		return code
	}
	if backupInterruptions[result.message] {
		return "INTERRUPTED"
	}
	if result.message == errRunStoppedByOperator.Error() {
		return backupPaused // Stopped from Data Sync: nothing is lost, the job can be resumed.
	}
	return "WORKER_FAILED"
}

// settle records every finished run on its job. A claim whose run was never created, left
// by an API that stopped in between, ends after the run lease.
func (reconciler *backupReconciler) settle(ctx context.Context) error {
	rows, err := reconciler.runner.pool.Query(ctx, `
		SELECT j.job_id::text, coalesce(r.status, 'CANCELLED'), coalesce(r.error_message, $1), coalesce(r.summary, '{}')
		FROM football.backup_jobs j LEFT JOIN football.product_sync_runs r ON r.run_id = j.current_run_id
		JOIN football.backup_attempts a ON a.run_id = j.current_run_id
		WHERE r.status IN ('SUCCEEDED', 'FAILED', 'CANCELLED')
		   OR (r.run_id IS NULL AND a.started_at < clock_timestamp() - interval '2 minutes')`,
		errRunInterruptedBySystem.Error())
	if err != nil {
		return err
	}
	type ended struct {
		id     string
		result backupRunResult
	}
	finished, err := pgx.CollectRows(rows, func(row pgx.CollectableRow) (ended, error) {
		var item ended
		return item, row.Scan(&item.id, &item.result.status, &item.result.message, &item.result.summary)
	})
	for _, item := range finished {
		err = errors.Join(err, reconciler.runner.changeBackup(ctx, item.id, func(ctx context.Context, tx pgx.Tx, job backupJob) error {
			return settleBackup(ctx, tx, job, item.result)
		}))
	}
	return err
}

func settleBackup(ctx context.Context, tx pgx.Tx, job backupJob, result backupRunResult) error {
	if result.status == string(SyncRunSucceeded) {
		return completeBackup(ctx, tx, job, result.summary)
	}
	code := result.code()
	outcome := map[string]string{
		"INTERRUPTED": "INTERRUPTED", backupPaused: backupPaused, backupCancelled: backupCancelled,
	}[code]
	if outcome == "" {
		outcome = backupFailed
	}
	if err := finishAttempt(ctx, tx, job, outcome, code, result.summary); err != nil {
		return err
	}
	retryable, _ := result.summary["retryable"].(bool)
	stopped := outcome != backupFailed
	switch {
	case job.State == backupCancelling:
		// The run has ended; the cleanup that follows marks the job cancelled.
		_, err := tx.Exec(ctx, "UPDATE football.backup_jobs SET current_run_id = NULL WHERE job_id = $1", job.ID)
		return err
	case job.State == backupPausing && (stopped || retryable), code == backupPaused:
		_, err := tx.Exec(ctx, `UPDATE football.backup_jobs SET state = 'PAUSED', paused_at = clock_timestamp(),
			current_run_id = NULL, sequence = sequence + 1, bytes_per_second = NULL, remaining_seconds = NULL
			WHERE job_id = $1`, job.ID)
		return errors.Join(err, recordBackupEvent(ctx, tx, &job.ID, "PAUSED", "worker", nil))
	case stopped:
		return recoverBackup(ctx, tx, job)
	}
	return failBackup(ctx, tx, job, code, result.summary)
}

func completeBackup(ctx context.Context, tx pgx.Tx, job backupJob, summary map[string]any) error {
	encoded, err := json.Marshal(summary)
	if err != nil {
		return err
	}
	if err = finishAttempt(ctx, tx, job, backupCompleted, "", nil); err != nil {
		return err
	}
	if _, err = tx.Exec(ctx, `UPDATE football.backup_jobs SET state = 'COMPLETED', stage = 'FINALISING',
		overall_progress = 1, stage_progress = 1, progress_is_estimated = false, detail = NULL,
		bytes_per_second = NULL, remaining_seconds = NULL, sequence = sequence + 1,
		snapshot_id = $2, summary = $3, checkpoint = '{}', current_run_id = NULL, waiting_reason = NULL,
		error_code = NULL, error_stage = NULL, error_message = NULL, paused_at = NULL,
		finished_at = clock_timestamp(), updated_at = clock_timestamp()
		WHERE job_id = $1`, job.ID, stringParameter(summary, "snapshot_id"), encoded); err != nil {
		return err
	}
	return recordBackupEvent(ctx, tx, &job.ID, backupCompleted, "worker", nil)
}

func finishAttempt(ctx context.Context, tx pgx.Tx, job backupJob, outcome, code string, summary map[string]any) error {
	var errorCode, stage, message *string
	if outcome == backupFailed {
		errorCode, stage, message = &code, backupFailureStage(job, summary), backupFailureMessage(summary)
	}
	_, err := tx.Exec(ctx, `UPDATE football.backup_attempts SET finished_at = clock_timestamp(), outcome = $2,
		error_code = $3, error_stage = $4, error_message = $5 WHERE run_id = $1 AND finished_at IS NULL`,
		job.RunID, outcome, errorCode, stage, message)
	return err
}

func backupFailureStage(job backupJob, summary map[string]any) *string {
	if stage := stringParameter(summary, "stage"); stage != "" {
		return &stage
	}
	return &job.Stage
}

func backupFailureMessage(summary map[string]any) *string {
	message := stringParameter(summary, "message")
	if message == "" {
		message = "The backup worker stopped without a result. The attempt log has the cause."
	}
	return &message
}

// recoverBackup continues a job whose worker died with the API or lost its lease.
func recoverBackup(ctx context.Context, tx pgx.Tx, job backupJob) error {
	var interruptions int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM football.backup_attempts WHERE job_id = $1
		AND outcome = 'INTERRUPTED' AND finished_at > clock_timestamp() - interval '24 hours'`, job.ID).Scan(&interruptions); err != nil {
		return err
	}
	if interruptions >= backupInterruptionLimit {
		return endFailedBackup(ctx, tx, job, "INTERRUPTED", &job.Stage,
			"The backup was interrupted too often in one day and no longer restarts by itself.")
	}
	if _, err := tx.Exec(ctx, requeueBackup, job.ID, "RECOVER", time.Now(), "Continuing after an interruption"); err != nil {
		return err
	}
	return recordBackupEvent(ctx, tx, &job.ID, "INTERRUPTED", "system", nil)
}

// failBackup retries a failure that usually passes by itself, a bounded number of times.
func failBackup(ctx context.Context, tx pgx.Tx, job backupJob, code string, summary map[string]any) error {
	stage, message := backupFailureStage(job, summary), backupFailureMessage(summary)
	if retryable, _ := summary["retryable"].(bool); !retryable || job.AutomaticRetries >= backupAutomaticRetries {
		return endFailedBackup(ctx, tx, job, code, stage, *message)
	}
	at := time.Now().Add(backupRetryDelays[job.AutomaticRetries])
	if _, err := tx.Exec(ctx, requeueBackup, job.ID, "RETRY", at, *message); err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, `UPDATE football.backup_jobs SET automatic_retries = automatic_retries + 1,
		error_code = $2, error_stage = $3, error_message = $4 WHERE job_id = $1`, job.ID, code, stage, message); err != nil {
		return err
	}
	return recordBackupEvent(ctx, tx, &job.ID, "RETRY_SCHEDULED", "system", map[string]any{"code": code, "at": at.UTC()})
}

func endFailedBackup(ctx context.Context, tx pgx.Tx, job backupJob, code string, stage *string, message string) error {
	if _, err := tx.Exec(ctx, `UPDATE football.backup_jobs SET state = 'FAILED', finished_at = clock_timestamp(),
		paused_at = NULL, current_run_id = NULL, waiting_reason = NULL, sequence = sequence + 1,
		bytes_per_second = NULL, remaining_seconds = NULL,
		error_code = $2, error_stage = $3, error_message = $4 WHERE job_id = $1`, job.ID, code, stage, message); err != nil {
		return err
	}
	return recordBackupEvent(ctx, tx, &job.ID, backupFailed, "system", map[string]any{"code": code})
}

// dispatch starts the next attempt of the queued job, if its time has come.
func (reconciler *backupReconciler) dispatch(ctx context.Context) error {
	runner := reconciler.runner
	job, err := scanBackupJob(runner.pool.QueryRow(ctx, backupJobSelect+`WHERE state = 'QUEUED'
		AND current_run_id IS NULL AND next_attempt_at <= clock_timestamp()`))
	if errors.Is(err, errBackupNotFound) {
		return nil
	}
	if err != nil {
		return err
	}
	runID, err := newUUID()
	if err != nil {
		return err
	}
	if err = runner.changeBackup(ctx, job.ID, claimBackup(runID)); err != nil {
		if errors.Is(err, errBackupState) {
			return nil
		}
		return err
	}
	_, startErr := runner.Start(ctx, SyncRequest{
		Type: SyncManualBackup, ManualRequestID: runID, BackupJobID: job.ID, BackupScope: job.Scope,
		BackupUnavailableSHA256: job.UnavailableSHA256, BackupGovernedSHA256: job.GovernedSHA256,
	})
	if startErr == nil {
		return nil
	}
	reason := "Waiting for the service"
	if errors.Is(startErr, errSyncAlreadyRunning) {
		reason, startErr = "Waiting for another backup operation to finish", nil
	}
	return errors.Join(startErr, runner.releaseBackupClaim(ctx, job.ID, runID, reason))
}

func claimBackup(runID string) func(context.Context, pgx.Tx, backupJob) error {
	return func(ctx context.Context, tx pgx.Tx, job backupJob) error {
		if job.State != backupQueued || job.RunID != nil {
			return errBackupState
		}
		if _, err := tx.Exec(ctx, "UPDATE football.backup_jobs SET current_run_id = $2 WHERE job_id = $1", job.ID, runID); err != nil {
			return err
		}
		_, err := tx.Exec(ctx, `INSERT INTO football.backup_attempts(run_id, job_id, attempt, kind, from_stage)
			VALUES ($1, $2, (SELECT coalesce(max(attempt), 0) + 1 FROM football.backup_attempts WHERE job_id = $2), $3, $4)`,
			runID, job.ID, job.AttemptKind, backupStartStage(job))
		return err
	}
}

// backupStartStage is the first stage whose checkpoint is missing.
func backupStartStage(job backupJob) string {
	for _, step := range [][2]string{{"captured", "CAPTURING"}, {"uploaded", "UPLOADING"}, {"read_back", "VERIFYING"}} {
		if _, saved := job.Checkpoint[step[0]]; !saved {
			return step[1]
		}
	}
	return "RESTORING"
}

// releaseBackupClaim undoes a claim whose run was refused, so it does not count as an attempt.
func (runner *CommandSyncRunner) releaseBackupClaim(ctx context.Context, id, runID, reason string) error {
	return runner.changeBackup(context.WithoutCancel(ctx), id, func(ctx context.Context, tx pgx.Tx, job backupJob) error {
		if job.RunID == nil || *job.RunID != runID {
			return nil
		}
		if _, err := tx.Exec(ctx, "DELETE FROM football.backup_attempts WHERE run_id = $1", runID); err != nil {
			return err
		}
		_, err := tx.Exec(ctx, `UPDATE football.backup_jobs SET current_run_id = NULL, waiting_reason = $2,
			next_attempt_at = $3, sequence = sequence + 1 WHERE job_id = $1`, id, reason, time.Now().Add(backupLaneRetry))
		return err
	})
}

func (reconciler *backupReconciler) expireCheckpoints(ctx context.Context) error {
	job, err := scanBackupJob(reconciler.runner.pool.QueryRow(ctx,
		backupJobSelect+"WHERE state = 'PAUSED' AND paused_at < $1", time.Now().Add(-backupCheckpointLifetime)))
	if errors.Is(err, errBackupNotFound) {
		return nil
	}
	if err != nil {
		return err
	}
	return reconciler.runner.changeBackup(ctx, job.ID, func(ctx context.Context, tx pgx.Tx, job backupJob) error {
		if job.State != backupPaused {
			return nil
		}
		return endFailedBackup(ctx, tx, job, "CHECKPOINT_EXPIRED", &job.Stage,
			"The backup was paused for more than three days, so its saved progress was removed.")
	})
}

// startSlowWork runs work that waits on a drive or a network beside the loop, one at a time.
func (reconciler *backupReconciler) startSlowWork(ctx context.Context) error {
	select {
	case reconciler.slow <- struct{}{}:
	default:
		return nil
	}
	go func() {
		defer func() { <-reconciler.slow }()
		for _, work := range []func(context.Context) error{
			reconciler.cleanUp, reconciler.startScheduled, reconciler.checkDestination,
		} {
			if err := work(ctx); err != nil && ctx.Err() == nil {
				reconciler.runner.logger.Warn("backup upkeep incomplete", "error", err)
			}
		}
	}()
	return nil
}

// cleanUp removes what a cancelled job left, the staged files of failed jobs without a
// resumable checkpoint immediately, and expired checkpoints of failed jobs after 72h.
func (reconciler *backupReconciler) cleanUp(ctx context.Context) error {
	job, err := scanBackupJob(reconciler.runner.pool.QueryRow(ctx, backupJobSelect+`WHERE
		(state = 'CANCELLING' AND current_run_id IS NULL)
		OR (state = 'FAILED' AND current_run_id IS NULL AND checkpoint = '{}'
			AND NOT EXISTS (
				SELECT 1 FROM football.backup_events e
				WHERE e.job_id = j.job_id AND e.kind IN ('CLEANED_UP', 'CLEANUP_INCOMPLETE')
			))
		OR (state = 'FAILED' AND checkpoint <> '{}'
			AND (finished_at < $1 OR error_code = 'CHECKPOINT_EXPIRED'))
		LIMIT 1`, time.Now().Add(-backupCheckpointLifetime)))
	if errors.Is(err, errBackupNotFound) {
		return nil
	}
	if err != nil {
		return err
	}
	bounded, cancel := context.WithTimeout(ctx, backupCleanupTimeout)
	defer cancel()
	result, err := reconciler.runner.backupCommand(bounded, "cleanup", "--job", job.ID)
	if ctx.Err() != nil {
		return nil // The next API process repeats the cleanup.
	}
	event, detail := "CLEANED_UP", map[string]any{}
	if err != nil || result["state"] != "CLEANED" {
		// Staged files go first and the next backup removes the rest, so the job can end.
		event, detail = "CLEANUP_INCOMPLETE", map[string]any{"code": stringParameter(result, "state")}
	}
	return reconciler.runner.changeBackup(ctx, job.ID, func(ctx context.Context, tx pgx.Tx, job backupJob) error {
		if err := recordBackupEvent(ctx, tx, &job.ID, event, "system", detail); err != nil {
			return err
		}
		if job.State == backupFailed {
			_, err := tx.Exec(ctx, "UPDATE football.backup_jobs SET checkpoint = '{}' WHERE job_id = $1", job.ID)
			return err
		}
		if _, err := tx.Exec(ctx, `UPDATE football.backup_jobs SET state = 'CANCELLED', checkpoint = '{}',
			finished_at = clock_timestamp(), sequence = sequence + 1 WHERE job_id = $1 AND state = 'CANCELLING'`, job.ID); err != nil {
			return err
		}
		return recordBackupEvent(ctx, tx, &job.ID, backupCancelled, "system", nil)
	})
}

// backupCommand runs a short worker action and returns its public JSON result.
func (runner *CommandSyncRunner) backupCommand(ctx context.Context, action string, args ...string) (map[string]any, error) {
	command := exec.CommandContext(ctx, filepath.Join(runner.repoRoot, ".tools/bin/uv"),
		append([]string{"run", "--locked", "python", "-m", "scripts.manual_backup", action, "--admin"}, args...)...)
	command.Dir, command.Env = runner.repoRoot, adminEnvironment(os.Getenv("DATABASE_URL"))
	isolateCommand(command)
	output, err := command.Output()
	result := map[string]any{}
	if decodeErr := json.Unmarshal(output, &result); decodeErr != nil {
		return result, errors.Join(err, decodeErr)
	}
	return result, nil
}

// checkDestination keeps the page's view of the destination current without opening it
// on every page load, and never while a backup is using the destination.
func (reconciler *backupReconciler) checkDestination(ctx context.Context) error {
	if time.Since(reconciler.lastCheck) < backupCheckInterval {
		return nil
	}
	job, err := reconciler.runner.unfinishedBackup(ctx)
	if err != nil || job != nil {
		return err
	}
	reconciler.lastCheck = time.Now()
	_, err = reconciler.runner.checkBackupDestination(ctx)
	return err
}

func (runner *CommandSyncRunner) checkBackupDestination(ctx context.Context) (map[string]any, error) {
	result, err := runner.backupCommand(ctx, "check")
	if err != nil {
		return nil, err
	}
	result["checked_at"] = time.Now().UTC()
	encoded, err := json.Marshal(result)
	if err != nil {
		return nil, err
	}
	err = runner.changeBackupSettings(ctx, func(ctx context.Context, tx pgx.Tx) error {
		_, err := tx.Exec(ctx, "UPDATE football.backup_settings SET destination_check = $1", encoded)
		return err
	})
	return result, err
}

func (runner *CommandSyncRunner) unfinishedBackup(ctx context.Context) (*backupJob, error) {
	job, err := scanBackupJob(runner.pool.QueryRow(ctx,
		backupJobSelect+"WHERE state NOT IN ('CANCELLED', 'FAILED', 'COMPLETED')"))
	if errors.Is(err, errBackupNotFound) {
		return nil, nil
	}
	return &job, err
}

// changeBackupSettings creates the one settings row when it is missing, then changes it.
func (runner *CommandSyncRunner) changeBackupSettings(ctx context.Context, change func(context.Context, pgx.Tx) error) error {
	return pgx.BeginFunc(ctx, runner.pool, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, "INSERT INTO football.backup_settings DEFAULT VALUES ON CONFLICT DO NOTHING"); err != nil {
			return err
		}
		if err := change(ctx, tx); err != nil {
			return err
		}
		return announceBackup(ctx, tx, "")
	})
}

// Schedule --------------------------------------------------------------------------

// startScheduled starts a backup whose time has come. A start that cannot happen is
// recorded with its reason: another backup is running, or the destination is missing.
func (reconciler *backupReconciler) startScheduled(ctx context.Context) error {
	settings, err := reconciler.runner.backupSettings(ctx)
	if err != nil {
		return err
	}
	due, next, err := reconciler.scheduledStart(ctx, settings, time.Now())
	if err != nil || !due {
		return err
	}
	if settings.Schedule != nil {
		claimed, err := reconciler.claimSlot(ctx, settings.NextRunAt, next)
		if err != nil || !claimed {
			return err
		}
	}
	reason, err := reconciler.startScheduledBackup(ctx)
	if err != nil || reason == "" {
		return err
	}
	reconciler.blockedUntil = time.Now().Add(backupBlockedRetry)
	return reconciler.recordSkip(ctx, settings, reason, next)
}

func (reconciler *backupReconciler) scheduledStart(ctx context.Context, settings backupSettings, now time.Time) (bool, time.Time, error) {
	if now.Before(reconciler.blockedUntil) && settings.Schedule == nil {
		return false, time.Time{}, nil
	}
	if settings.Schedule != nil {
		next, scheduled := settings.Schedule.next(now)
		return scheduled && settings.NextRunAt != nil && !settings.NextRunAt.After(now), next, nil
	}
	due, err := reconciler.runner.policyBackupDue(ctx, reconciler.policyInterval)
	return due != nil && !due.After(now), time.Time{}, err
}

// policyBackupDue applies the storage policy's interval to the last requested backup.
func (runner *CommandSyncRunner) policyBackupDue(ctx context.Context, interval time.Duration) (*time.Time, error) {
	if interval <= 0 {
		return nil, nil
	}
	var last *time.Time
	if err := runner.pool.QueryRow(ctx, "SELECT max(requested_at) FROM football.backup_history").Scan(&last); err != nil {
		return nil, err
	}
	due := time.Now()
	if last != nil {
		due = last.Add(interval)
	}
	return &due, nil
}

// claimSlot moves the schedule on before the work starts, so one slot starts one backup.
func (reconciler *backupReconciler) claimSlot(ctx context.Context, current *time.Time, next time.Time) (bool, error) {
	claimed, err := reconciler.runner.pool.Exec(ctx,
		"UPDATE football.backup_settings SET next_run_at = $2 WHERE next_run_at = $1", current, next)
	return claimed.RowsAffected() == 1, err
}

func (reconciler *backupReconciler) startScheduledBackup(ctx context.Context) (string, error) {
	job, err := reconciler.runner.unfinishedBackup(ctx)
	if err != nil {
		return "", err
	}
	if job != nil {
		return "Another backup was not finished yet.", nil
	}
	preflight, err := reconciler.runner.BackupPreflight(ctx)
	if err != nil {
		return "The backup check could not run.", nil //nolint:nilerr // The reason is recorded for the administrator.
	}
	if preflight.State != "READY" {
		return preflight.Message, nil
	}
	id, err := newUUID()
	if err != nil {
		return "", err
	}
	err = reconciler.runner.createBackup(ctx, preflight.request(id), "SCHEDULED", "schedule")
	if errors.Is(err, errBackupInProgress) {
		return "Another backup was not finished yet.", nil
	}
	return "", err
}

// recordSkip keeps one entry per cause and day, and tries again in an hour when that is
// sooner than the next start. A drive that was away then delays a backup by an hour, not a week.
func (reconciler *backupReconciler) recordSkip(ctx context.Context, settings backupSettings, reason string, next time.Time) error {
	return reconciler.runner.changeBackupSettings(ctx, func(ctx context.Context, tx pgx.Tx) error {
		if retry := time.Now().Add(backupBlockedRetry); settings.Schedule != nil && retry.Before(next) {
			if _, err := tx.Exec(ctx, "UPDATE football.backup_settings SET next_run_at = $1", retry); err != nil {
				return err
			}
		}
		var repeated bool
		if err := tx.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM football.backup_events WHERE kind = 'SCHEDULE_SKIPPED'
			AND detail->>'reason' = $1 AND recorded_at > clock_timestamp() - interval '24 hours')`, reason).Scan(&repeated); err != nil || repeated {
			return err
		}
		return recordBackupEvent(ctx, tx, nil, "SCHEDULE_SKIPPED", "schedule", map[string]any{"reason": reason})
	})
}

func knownBackupAction(action string) bool {
	_, known := backupActions[action]
	return known && !slices.Contains([]string{"protect", "unprotect"}, action)
}
