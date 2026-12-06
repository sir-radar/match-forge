-- matchforge-release: {"effect":"BEHAVIOR_CHANGE","previous_build_compatible":true,"reason":"Runs the successor refresh trigger as its owner (SECURITY DEFINER, search_path pg_catalog, pg_temp). config/v3-ownership-matrix.json marks product_fixture_successors direct_writes false, so the worker holds no write on it; since 20261206043000 every worker write to fixture_identity_resolutions (same-day rule, cross-kickoff sweep, Mark as Duplicate, Resolve Duplicates) failed with permission denied in the trigger. Function attributes only; no table or row changes."}
-- +goose Up
ALTER FUNCTION football.refresh_fixture_successors_on_resolution()
    SECURITY DEFINER SET search_path = pg_catalog, pg_temp;

-- +goose Down
ALTER FUNCTION football.refresh_fixture_successors_on_resolution()
    SECURITY INVOKER RESET search_path;
