package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"football-forecasting/go/api/internal/storage"

	"github.com/jackc/pgx/v5"
)

// BackupView is the Backup & Recovery overview. It reads only the database and the release
// agent's state file, so opening the page never starts Restic or wakes the drive.
type BackupView struct {
	Ready       bool      `json:"ready"`
	GeneratedAt time.Time `json:"generated_at"`
	// Health is HEALTHY, ATTENTION or FAILED. Reasons say why it is not healthy.
	Health  string         `json:"health"`
	Reasons []string       `json:"reasons"`
	Active  *BackupJobView `json:"active"`
	// Latest is the newest verified backup. LastFinished can also be a failed or cancelled one.
	Latest       *BackupRecord         `json:"latest"`
	LastFinished *BackupRecord         `json:"last_finished"`
	Stored       BackupStorage         `json:"stored"`
	Schedule     BackupScheduleView    `json:"schedule"`
	Retention    *BackupRetention      `json:"retention"`
	LastCleanup  map[string]any        `json:"last_cleanup"`
	Destination  BackupDestinationView `json:"destination"`
	ReminderDue  bool                  `json:"reminder_due"`
	// DriveInUse is true while a backup or the release agent is writing to the drive.
	DriveInUse       bool                    `json:"drive_in_use"`
	ReleaseCopies    *ReleaseBackups         `json:"release_copies"`
	WAL              *storage.WALObservation `json:"wal,omitempty"`
	ReleaseReadiness *ReleaseReadiness       `json:"release_readiness,omitempty"`
}

// BackupStorage totals the verified backups that still exist.
type BackupStorage struct {
	Backups int `json:"backups"`
	// RepositoryBytes is the repository size measured by the latest backup.
	RepositoryBytes *int64 `json:"repository_bytes"`
}

type BackupScheduleView struct {
	// Source is SETTINGS, POLICY (the storage policy's interval) or NONE.
	Source       string          `json:"source"`
	Settings     *BackupSchedule `json:"settings"`
	IntervalDays *float64        `json:"interval_days"`
	NextRunAt    *time.Time      `json:"next_run_at"`
	LastRun      *BackupRecord   `json:"last_run"`
	Skipped      []BackupEvent   `json:"skipped"`
}

type BackupDestinationView struct {
	// Configured never contains a key, a password or the path of a credentials file.
	Configured   map[string]any `json:"configured"`
	Check        map[string]any `json:"check"`
	LastUploadAt *time.Time     `json:"last_upload_at"`
}

// BackupJobView is one job's live state. Null progress fields were not measured.
type BackupJobView struct {
	ID                  string     `json:"id"`
	State               string     `json:"state"`
	Stage               string     `json:"stage"`
	Trigger             string     `json:"trigger"`
	Scope               string     `json:"scope"`
	Sequence            int64      `json:"sequence"`
	OverallProgress     float64    `json:"overall_progress"`
	StageProgress       *float64   `json:"stage_progress"`
	ProgressIsEstimated bool       `json:"progress_is_estimated"`
	Detail              *string    `json:"detail"`
	BytesProcessed      *int64     `json:"bytes_processed"`
	BytesTotal          *int64     `json:"bytes_total"`
	BytesUploaded       *int64     `json:"bytes_uploaded"`
	BytesPerSecond      *float64   `json:"bytes_per_second"`
	RemainingSeconds    *int64     `json:"remaining_seconds"`
	WaitingReason       *string    `json:"waiting_reason"`
	NextAttemptAt       *time.Time `json:"next_attempt_at"`
	Attempts            int        `json:"attempts"`
	ErrorCode           *string    `json:"error_code"`
	ErrorStage          *string    `json:"error_stage"`
	ErrorMessage        *string    `json:"error_message"`
	RequestedAt         time.Time  `json:"requested_at"`
	StartedAt           *time.Time `json:"started_at"`
	UpdatedAt           time.Time  `json:"updated_at"`
	HeartbeatAt         *time.Time `json:"heartbeat_at"`
	PausedAt            *time.Time `json:"paused_at"`
	FinishedAt          *time.Time `json:"finished_at"`
	// Stale means the worker stopped reporting; the system recovers it by itself.
	Stale       bool           `json:"stale"`
	CanPause    bool           `json:"can_pause"`
	CanResume   bool           `json:"can_resume"`
	CanCancel   bool           `json:"can_cancel"`
	CanRetry    bool           `json:"can_retry"`
	PauseEffect string         `json:"pause_effect,omitempty"`
	Destination map[string]any `json:"destination,omitempty"`
}

