-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds standalone football.resolution_backlog_remediation_state checkpoint table for cross-run backlog remediation progress."}
-- +goose Up

CREATE TABLE IF NOT EXISTS football.resolution_backlog_remediation_state (
    step_name text PRIMARY KEY CHECK (btrim(step_name) <> ''),
    cursor_key text,
    last_run_at timestamptz,
    last_completed_at timestamptz,
    processed_count bigint NOT NULL DEFAULT 0 CHECK (processed_count >= 0),
    completed_count bigint NOT NULL DEFAULT 0 CHECK (completed_count >= 0),
    skipped_count bigint NOT NULL DEFAULT 0 CHECK (skipped_count >= 0),
    failed_count bigint NOT NULL DEFAULT 0 CHECK (failed_count >= 0),
    last_error text,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- +goose Down

DROP TABLE IF EXISTS football.resolution_backlog_remediation_state;
