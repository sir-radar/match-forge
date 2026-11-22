-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Schema only: adds the historical recovery run ledger (one row per one-time comprehensive recovery, with per-stage checkpoints and before/after gap inventories). No existing rows change and earlier builds never read it."}
-- +goose Up
-- One-time comprehensive historical recovery (#471). A run records its gap
-- inventory before and after, its dry-run plan and a checkpoint per stage, so an
-- interrupted run resumes at its first unfinished stage. Exactly one run of a
-- kind may complete; a later request reports that run instead of repeating it.
CREATE TABLE football.historical_recovery_runs (
    run_id uuid PRIMARY KEY DEFAULT uuidv7(),
    kind text NOT NULL CHECK (kind ~ '^[A-Z][A-Z0-9_]*$'),
    status text NOT NULL CHECK (status IN ('PLANNED','RUNNING','COMPLETED','FAILED')),
    stages jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(stages) = 'object'),
    inventory_before jsonb,
    plan jsonb,
    inventory_after jsonb,
    error text,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    started_at timestamptz,
    finished_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK (status <> 'COMPLETED' OR (finished_at IS NOT NULL AND inventory_after IS NOT NULL))
);
CREATE UNIQUE INDEX historical_recovery_runs_once_idx
    ON football.historical_recovery_runs (kind) WHERE status = 'COMPLETED';
CREATE UNIQUE INDEX historical_recovery_runs_open_idx
    ON football.historical_recovery_runs (kind) WHERE status IN ('PLANNED','RUNNING','FAILED');

-- +goose Down
DROP TABLE football.historical_recovery_runs;