// backupPauseEffects says what a pause keeps, which depends on the step it interrupts.
var backupPauseEffects = map[string]string{
	"PREPARING": "Nothing was saved yet, so the backup starts from the beginning when you resume.",
	"CAPTURING": "The database copy cannot stop half-way. It starts again when you resume.",
	"UPLOADING": "Uploaded data is kept. Up to about 80 MB that was in transit is sent again when you resume.",
	"VERIFYING": "The stored backup is kept. This check starts again when you resume.",
	"RESTORING": "The stored backup is kept. This test restore starts again when you resume.",
}

func (job backupJob) view(now time.Time) *BackupJobView {
	view := &BackupJobView{
		ID: job.ID, State: job.State, Stage: job.Stage, Trigger: job.Trigger, Scope: job.Scope,
		Sequence: job.Sequence, OverallProgress: job.OverallProgress, StageProgress: job.StageProgress,
		ProgressIsEstimated: job.ProgressIsEstimated, Detail: job.Detail, BytesProcessed: job.BytesProcessed,
		BytesTotal: job.BytesTotal, BytesUploaded: job.BytesUploaded, BytesPerSecond: job.BytesPerSecond,
		RemainingSeconds: job.RemainingSeconds, WaitingReason: job.WaitingReason, Attempts: job.Attempts,
		ErrorCode: job.ErrorCode, ErrorStage: job.ErrorStage, ErrorMessage: job.ErrorMessage,
		RequestedAt: job.RequestedAt, StartedAt: job.StartedAt, UpdatedAt: job.UpdatedAt,
		HeartbeatAt: job.HeartbeatAt, PausedAt: job.PausedAt, FinishedAt: job.FinishedAt,
		CanPause: job.canPause(), CanResume: job.State == backupPaused, CanCancel: job.canCancel(), CanRetry: job.canRetry(),
		Destination: job.Destination,
	}
	if job.State == backupQueued && job.NextAttemptAt.After(now) {
		view.NextAttemptAt = &job.NextAttemptAt
	}
	if view.CanPause {
		view.PauseEffect = backupPauseEffects[job.Stage]
	}
	reporting := job.State == backupRunning || job.State == backupPausing
	view.Stale = reporting && job.HeartbeatAt != nil && now.Sub(*job.HeartbeatAt) > backupStaleAfter
	return view
}

// BackupRecord is one row of the history. Backups made before jobs existed have source
// LEGACY: they can be read but not retried, protected or expired.
type BackupRecord struct {
	ID           string     `json:"id"`
	Source       string     `json:"source"`
	Trigger      string     `json:"trigger"`
	State        string     `json:"state"`
	Scope        *string    `json:"scope"`
	RequestedAt  time.Time  `json:"requested_at"`
	StartedAt    *time.Time `json:"started_at"`
	FinishedAt   *time.Time `json:"finished_at"`
	SnapshotID   *string    `json:"snapshot_id"`
	Protected    bool       `json:"protected"`
	ExpiredAt    *time.Time `json:"expired_at"`
	ErrorCode    *string    `json:"error_code"`
	ErrorMessage *string    `json:"error_message"`
	CapturedAt   *time.Time `json:"captured_at"`
	VerifiedAt   *time.Time `json:"verified_at"`
	// OriginalBytes is what the backup restores to. AddedBytes is what it added to the
	// repository after compression and deduplication.
	OriginalBytes *int64         `json:"original_bytes"`
	AddedBytes    *int64         `json:"added_bytes"`
	CanRetry      bool           `json:"can_retry"`
	Destination   map[string]any `json:"destination,omitempty"`
}

