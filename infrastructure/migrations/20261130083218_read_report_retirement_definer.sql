-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "The read-report retirement routines added by 20261130064337 ran as the calling worker role, which holds no grant on read_report_retirement_state, work_attempt_metric_rollups or the report and work-item deletes, so every scheduled PUBLIC_REPORTS run since d334be08 ended with 'permission denied for table read_report_retirement_state' and retired nothing. Routine-maintained tables are written through owner-defined routines with a fixed search_path (ADR 0006, as in 20261129010950). No table or data changes."}
-- +goose Up
ALTER FUNCTION football.retire_redundant_read_reports(text, integer)
    SECURITY DEFINER SET search_path = pg_catalog, football;
ALTER FUNCTION football.retire_redundant_read_reports_step(integer)
    SECURITY DEFINER SET search_path = pg_catalog, football;
REVOKE ALL ON FUNCTION football.retire_redundant_read_reports(text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.retire_redundant_read_reports_step(integer) FROM PUBLIC;

-- +goose Down
ALTER FUNCTION football.retire_redundant_read_reports_step(integer) SECURITY INVOKER RESET search_path;
ALTER FUNCTION football.retire_redundant_read_reports(text, integer) SECURITY INVOKER RESET search_path;
GRANT EXECUTE ON FUNCTION football.retire_redundant_read_reports(text, integer) TO PUBLIC;
GRANT EXECUTE ON FUNCTION football.retire_redundant_read_reports_step(integer) TO PUBLIC;
