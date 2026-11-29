-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Makes the two functions that maintain football.native_identity_states owner-defined (SECURITY DEFINER, fixed search_path). The scoped runtime roles have no write grant on that table, so every mapping-decision insert failed with permission denied; this restores provider sync for every build. No table or data changes."}
-- +goose Up
-- V3 R08_ID follow-up: native_identity_states is maintained by a trigger on every
-- mapping decision. The trigger ran as the inserting runtime role (matchforge_worker),
-- which has no write grant on the state table, so FOTMOB_SYNC failed with
-- "permission denied for table native_identity_states". Routine-maintained tables are
-- written through owner-defined routines with a fixed search_path (ADR 0006).
ALTER FUNCTION football.refresh_native_identity_state(text, text)
    SECURITY DEFINER SET search_path = pg_catalog, football;
ALTER FUNCTION football.refresh_native_identity_state_trigger()
    SECURITY DEFINER SET search_path = pg_catalog, football;
REVOKE ALL ON FUNCTION football.refresh_native_identity_state(text, text) FROM PUBLIC;

-- +goose Down
GRANT EXECUTE ON FUNCTION football.refresh_native_identity_state(text, text) TO PUBLIC;
ALTER FUNCTION football.refresh_native_identity_state_trigger() SECURITY INVOKER RESET search_path;
ALTER FUNCTION football.refresh_native_identity_state(text, text) SECURITY INVOKER RESET search_path;
