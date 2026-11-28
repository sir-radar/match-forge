-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds triggers that refuse changing or deleting a COMPLETED recovery ledger row. The recovery code never writes a run after it completes, so every build keeps working."}
-- +goose Up
-- V3 R08: a completed one-time recovery (for example COMPREHENSIVE_HISTORY_471,
-- the #486 ledger) is a record of what was done. It cannot be edited, deleted or
-- truncated away; open runs keep their resumable checkpoints.
-- +goose StatementBegin
CREATE FUNCTION football.guard_completed_recovery_run() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        IF EXISTS (SELECT 1 FROM football.historical_recovery_runs WHERE status = 'COMPLETED') THEN
            RAISE EXCEPTION 'completed recovery runs are permanent records';
        END IF;
        RETURN NULL;
    END IF;
    IF OLD.status = 'COMPLETED' THEN
        RAISE EXCEPTION 'completed recovery run % is a permanent record', OLD.kind;
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER historical_recovery_runs_completed_immutable
BEFORE UPDATE OR DELETE ON football.historical_recovery_runs
FOR EACH ROW EXECUTE FUNCTION football.guard_completed_recovery_run();
CREATE TRIGGER historical_recovery_runs_no_truncate
BEFORE TRUNCATE ON football.historical_recovery_runs
FOR EACH STATEMENT EXECUTE FUNCTION football.guard_completed_recovery_run();

-- +goose Down
DROP TRIGGER historical_recovery_runs_no_truncate ON football.historical_recovery_runs;
DROP TRIGGER historical_recovery_runs_completed_immutable ON football.historical_recovery_runs;
DROP FUNCTION football.guard_completed_recovery_run();