const backupRecordSelect = `SELECT job_id::text, source, trigger, state, scope, requested_at, started_at,
	finished_at, snapshot_id, protected, expired_at, error_code, error_message,
	(summary->>'captured_at')::timestamptz, (summary->>'verified_at')::timestamptz,
	(summary->>'logical_bytes')::bigint, (summary->>'data_added_packed_bytes')::bigint,
	summary->'destination'
	FROM football.backup_history `

func scanBackupRecord(row pgx.CollectableRow) (BackupRecord, error) {
	var record BackupRecord
	err := row.Scan(&record.ID, &record.Source, &record.Trigger, &record.State, &record.Scope,
		&record.RequestedAt, &record.StartedAt, &record.FinishedAt, &record.SnapshotID, &record.Protected,
		&record.ExpiredAt, &record.ErrorCode, &record.ErrorMessage, &record.CapturedAt, &record.VerifiedAt,
		&record.OriginalBytes, &record.AddedBytes, &record.Destination)
	record.CanRetry = record.Source == "JOB" &&
		backupJob{State: record.State, ErrorCode: record.ErrorCode}.canRetry()
	return record, err
}

func (runner *CommandSyncRunner) backupRecord(ctx context.Context, condition string, args ...any) (*BackupRecord, error) {
	rows, err := runner.pool.Query(ctx, backupRecordSelect+condition+" LIMIT 1", args...)
	if err != nil {
		return nil, err
	}
	record, err := pgx.CollectExactlyOneRow(rows, scanBackupRecord)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return &record, err
}

type BackupEvent struct {
	ID         int64          `json:"id"`
	RecordedAt time.Time      `json:"recorded_at"`
	Kind       string         `json:"kind"`
	Stage      *string        `json:"stage"`
	Actor      string         `json:"actor"`
	Detail     map[string]any `json:"detail"`
}

func (runner *CommandSyncRunner) backupEvents(ctx context.Context, condition string, args ...any) ([]BackupEvent, error) {
	rows, err := runner.pool.Query(ctx, `SELECT event_id, recorded_at, kind, stage, actor, detail
		FROM football.backup_events `+condition, args...)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (BackupEvent, error) {
		var event BackupEvent
		return event, row.Scan(&event.ID, &event.RecordedAt, &event.Kind, &event.Stage, &event.Actor, &event.Detail)
	})
}

type backupSettings struct {
	Schedule         *BackupSchedule
	NextRunAt        *time.Time
	Retention        *BackupRetention
	LastCleanup      map[string]any
	DestinationCheck map[string]any
}

func (runner *CommandSyncRunner) backupSettings(ctx context.Context) (backupSettings, error) {
	var settings backupSettings
	err := runner.pool.QueryRow(ctx, `SELECT schedule, next_run_at, retention, last_cleanup, destination_check
		FROM football.backup_settings`).Scan(&settings.Schedule, &settings.NextRunAt, &settings.Retention,
		&settings.LastCleanup, &settings.DestinationCheck)
	if errors.Is(err, pgx.ErrNoRows) {
		return settings, nil
	}
	return settings, err
}

