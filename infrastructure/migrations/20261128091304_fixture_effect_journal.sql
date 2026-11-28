-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds an append-only journal filled by an AFTER UPDATE trigger on product_fixtures. Writers and readers are unchanged; the previous build's updates are journalled the same way."}
-- +goose Up
-- V3 R05: every applied change to a fixture's schedule, lifecycle or result is
-- journalled once, whichever writer made it, with the writer's identity.
CREATE TABLE football.product_fixture_effects (
    effect_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    fixture_id uuid NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    transaction_id xid8 NOT NULL DEFAULT pg_current_xact_id(),
    writer_role text NOT NULL DEFAULT session_user,
    writer_application text NOT NULL DEFAULT current_setting('application_name'),
    sync_run_id text DEFAULT nullif(current_setting('matchforge.sync_run_id', true), ''),
    old_status text,
    new_status text,
    old_kickoff_at timestamptz,
    new_kickoff_at timestamptz,
    old_home_score integer,
    new_home_score integer,
    old_away_score integer,
    new_away_score integer,
    old_score_basis text,
    new_score_basis text
);
CREATE INDEX product_fixture_effects_fixture_idx
    ON football.product_fixture_effects (fixture_id, effect_id);

-- +goose StatementBegin
CREATE FUNCTION football.journal_product_fixture_effect() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.product_fixture_effects
        (fixture_id, old_status, new_status, old_kickoff_at, new_kickoff_at,
         old_home_score, new_home_score, old_away_score, new_away_score,
         old_score_basis, new_score_basis)
    VALUES (NEW.fixture_id, OLD.status, NEW.status, OLD.kickoff_at, NEW.kickoff_at,
            OLD.home_score, NEW.home_score, OLD.away_score, NEW.away_score,
            OLD.result_score_basis, NEW.result_score_basis);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.journal_product_fixture_effect() FROM PUBLIC;

CREATE TRIGGER product_fixture_effects_journal
    AFTER UPDATE OF status, kickoff_at, home_score, away_score, result_score_basis
    ON football.product_fixtures
    FOR EACH ROW
    WHEN ((OLD.status, OLD.kickoff_at, OLD.home_score, OLD.away_score, OLD.result_score_basis)
          IS DISTINCT FROM
          (NEW.status, NEW.kickoff_at, NEW.home_score, NEW.away_score, NEW.result_score_basis))
    EXECUTE FUNCTION football.journal_product_fixture_effect();

-- +goose StatementBegin
CREATE FUNCTION football.product_fixture_effects_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'product_fixture_effects is append-only';
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER product_fixture_effects_immutable
    BEFORE UPDATE OR DELETE ON football.product_fixture_effects
    FOR EACH ROW EXECUTE FUNCTION football.product_fixture_effects_append_only();
CREATE TRIGGER product_fixture_effects_no_truncate
    BEFORE TRUNCATE ON football.product_fixture_effects
    FOR EACH STATEMENT EXECUTE FUNCTION football.product_fixture_effects_append_only();

-- +goose Down
DROP TRIGGER product_fixture_effects_journal ON football.product_fixtures;
DROP TABLE football.product_fixture_effects;
DROP FUNCTION football.product_fixture_effects_append_only();
DROP FUNCTION football.journal_product_fixture_effect();
