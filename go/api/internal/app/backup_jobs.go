package app

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

// Backup job states. A job outlives its executions: each one is a MANUAL_BACKUP sync
// run, recorded as an attempt of the job. The API changes the state; the worker records
// progress while its run is the job's current one (scripts/backup_job.py).
const (
	backupQueued     = "QUEUED"
	backupRunning    = "RUNNING"
	backupPausing    = "PAUSING"
	backupPaused     = "PAUSED"
	backupCancelling = "CANCELLING"
	backupCancelled  = "CANCELLED"
	backupFailed     = "FAILED"
	backupCompleted  = "COMPLETED"
)

const (
	backupEventsChannel = "matchforge_backup"
	// A paused job holds staged files; after this long it ends and frees them.
	backupCheckpointLifetime = 72 * time.Hour
	backupStaleAfter         = 60 * time.Second
	backupAutomaticRetries   = 3
	// An attempt that keeps dying without a reason stops being restarted.
	backupInterruptionLimit = 10
	// One backup a month is the longest gap that is not reported, unless the schedule is tighter.
	backupReminderInterval = 30 * 24 * time.Hour
)

var backupRetryDelays = [backupAutomaticRetries]time.Duration{time.Minute, 5 * time.Minute, 15 * time.Minute}

var (
	errBackupNotFound   = errors.New("backup not found")
	errBackupInProgress = errors.New("a backup is already in progress")
	errBackupState      = errors.New("the backup is no longer in a state that allows this")
)

// backupInterruptions are run endings that say nothing about the backup itself.
var backupInterruptions = map[string]bool{
	errRunInterruptedBySystem.Error(): true, errRunLeaseLost.Error(): true,
	"worker lease expired; safe to retry": true,
}

// backupPermanent failures repeat on a retry; a new confirmed backup is needed instead.
var backupPermanent = map[string]bool{"SCOPE_CHANGED": true}

type backupJob struct {
	ID, Trigger, State, Stage, Scope    string
	UnavailableSHA256, GovernedSHA256   string
	Destination, Checkpoint             map[string]any
	Sequence                            int64
	StageProgress                       *float64
	OverallProgress                     float64
	ProgressIsEstimated                 bool
	Detail                              *string
	BytesProcessed, BytesTotal          *int64
	BytesUploaded                       *int64
	BytesPerSecond                      *float64
	RemainingSeconds                    *int64
	RunID                               *string
	AttemptKind                         string
	AutomaticRetries, Attempts          int
	NextAttemptAt                       time.Time
	WaitingReason                       *string
	ErrorCode, ErrorStage, ErrorMessage *string
	RequestedBy                         string
	RequestedAt, UpdatedAt              time.Time
	StartedAt, HeartbeatAt              *time.Time
	PausedAt, FinishedAt                *time.Time
}

const backupJobSelect = `SELECT job_id::text, trigger, state, stage, scope, unavailable_sha256, governed_sha256,
	destination, checkpoint, sequence, stage_progress, overall_progress, progress_is_estimated, detail,
	bytes_processed, bytes_total, bytes_uploaded, bytes_per_second, remaining_seconds,
	current_run_id::text, attempt_kind, automatic_retries,
	(SELECT count(*) FROM football.backup_attempts a WHERE a.job_id = j.job_id)::int,
	next_attempt_at, waiting_reason, error_code, error_stage, error_message, requested_by,
	requested_at, updated_at, started_at, heartbeat_at, paused_at, finished_at
	FROM football.backup_jobs j `