func (runner *CommandSyncRunner) BackupView(ctx context.Context) (BackupView, error) {
	now := time.Now().UTC()
	view := BackupView{GeneratedAt: now, Health: backupAttention, Reasons: []string{}, WAL: storage.LatestWAL(ctx, runner.pool)}
	view.Schedule.Skipped = []BackupEvent{}
	runningCommit := ""
	if buildWorktreeState == "clean" {
		runningCommit = buildCommitSHA
	}
	view.ReleaseReadiness = readReleaseReadiness(runner.repoRoot, runningCommit, now)
	view.ReleaseCopies = readReleaseCopies(runner.repoRoot)
	ready, err := runner.backupReady(ctx)
	if err != nil || !ready {
		view.Reasons = append(view.Reasons, "Backups start after the pending database migration.")
		return view, err
	}
	view.Ready = true
	settings, err := runner.backupSettings(ctx)
	if err != nil {
		return view, err
	}
	view.Retention, view.LastCleanup = settings.Retention, settings.LastCleanup
	if err = errors.Join(runner.addBackupState(ctx, &view, now), runner.addBackupSchedule(ctx, &view, settings),
		runner.addBackupDestination(ctx, &view, settings)); err != nil {
		return view, err
	}
	return view, runner.judgeBackups(ctx, &view, now)
}

func readReleaseCopies(root string) *ReleaseBackups {
	body, _, ok := readReleaseState(root)
	var state releaseState
	if !ok || json.Unmarshal(body, &state) != nil {
		return nil
	}
	return state.Backups
}

func (runner *CommandSyncRunner) addBackupState(ctx context.Context, view *BackupView, now time.Time) error {
	job, err := runner.unfinishedBackup(ctx)
	if err != nil {
		return err
	}
	if job != nil {
		view.Active = job.view(now)
	}
	view.DriveInUse = job != nil && job.RunID != nil || view.ReleaseCopies != nil && view.ReleaseCopies.Activity == "MAINTAINING"
	if view.Latest, err = runner.backupRecord(ctx, "WHERE state = 'COMPLETED' AND expired_at IS NULL ORDER BY finished_at DESC"); err != nil {
		return err
	}
	if view.LastFinished, err = runner.backupRecord(ctx, "WHERE state IN ('COMPLETED', 'FAILED', 'CANCELLED') ORDER BY finished_at DESC"); err != nil {
		return err
	}
	return runner.pool.QueryRow(ctx, `SELECT count(*), (SELECT (summary->>'repository_file_bytes')::bigint
		FROM football.backup_history WHERE state = 'COMPLETED' ORDER BY finished_at DESC LIMIT 1)
		FROM football.backup_history WHERE state = 'COMPLETED' AND expired_at IS NULL`,
	).Scan(&view.Stored.Backups, &view.Stored.RepositoryBytes)
}

func (runner *CommandSyncRunner) addBackupSchedule(ctx context.Context, view *BackupView, settings backupSettings) error {
	schedule := &view.Schedule
	schedule.Source, schedule.Settings = "NONE", settings.Schedule
	var err error
	if settings.Schedule != nil {
		schedule.Source, schedule.NextRunAt = "SETTINGS", settings.NextRunAt
	} else if interval := backupPolicyInterval(); interval > 0 {
		days := interval.Hours() / 24
		schedule.Source, schedule.IntervalDays = "POLICY", &days
		if schedule.NextRunAt, err = runner.policyBackupDue(ctx, interval); err != nil {
			return err
		}
	}
	if schedule.LastRun, err = runner.backupRecord(ctx, "WHERE trigger = 'SCHEDULED' ORDER BY requested_at DESC"); err != nil {
		return err
	}
	schedule.Skipped, err = runner.backupEvents(ctx, "WHERE kind = 'SCHEDULE_SKIPPED' ORDER BY event_id DESC LIMIT 5")
	return err
}

func (runner *CommandSyncRunner) addBackupDestination(ctx context.Context, view *BackupView, settings backupSettings) error {
	view.Destination.Check = settings.DestinationCheck
	err := runner.pool.QueryRow(ctx, `SELECT
		(SELECT destination FROM football.backup_jobs WHERE destination <> '{}' ORDER BY requested_at DESC LIMIT 1),
		(SELECT max(finished_at) FROM football.backup_history WHERE state = 'COMPLETED')`,
	).Scan(&view.Destination.Configured, &view.Destination.LastUploadAt)
	if current, ok := settings.DestinationCheck["destination"].(map[string]any); ok {
		view.Destination.Configured = current
	}
	return err
}

