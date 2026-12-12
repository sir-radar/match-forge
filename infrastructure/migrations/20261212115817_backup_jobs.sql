-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds four backup tables, one view and one read-only function. No existing table, constraint, trigger, function or row changes; the previous build neither reads nor writes the new objects and its MANUAL_BACKUP runs stay visible through the view."}
-- +goose Up

-- One row per logical backup. Each execution is a MANUAL_BACKUP sync run, recorded
-- in backup_attempts: pausing, an API restart or a retry ends one attempt and starts
-- another on the same job, from the job's checkpoint.
CREATE TABLE football.backup_jobs (
    job_id uuid PRIMARY KEY,
    trigger text NOT NULL CHECK (trigger IN ('MANUAL', 'SCHEDULED')),
    state text NOT NULL DEFAULT 'QUEUED' CHECK (state IN (
        'QUEUED', 'RUNNING', 'PAUSING', 'PAUSED', 'CANCELLING', 'CANCELLED', 'FAILED', 'COMPLETED')),
    stage text NOT NULL DEFAULT 'PREPARING' CHECK (stage IN (
        'PREPARING', 'CAPTURING', 'UPLOADING', 'VERIFYING', 'RESTORING', 'FINALISING')),
    scope text NOT NULL CHECK (scope IN ('FULL_RECOVERY', 'GOVERNED_SCOPE', 'RECOVERABLE_ONLY')),
    unavailable_sha256 text NOT NULL DEFAULT '',
    governed_sha256 text NOT NULL DEFAULT '',
    -- Non-secret description of the destination the job writes to.
    destination jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(destination) = 'object'),
    -- Progress. NULL means not measured. sequence grows with every write, so a reader
    -- can drop an update that arrives out of order.
    sequence bigint NOT NULL DEFAULT 0,
    stage_progress double precision CHECK (stage_progress BETWEEN 0 AND 1),
    overall_progress double precision NOT NULL DEFAULT 0 CHECK (overall_progress BETWEEN 0 AND 1),
    progress_is_estimated boolean NOT NULL DEFAULT true,
    detail text,
    bytes_processed bigint CHECK (bytes_processed >= 0),
    bytes_total bigint CHECK (bytes_total >= 0),
    bytes_uploaded bigint CHECK (bytes_uploaded >= 0),
    bytes_per_second double precision CHECK (bytes_per_second >= 0),
    remaining_seconds bigint CHECK (remaining_seconds >= 0),
    -- What a new attempt can reuse. Written only after the work it names is durable.
    checkpoint jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(checkpoint) = 'object'),
    current_run_id uuid,
    attempt_kind text NOT NULL DEFAULT 'START' CHECK (attempt_kind IN ('START', 'RESUME', 'RECOVER', 'RETRY')),
    automatic_retries integer NOT NULL DEFAULT 0 CHECK (automatic_retries >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    waiting_reason text,
    error_code text,
    error_stage text,
    error_message text,
    snapshot_id text CHECK (snapshot_id ~ '^[0-9a-f]{64}$'),
    repository_id text,
    summary jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(summary) = 'object'),
    protected boolean NOT NULL DEFAULT false,
    expired_at timestamptz,
    requested_by text NOT NULL CHECK (btrim(requested_by) <> ''),
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    heartbeat_at timestamptz,
    paused_at timestamptz,
    finished_at timestamptz,
    CHECK ((state = 'PAUSED') = (paused_at IS NOT NULL)),
    CHECK ((state IN ('CANCELLED', 'FAILED', 'COMPLETED')) = (finished_at IS NOT NULL)),
    CHECK ((state = 'COMPLETED') = (overall_progress = 1)),
    CHECK (state <> 'COMPLETED' OR snapshot_id IS NOT NULL),
    CHECK (state <> 'FAILED' OR error_code IS NOT NULL),
    CHECK (expired_at IS NULL OR NOT protected)
);

-- At most one unfinished backup, across API processes. A paused job counts: it holds
-- staged files that a second backup would compete with for disk space.
CREATE UNIQUE INDEX backup_jobs_one_unfinished ON football.backup_jobs ((true))
    WHERE state IN ('QUEUED', 'RUNNING', 'PAUSING', 'PAUSED', 'CANCELLING');
CREATE INDEX backup_jobs_requested_idx ON football.backup_jobs (requested_at DESC, job_id DESC);

CREATE TABLE football.backup_attempts (
    run_id uuid PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES football.backup_jobs (job_id),
    attempt integer NOT NULL CHECK (attempt > 0),
    kind text NOT NULL CHECK (kind IN ('START', 'RESUME', 'RECOVER', 'RETRY')),
    from_stage text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    outcome text CHECK (outcome IN ('COMPLETED', 'PAUSED', 'CANCELLED', 'INTERRUPTED', 'FAILED')),
    error_code text,
    error_stage text,
    error_message text,
    UNIQUE (job_id, attempt),
    CHECK ((finished_at IS NULL) = (outcome IS NULL))
);