func scanBackupJob(row rowScanner) (backupJob, error) {
	var job backupJob
	err := row.Scan(&job.ID, &job.Trigger, &job.State, &job.Stage, &job.Scope, &job.UnavailableSHA256,
		&job.GovernedSHA256, &job.Destination, &job.Checkpoint, &job.Sequence, &job.StageProgress,
		&job.OverallProgress, &job.ProgressIsEstimated, &job.Detail, &job.BytesProcessed, &job.BytesTotal,
		&job.BytesUploaded, &job.BytesPerSecond, &job.RemainingSeconds, &job.RunID, &job.AttemptKind,
		&job.AutomaticRetries, &job.Attempts, &job.NextAttemptAt, &job.WaitingReason, &job.ErrorCode,
		&job.ErrorStage, &job.ErrorMessage, &job.RequestedBy, &job.RequestedAt, &job.UpdatedAt,
		&job.StartedAt, &job.HeartbeatAt, &job.PausedAt, &job.FinishedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return job, errBackupNotFound
	}
	return job, err
}

func (job backupJob) unfinished() bool {
	return job.State != backupCancelled && job.State != backupFailed && job.State != backupCompleted
}

func (job backupJob) resumable() bool { return len(job.Checkpoint) > 0 }

// changeBackup locks one job, applies a change to its current state and announces it.
func (runner *CommandSyncRunner) changeBackup(
	ctx context.Context, id string, change func(context.Context, pgx.Tx, backupJob) error,
) error {
	return pgx.BeginFunc(ctx, runner.pool, func(tx pgx.Tx) error {
		job, err := scanBackupJob(tx.QueryRow(ctx, backupJobSelect+"WHERE job_id = $1 FOR UPDATE OF j", id))
		if err != nil {
			return err
		}
		if err = change(ctx, tx, job); err != nil {
			return err
		}
		return announceBackup(ctx, tx, id)
	})
}

func announceBackup(ctx context.Context, tx pgx.Tx, id string) error {
	_, err := tx.Exec(ctx, "SELECT pg_notify($1, $2)", backupEventsChannel, id)
	return err
}

func recordBackupEvent(ctx context.Context, tx pgx.Tx, jobID *string, kind, actor string, detail any) error {
	if detail == nil {
		detail = map[string]any{}
	}
	encoded, err := json.Marshal(detail)
	if err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `INSERT INTO football.backup_events(job_id, kind, stage, actor, detail)
		VALUES ($1, $2, (SELECT stage FROM football.backup_jobs WHERE job_id = $1), $3, $4)`, jobID, kind, actor, encoded)
	return err
}

// createBackup queues one job. Repeating a request returns the job it already created.
func (runner *CommandSyncRunner) createBackup(ctx context.Context, input backupRequest, trigger, actor string) error {
	err := pgx.BeginFunc(ctx, runner.pool, func(tx pgx.Tx) error {
		created, err := tx.Exec(ctx, `INSERT INTO football.backup_jobs
			(job_id, trigger, scope, unavailable_sha256, governed_sha256, requested_by)
			VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (job_id) DO NOTHING`,
			input.RequestID, trigger, input.Scope, input.UnavailableSHA256, input.GovernedSHA256, actor)
		if err != nil || created.RowsAffected() == 0 {
			return err
		}
		if err = recordBackupEvent(ctx, tx, &input.RequestID, "REQUESTED", actor, map[string]any{"trigger": trigger}); err != nil {
			return err
		}
		return announceBackup(ctx, tx, input.RequestID)
	})
	var refused *pgconn.PgError
	if errors.As(err, &refused) && refused.Code == "23505" {
		return errBackupInProgress
	}
	if err == nil {
		runner.wakeBackups()
	}
	return err
}

type backupAction func(context.Context, pgx.Tx, backupJob) (event string, err error)

// backupActions are what an administrator can do to a job. Each checks the state it
// needs under the row lock, so a double click or a second administrator cannot repeat it.
var backupActions = map[string]backupAction{
	"pause":     pauseBackup,
	"resume":    resumeBackup,
	"cancel":    cancelBackup,
	"retry":     retryBackup,
	"protect":   protectBackup(true),
	"unprotect": protectBackup(false),
}