const (
	backupHealthy   = "HEALTHY"
	backupAttention = "ATTENTION"
)

// judgeBackups derives one health value with the reasons behind it, so the page never
// shows a green state next to a problem.
func (runner *CommandSyncRunner) judgeBackups(ctx context.Context, view *BackupView, now time.Time) error {
	last, err := runner.backupRecord(ctx, "WHERE state IN ('COMPLETED', 'FAILED') ORDER BY finished_at DESC")
	if err != nil {
		return err
	}
	view.ReminderDue = view.Latest == nil || now.Sub(*view.Latest.FinishedAt) >= backupReminderInterval
	failed := last != nil && last.State == backupFailed
	for _, check := range []struct {
		applies bool
		reason  string
	}{
		{failed, "The last backup failed."},
		{view.Latest == nil, "No verified backup exists yet."},
		{view.Latest != nil && view.ReminderDue, "The last verified backup is more than 30 days old."},
		{view.Active != nil && view.Active.Stale, "The running backup stopped reporting. It restarts by itself."},
		{view.skippedSinceLatest(), "A scheduled backup could not start."},
		{view.destinationNeedsAttention(now), "The backup destination is not available."},
	} {
		if check.applies {
			view.Reasons = append(view.Reasons, check.reason)
		}
	}
	switch {
	case failed:
		view.Health = backupFailed
	case len(view.Reasons) == 0:
		view.Health = backupHealthy
	}
	return nil
}

func (view *BackupView) skippedSinceLatest() bool {
	return len(view.Schedule.Skipped) > 0 && (view.Latest == nil ||
		view.Schedule.Skipped[0].RecordedAt.After(*view.Latest.FinishedAt))
}

// A drive may be put away between backups. That needs attention only when one is close.
func (view *BackupView) destinationNeedsAttention(now time.Time) bool {
	state, _ := view.Destination.Check["state"].(string)
	if state == "" || state == "READY" {
		return false
	}
	next := view.Schedule.NextRunAt
	return state != "DISCONNECTED" || next != nil && next.Sub(now) < 24*time.Hour
}

// History and detail ------------------------------------------------------------------

var backupHistoryFilters = map[string]string{
	"":            "true",
	"successful":  "state = 'COMPLETED'",
	"failed":      "state = 'FAILED'",
	"in_progress": "state NOT IN ('COMPLETED', 'FAILED', 'CANCELLED')",
}

const backupPageSize = 20

type BackupHistoryPage struct {
	Backups  []BackupRecord `json:"backups"`
	Total    int            `json:"total"`
	Page     int            `json:"page"`
	PageSize int            `json:"page_size"`
}

func (runner *CommandSyncRunner) backupHistory(ctx context.Context, filter, search string, page int) (BackupHistoryPage, error) {
	result := BackupHistoryPage{Backups: []BackupRecord{}, Page: page, PageSize: backupPageSize}
	condition := "WHERE " + backupHistoryFilters[filter] + ` AND ($1 = '' OR starts_with(job_id::text, lower($1))
		OR starts_with(coalesce(snapshot_id, ''), lower($1)) OR to_char(requested_at, 'YYYY-MM-DD') LIKE $1 || '%') `
	if err := runner.pool.QueryRow(ctx, "SELECT count(*) FROM football.backup_history "+condition, search).Scan(&result.Total); err != nil {
		return result, err
	}
	rows, err := runner.pool.Query(ctx, backupRecordSelect+condition+"ORDER BY requested_at DESC, job_id DESC LIMIT $2 OFFSET $3",
		search, backupPageSize, (page-1)*backupPageSize)
	if err != nil {
		return result, err
	}
	result.Backups, err = pgx.CollectRows(rows, scanBackupRecord)
	return result, err
}

