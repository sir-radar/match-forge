-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Creates one new table for lifecycle cleanup run reports with the existing append-only trigger function; no existing table, row or function changes. The previous build never reads or writes the table."}
-- +goose Up
-- One immutable report per five-hour cleanup check that selected work, and per
-- dry run. The plan lists the resources selected for deletion in priority order,
-- eligible resources deferred by the per-run limit, excluded resources with their
-- reasons (dry runs only), estimated savings and, for executed runs, each outcome
-- and the bytes verified as reclaimed.

CREATE TABLE football.storage_lifecycle_runs (
 run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 run_trigger text NOT NULL CHECK (run_trigger IN ('SCHEDULED','MANUAL_DRY_RUN')),
 dry_run boolean NOT NULL,
 planned_at timestamptz NOT NULL,
 finished_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 pressure boolean NOT NULL,
 host_free_bytes bigint CHECK (host_free_bytes>=0),
 selected_count integer NOT NULL CHECK (selected_count>=0),
 deferred_count integer NOT NULL CHECK (deferred_count>=0),
 excluded_count integer NOT NULL CHECK (excluded_count>=0),
 estimated_bytes bigint NOT NULL CHECK (estimated_bytes>=0),
 deleted_count integer NOT NULL CHECK (deleted_count>=0),
 failed_count integer NOT NULL CHECK (failed_count>=0),
 reclaimed_bytes bigint NOT NULL CHECK (reclaimed_bytes>=0),
 recorded_by text NOT NULL CHECK (length(recorded_by) BETWEEN 1 AND 512),
 plan jsonb NOT NULL CHECK (jsonb_typeof(plan)='object'),
 CHECK (NOT dry_run OR (deleted_count=0 AND failed_count=0 AND reclaimed_bytes=0)),
 CHECK (run_trigger<>'MANUAL_DRY_RUN' OR dry_run)
);
CREATE TRIGGER storage_lifecycle_runs_immutable BEFORE UPDATE OR DELETE ON football.storage_lifecycle_runs
 FOR EACH ROW EXECUTE FUNCTION football.storage_append_only();

-- +goose Down
DROP TABLE football.storage_lifecycle_runs;