func (runner *CommandSyncRunner) controlBackup(ctx context.Context, id, action, actor string) error {
	err := runner.changeBackup(ctx, id, func(ctx context.Context, tx pgx.Tx, job backupJob) error {
		event, err := backupActions[action](ctx, tx, job)
		if err != nil {
			return err
		}
		return recordBackupEvent(ctx, tx, &id, event, actor, nil)
	})
	var refused *pgconn.PgError
	if errors.As(err, &refused) && refused.Code == "23505" {
		return errBackupInProgress
	}
	if err == nil {
		runner.wakeBackups()
	}
	return err
}

func pauseBackup(ctx context.Context, tx pgx.Tx, job backupJob) (string, error) {
	if !job.canPause() {
		return "", errBackupState
	}
	// The worker sees this within a second, stops safely and saves its checkpoint.
	_, err := tx.Exec(ctx, "UPDATE football.backup_jobs SET state = 'PAUSING', sequence = sequence + 1 WHERE job_id = $1", job.ID)
	return "PAUSE_REQUESTED", err
}

const requeueBackup = `UPDATE football.backup_jobs SET state = 'QUEUED', attempt_kind = $2, next_attempt_at = $3,
	waiting_reason = $4, current_run_id = NULL, paused_at = NULL, finished_at = NULL, sequence = sequence + 1,
	bytes_per_second = NULL, remaining_seconds = NULL WHERE job_id = $1`

func resumeBackup(ctx context.Context, tx pgx.Tx, job backupJob) (string, error) {
	if job.State != backupPaused {
		return "", errBackupState
	}
	_, err := tx.Exec(ctx, requeueBackup, job.ID, "RESUME", time.Now(), nil)
	return "RESUME_REQUESTED", err
}

func cancelBackup(ctx context.Context, tx pgx.Tx, job backupJob) (string, error) {
	if !job.canCancel() {
		return "", errBackupState
	}
	if job.Attempts == 0 && job.RunID == nil {
		_, err := tx.Exec(ctx, `UPDATE football.backup_jobs SET state = 'CANCELLED', finished_at = clock_timestamp(),
			waiting_reason = NULL, sequence = sequence + 1 WHERE job_id = $1`, job.ID)
		return "CANCELLED", err
	}
	// A running worker stops first; the reconciler then removes what the job left.
	_, err := tx.Exec(ctx, `UPDATE football.backup_jobs SET state = 'CANCELLING', paused_at = NULL,
		waiting_reason = NULL, sequence = sequence + 1 WHERE job_id = $1`, job.ID)
	return "CANCEL_REQUESTED", err
}

func retryBackup(ctx context.Context, tx pgx.Tx, job backupJob) (string, error) {
	if !job.canRetry() {
		return "", errBackupState
	}
	if _, err := tx.Exec(ctx, "UPDATE football.backup_jobs SET automatic_retries = 0 WHERE job_id = $1", job.ID); err != nil {
		return "", err
	}
	_, err := tx.Exec(ctx, requeueBackup, job.ID, "RETRY", time.Now(), nil)
	return "RETRY_REQUESTED", err
}

func protectBackup(protected bool) backupAction {
	event := map[bool]string{true: "PROTECTED", false: "PROTECTION_REMOVED"}[protected]
	return func(ctx context.Context, tx pgx.Tx, job backupJob) (string, error) {
		changed, err := tx.Exec(ctx, `UPDATE football.backup_jobs SET protected = $2
			WHERE job_id = $1 AND state = 'COMPLETED' AND expired_at IS NULL AND protected <> $2`, job.ID, protected)
		if err == nil && changed.RowsAffected() == 0 {
			err = errBackupState
		}
		return event, err
	}
}

func (job backupJob) canPause() bool {
	return job.State == backupRunning && job.Stage != "FINALISING"
}

func (job backupJob) canCancel() bool {
	return job.unfinished() && job.State != backupCancelling
}

func (job backupJob) canRetry() bool {
	return job.State == backupFailed && job.ErrorCode != nil && !backupPermanent[*job.ErrorCode]
}