type BackupAttempt struct {
	RunID        string     `json:"run_id"`
	Attempt      int        `json:"attempt"`
	Kind         string     `json:"kind"`
	FromStage    string     `json:"from_stage"`
	StartedAt    time.Time  `json:"started_at"`
	FinishedAt   *time.Time `json:"finished_at"`
	Outcome      *string    `json:"outcome"`
	ErrorCode    *string    `json:"error_code"`
	ErrorStage   *string    `json:"error_stage"`
	ErrorMessage *string    `json:"error_message"`
}

type BackupDetail struct {
	BackupRecord
	Job         *BackupJobView  `json:"job"`
	Attempts    []BackupAttempt `json:"attempts"`
	Events      []BackupEvent   `json:"events"`
	Destination map[string]any  `json:"destination"`
	// Verification holds the worker's public evidence for a completed backup.
	Verification map[string]any `json:"verification"`
	// RetentionReason is why the saved policy keeps this backup, or EXPIRED when the next
	// cleanup removes it. Null when no policy applies to it.
	RetentionReason *string `json:"retention_reason"`
}

// backupEvidence names the summary fields the page may show.
var backupEvidence = []string{
	"scope", "status", "verification_status", "verified_at", "captured_at", "snapshot_lsn",
	"postgres_version", "full_recovery", "unavailable_dependencies", "excluded_dependencies",
	"logical_bytes", "database_dump_bytes", "referenced_bytes", "data_added_bytes",
	"data_added_packed_bytes", "capture_seconds", "stage_timings", "manifest_sha256",
	"database_isolated", "globals_restored",
}

func (runner *CommandSyncRunner) backupDetail(ctx context.Context, id string) (BackupDetail, error) {
	detail := BackupDetail{Attempts: []BackupAttempt{}, Events: []BackupEvent{}}
	record, err := runner.backupRecord(ctx, "WHERE job_id = $1", id)
	if err != nil {
		return detail, err
	}
	if record == nil {
		return detail, errBackupNotFound
	}
	detail.BackupRecord = *record
	if detail.Verification, err = runner.backupVerificationFacts(ctx, id); err != nil || record.Source != "JOB" {
		return detail, err
	}
	job, err := scanBackupJob(runner.pool.QueryRow(ctx, backupJobSelect+"WHERE job_id = $1", id))
	if err != nil {
		return detail, err
	}
	detail.Job, detail.Destination = job.view(time.Now()), job.Destination
	if detail.Attempts, err = runner.backupAttempts(ctx, id); err != nil {
		return detail, err
	}
	if detail.Events, err = runner.backupEvents(ctx, "WHERE job_id = $1 ORDER BY event_id LIMIT 500", id); err != nil {
		return detail, err
	}
	detail.RetentionReason, err = runner.backupRetentionReason(ctx, id)
	return detail, err
}

func (runner *CommandSyncRunner) backupVerificationFacts(ctx context.Context, id string) (map[string]any, error) {
	var facts map[string]any
	err := runner.pool.QueryRow(ctx, `
		SELECT jsonb_object_agg(key, value) FROM (
			SELECT h.summary || jsonb_build_object(
				'manifest_sha256', coalesce(j.summary, r.summary)->'capture_evidence'->'manifest_sha256',
				'database_isolated', h.summary->'full_operating_restore_drill'->'database_isolated',
				'globals_restored', h.summary->'full_operating_restore_drill'->'global_role_restore'->'globals_applied') AS facts
			FROM football.backup_history h
			LEFT JOIN (SELECT job_id, summary FROM football.backup_jobs) j USING (job_id)
			LEFT JOIN (SELECT run_id, summary FROM football.product_sync_runs) r ON r.run_id = h.job_id
			WHERE h.job_id = $1 AND h.state = 'COMPLETED'
		) h, jsonb_each(facts) WHERE key = ANY($2) AND value <> 'null'`, id, backupEvidence).Scan(&facts)
	return facts, err
}