-- Append-only timeline and audit trail, including settings changes (job_id NULL).
CREATE TABLE football.backup_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id uuid REFERENCES football.backup_jobs (job_id),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind text NOT NULL CHECK (btrim(kind) <> ''),
    stage text,
    actor text NOT NULL CHECK (btrim(actor) <> ''),
    detail jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(detail) = 'object')
);
CREATE INDEX backup_events_job_idx ON football.backup_events (job_id, event_id);

-- One row. Without it the storage policy's backup interval still applies and nothing expires.
CREATE TABLE football.backup_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    schedule jsonb CHECK (jsonb_typeof(schedule) = 'object'),
    next_run_at timestamptz,
    retention jsonb CHECK (jsonb_typeof(retention) = 'object'),
    last_cleanup jsonb CHECK (jsonb_typeof(last_cleanup) = 'object'),
    destination_check jsonb CHECK (jsonb_typeof(destination_check) = 'object'),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Backup history: jobs, plus the MANUAL_BACKUP runs recorded before jobs existed.
CREATE VIEW football.backup_history AS
SELECT j.job_id, 'JOB'::text AS source, j.trigger, j.state, j.scope, j.requested_at,
       j.started_at, j.finished_at, j.snapshot_id, j.protected, j.expired_at, j.error_code,
       j.error_message, j.summary
FROM football.backup_jobs j
UNION ALL
SELECT r.run_id, 'LEGACY', 'MANUAL',
       CASE r.status WHEN 'SUCCEEDED' THEN 'COMPLETED' ELSE r.status END,
       r.parameters->>'scope', r.requested_at, r.started_at, r.finished_at,
       r.summary->>'snapshot_id', false, NULL::timestamptz,
       CASE WHEN r.status = 'FAILED' THEN coalesce(r.summary->>'state', 'FAILED') END,
       CASE WHEN r.status = 'FAILED' THEN coalesce(r.summary->>'message', 'Backup did not finish.') END,
       coalesce(r.summary, '{}'::jsonb) - 'errors' - 'capture_evidence'
FROM football.product_sync_runs r
WHERE r.sync_type = 'MANUAL_BACKUP' AND NOT r.parameters ? 'backup_job_id';

-- The one retention rule, used by both the Admin preview and the worker that deletes.
-- A backup is kept when it is protected, the newest verified backup of its scope, among
-- the latest keep_last, or the newest of one of the latest days, ISO weeks or months
-- (UTC). Backups this function does not return are never deleted.
-- +goose StatementBegin
CREATE FUNCTION football.backup_retention_plan(
    repository text, keep_last integer, keep_daily integer, keep_weekly integer, keep_monthly integer
) RETURNS TABLE (job_id uuid, snapshot_id text, captured_at timestamptz, keep boolean, reason text)
LANGUAGE sql STABLE SET timezone = 'UTC' AS $$
    WITH point AS (
        SELECT j.job_id, j.snapshot_id, j.scope, j.protected,
               (j.summary->>'captured_at')::timestamptz AS at
        FROM football.backup_jobs j
        WHERE j.state = 'COMPLETED' AND j.expired_at IS NULL AND j.repository_id = repository
    ), ranked AS (
        SELECT p.*,
               row_number() OVER (ORDER BY at DESC, p.job_id) AS newest,
               row_number() OVER (PARTITION BY scope ORDER BY at DESC, p.job_id) AS newest_in_scope,
               row_number() OVER (PARTITION BY date_trunc('day', at) ORDER BY at DESC, p.job_id) AS in_day,
               row_number() OVER (PARTITION BY date_trunc('week', at) ORDER BY at DESC, p.job_id) AS in_week,
               row_number() OVER (PARTITION BY date_trunc('month', at) ORDER BY at DESC, p.job_id) AS in_month,
               dense_rank() OVER (ORDER BY date_trunc('day', at) DESC) AS day_rank,
               dense_rank() OVER (ORDER BY date_trunc('week', at) DESC) AS week_rank,
               dense_rank() OVER (ORDER BY date_trunc('month', at) DESC) AS month_rank
        FROM point p
    ), judged AS (
        SELECT r.*, CASE
            WHEN protected THEN 'PROTECTED'
            WHEN newest_in_scope = 1 THEN 'LAST_VERIFIED'
            WHEN newest <= keep_last THEN 'LATEST'
            WHEN in_day = 1 AND day_rank <= keep_daily THEN 'DAILY'
            WHEN in_week = 1 AND week_rank <= keep_weekly THEN 'WEEKLY'
            WHEN in_month = 1 AND month_rank <= keep_monthly THEN 'MONTHLY'
        END AS why
        FROM ranked r
    )
    SELECT judged.job_id, judged.snapshot_id, at, why IS NOT NULL, coalesce(why, 'EXPIRED')
    FROM judged ORDER BY at DESC, judged.job_id
$$;
-- +goose StatementEnd

-- +goose Down
DROP FUNCTION football.backup_retention_plan(text, integer, integer, integer, integer);
DROP VIEW football.backup_history;
DROP TABLE football.backup_settings;
DROP TABLE football.backup_events;
DROP TABLE football.backup_attempts;
DROP TABLE football.backup_jobs;