func (runner *CommandSyncRunner) backupAttempts(ctx context.Context, id string) ([]BackupAttempt, error) {
	rows, err := runner.pool.Query(ctx, `SELECT run_id::text, attempt, kind, from_stage, started_at, finished_at,
		outcome, error_code, error_stage, error_message FROM football.backup_attempts WHERE job_id = $1 ORDER BY attempt`, id)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, pgx.RowToStructByPos[BackupAttempt])
}

func (runner *CommandSyncRunner) backupRetentionReason(ctx context.Context, id string) (*string, error) {
	settings, err := runner.backupSettings(ctx)
	if err != nil || settings.Retention == nil || !settings.Retention.Enabled {
		return nil, err
	}
	plan, err := runner.backupRetentionPlan(ctx, *settings.Retention)
	for _, item := range plan {
		if item.ID == id {
			return &item.Reason, err
		}
	}
	return nil, err
}

type BackupRetentionItem struct {
	ID         string     `json:"id"`
	CapturedAt *time.Time `json:"captured_at"`
	Keep       bool       `json:"keep"`
	Reason     string     `json:"reason"`
}

// backupRetentionPlan applies a policy to the repository in use. The worker deletes by
// the same database function, so the preview and the cleanup cannot disagree.
func (runner *CommandSyncRunner) backupRetentionPlan(ctx context.Context, policy BackupRetention) ([]BackupRetentionItem, error) {
	rows, err := runner.pool.Query(ctx, `SELECT p.job_id::text, p.captured_at, p.keep, p.reason
		FROM (SELECT repository_id FROM football.backup_jobs WHERE state = 'COMPLETED' ORDER BY finished_at DESC LIMIT 1) j,
		     football.backup_retention_plan(j.repository_id, $1, $2, $3, $4) p`,
		policy.KeepLast, policy.KeepDaily, policy.KeepWeekly, policy.KeepMonthly)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, pgx.RowToStructByPos[BackupRetentionItem])
}

func (runner *CommandSyncRunner) saveBackupSchedule(ctx context.Context, schedule BackupSchedule, actor string) error {
	return runner.saveBackupSetting(ctx, "SCHEDULE_CHANGED", actor, schedule, func(ctx context.Context, tx pgx.Tx, encoded []byte) error {
		var next *time.Time
		if at, ok := schedule.next(time.Now()); ok {
			next = &at
		}
		_, err := tx.Exec(ctx, `UPDATE football.backup_settings SET schedule = $1, next_run_at = $2,
			updated_at = clock_timestamp()`, encoded, next)
		return err
	})
}

func (runner *CommandSyncRunner) saveBackupRetention(ctx context.Context, retention BackupRetention, actor string) error {
	return runner.saveBackupSetting(ctx, "RETENTION_CHANGED", actor, retention, func(ctx context.Context, tx pgx.Tx, encoded []byte) error {
		_, err := tx.Exec(ctx, "UPDATE football.backup_settings SET retention = $1, updated_at = clock_timestamp()", encoded)
		return err
	})
}

func (runner *CommandSyncRunner) saveBackupSetting(
	ctx context.Context, event, actor string, value any, save func(context.Context, pgx.Tx, []byte) error,
) error {
	encoded, err := json.Marshal(value)
	if err != nil {
		return fmt.Errorf("encode backup setting: %w", err)
	}
	return runner.changeBackupSettings(ctx, func(ctx context.Context, tx pgx.Tx) error {
		if err := save(ctx, tx, encoded); err != nil {
			return err
		}
		return recordBackupEvent(ctx, tx, nil, event, actor, map[string]any{"saved": value})
	})
}
