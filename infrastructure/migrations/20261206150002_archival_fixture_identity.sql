-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Archival identity retention for governed fixture deletion (#883, AUTHORIZE_AUTOMATED_GOVERNED_DUPLICATE_DELETION_V1). Ten evidence and publication references (product_provider_mapping_decisions.candidate_fixture_id, fixture_statistic_observations.fixture_id, fixture_statistic_decisions.fixture_id, official_result_decisions.fixture_id, product_result_review_cases.fixture_id, product_context_snapshots.fixture_id, product_forecasts.fixture_id, external_predictions.fixture_id, external_prediction_bindings.fixture_id, external_prediction_context_matches.fixture_id) pinned 43,000 consolidated duplicate copies. Their foreign keys are replaced by two guards that keep the same invariant and add the tombstone: a new or changed evidence row must reference a live fixture (as before), and a fixture row is deleted only when every evidence row that references it resolves through its football.deleted_fixtures tombstone to the survivor. No evidence row changes. The previous build never deletes a fixture and inserts only live references, so it is unaffected."}
-- +goose Up

-- +goose StatementBegin
-- New or changed evidence names a live fixture, exactly as the foreign key did.
-- TG_ARGV: the column, then the referenced table (matches or product_fixtures).
-- SECURITY DEFINER: a row lock needs UPDATE on the fixture table, which an evidence
-- writer may not hold; the function locks only the one referenced row.
CREATE FUNCTION football.require_live_fixture_reference() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    v_id uuid := (to_jsonb(NEW) ->> TG_ARGV[0])::uuid;
    v_found boolean;
BEGIN
    IF v_id IS NULL THEN
        RETURN NEW;
    END IF;
    -- FOR KEY SHARE, as the foreign key did: a concurrent delete waits for this row.
    IF TG_ARGV[1] = 'matches' THEN
        PERFORM 1 FROM football.matches WHERE id = v_id FOR KEY SHARE;
    ELSE
        PERFORM 1 FROM football.product_fixtures WHERE fixture_id = v_id FOR KEY SHARE;
    END IF;
    v_found := FOUND;
    IF NOT v_found THEN
        RAISE EXCEPTION '%.% % is not a live fixture', TG_TABLE_NAME, TG_ARGV[0], v_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    RETURN NEW;
END;
$$;

-- A fixture row with evidence is deleted only after its tombstone: the evidence then
-- resolves through football.live_fixture_id() to the survivor.
CREATE FUNCTION football.require_fixture_tombstone() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    v_id uuid := (to_jsonb(OLD) ->> CASE TG_TABLE_NAME WHEN 'matches' THEN 'id'
                                                       ELSE 'fixture_id' END)::uuid;
BEGIN
    IF EXISTS (SELECT 1 FROM football.deleted_fixtures WHERE fixture_id = v_id) THEN
        RETURN OLD;
    END IF;
    IF TG_TABLE_NAME = 'matches' AND (
        EXISTS (SELECT 1 FROM football.fixture_statistic_observations WHERE fixture_id = v_id)
        OR EXISTS (SELECT 1 FROM football.fixture_statistic_decisions WHERE fixture_id = v_id)
        OR EXISTS (SELECT 1 FROM football.product_result_review_cases WHERE fixture_id = v_id))
    OR TG_TABLE_NAME = 'product_fixtures' AND (
        EXISTS (SELECT 1 FROM football.product_provider_mapping_decisions
                WHERE candidate_fixture_id = v_id)
        OR EXISTS (SELECT 1 FROM football.official_result_decisions WHERE fixture_id = v_id)
        OR EXISTS (SELECT 1 FROM football.product_context_snapshots WHERE fixture_id = v_id)
        OR EXISTS (SELECT 1 FROM football.product_forecasts WHERE fixture_id = v_id)
        OR EXISTS (SELECT 1 FROM football.external_predictions WHERE fixture_id = v_id)
        OR EXISTS (SELECT 1 FROM football.external_prediction_bindings WHERE fixture_id = v_id)
        OR EXISTS (SELECT 1 FROM football.external_prediction_context_matches
                   WHERE fixture_id = v_id))
    THEN
        RAISE EXCEPTION 'fixture % has append-only evidence and no tombstone', v_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    RETURN OLD;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER matches_require_fixture_tombstone BEFORE DELETE ON football.matches
    FOR EACH ROW EXECUTE FUNCTION football.require_fixture_tombstone();
CREATE TRIGGER product_fixtures_require_fixture_tombstone BEFORE DELETE
    ON football.product_fixtures
    FOR EACH ROW EXECUTE FUNCTION football.require_fixture_tombstone();

CREATE TRIGGER mapping_decisions_live_candidate_fixture
    BEFORE INSERT OR UPDATE OF candidate_fixture_id ON football.product_provider_mapping_decisions
    FOR EACH ROW EXECUTE FUNCTION
        football.require_live_fixture_reference('candidate_fixture_id', 'product_fixtures');
CREATE TRIGGER statistic_observations_live_fixture
    BEFORE INSERT OR UPDATE OF fixture_id ON football.fixture_statistic_observations
    FOR EACH ROW EXECUTE FUNCTION football.require_live_fixture_reference('fixture_id', 'matches');
CREATE TRIGGER statistic_decisions_live_fixture
    BEFORE INSERT OR UPDATE OF fixture_id ON football.fixture_statistic_decisions
    FOR EACH ROW EXECUTE FUNCTION football.require_live_fixture_reference('fixture_id', 'matches');
CREATE TRIGGER official_result_decisions_live_fixture
    BEFORE INSERT OR UPDATE OF fixture_id ON football.official_result_decisions
    FOR EACH ROW EXECUTE FUNCTION
        football.require_live_fixture_reference('fixture_id', 'product_fixtures');
CREATE TRIGGER result_review_cases_live_fixture
    BEFORE INSERT OR UPDATE OF fixture_id ON football.product_result_review_cases
    FOR EACH ROW EXECUTE FUNCTION football.require_live_fixture_reference('fixture_id', 'matches');
CREATE TRIGGER context_snapshots_live_fixture
    BEFORE INSERT OR UPDATE OF fixture_id ON football.product_context_snapshots
    FOR EACH ROW EXECUTE FUNCTION
        football.require_live_fixture_reference('fixture_id', 'product_fixtures');

CREATE TRIGGER product_forecasts_live_fixture
    BEFORE INSERT OR UPDATE OF fixture_id ON football.product_forecasts
    FOR EACH ROW EXECUTE FUNCTION
        football.require_live_fixture_reference('fixture_id', 'product_fixtures');
CREATE TRIGGER external_predictions_live_fixture
    BEFORE INSERT OR UPDATE OF fixture_id ON football.external_predictions
    FOR EACH ROW EXECUTE FUNCTION
        football.require_live_fixture_reference('fixture_id', 'product_fixtures');
CREATE TRIGGER external_prediction_bindings_live_fixture
    BEFORE INSERT OR UPDATE OF fixture_id ON football.external_prediction_bindings
    FOR EACH ROW EXECUTE FUNCTION
        football.require_live_fixture_reference('fixture_id', 'product_fixtures');
CREATE TRIGGER external_prediction_context_matches_live_fixture
    BEFORE INSERT OR UPDATE OF fixture_id ON football.external_prediction_context_matches
    FOR EACH ROW EXECUTE FUNCTION
        football.require_live_fixture_reference('fixture_id', 'product_fixtures');

-- The guards above replace these keys in the same transaction.
ALTER TABLE football.product_provider_mapping_decisions
    DROP CONSTRAINT product_provider_mapping_decisions_candidate_fixture_id_fkey;
ALTER TABLE football.fixture_statistic_observations
    DROP CONSTRAINT fixture_statistic_observations_fixture_id_fkey;
ALTER TABLE football.fixture_statistic_decisions
    DROP CONSTRAINT fixture_statistic_decisions_fixture_id_fkey;
ALTER TABLE football.official_result_decisions
    DROP CONSTRAINT official_result_decisions_fixture_id_fkey;
ALTER TABLE football.product_result_review_cases
    DROP CONSTRAINT product_result_review_cases_fixture_id_fkey;
ALTER TABLE football.product_context_snapshots
    DROP CONSTRAINT product_context_snapshots_fixture_id_fkey;
ALTER TABLE football.product_forecasts DROP CONSTRAINT product_forecasts_fixture_id_fkey;
ALTER TABLE football.external_predictions DROP CONSTRAINT external_predictions_fixture_id_fkey;
ALTER TABLE football.external_prediction_bindings
    DROP CONSTRAINT external_prediction_bindings_fixture_id_fkey;
ALTER TABLE football.external_prediction_context_matches
    DROP CONSTRAINT external_prediction_context_matches_fixture_id_fkey;

-- +goose Down

-- NOT VALID: evidence of an archived (deleted) copy keeps its tombstoned ID; new rows
-- are checked as before.
ALTER TABLE football.product_provider_mapping_decisions
    ADD CONSTRAINT product_provider_mapping_decisions_candidate_fixture_id_fkey
    FOREIGN KEY (candidate_fixture_id) REFERENCES football.product_fixtures (fixture_id) NOT VALID;
ALTER TABLE football.fixture_statistic_observations
    ADD CONSTRAINT fixture_statistic_observations_fixture_id_fkey
    FOREIGN KEY (fixture_id) REFERENCES football.matches (id) NOT VALID;
ALTER TABLE football.fixture_statistic_decisions
    ADD CONSTRAINT fixture_statistic_decisions_fixture_id_fkey
    FOREIGN KEY (fixture_id) REFERENCES football.matches (id) NOT VALID;
ALTER TABLE football.official_result_decisions
    ADD CONSTRAINT official_result_decisions_fixture_id_fkey
    FOREIGN KEY (fixture_id) REFERENCES football.product_fixtures (fixture_id) NOT VALID;
ALTER TABLE football.product_result_review_cases
    ADD CONSTRAINT product_result_review_cases_fixture_id_fkey
    FOREIGN KEY (fixture_id) REFERENCES football.matches (id) NOT VALID;
ALTER TABLE football.product_context_snapshots
    ADD CONSTRAINT product_context_snapshots_fixture_id_fkey
    FOREIGN KEY (fixture_id) REFERENCES football.product_fixtures (fixture_id) NOT VALID;

ALTER TABLE football.product_forecasts ADD CONSTRAINT product_forecasts_fixture_id_fkey
    FOREIGN KEY (fixture_id) REFERENCES football.product_fixtures (fixture_id) NOT VALID;
ALTER TABLE football.external_predictions ADD CONSTRAINT external_predictions_fixture_id_fkey
    FOREIGN KEY (fixture_id) REFERENCES football.product_fixtures (fixture_id) NOT VALID;
ALTER TABLE football.external_prediction_bindings
    ADD CONSTRAINT external_prediction_bindings_fixture_id_fkey
    FOREIGN KEY (fixture_id) REFERENCES football.product_fixtures (fixture_id) NOT VALID;
ALTER TABLE football.external_prediction_context_matches
    ADD CONSTRAINT external_prediction_context_matches_fixture_id_fkey
    FOREIGN KEY (fixture_id) REFERENCES football.product_fixtures (fixture_id) NOT VALID;

DROP TRIGGER external_prediction_context_matches_live_fixture
    ON football.external_prediction_context_matches;
DROP TRIGGER external_prediction_bindings_live_fixture ON football.external_prediction_bindings;
DROP TRIGGER external_predictions_live_fixture ON football.external_predictions;
DROP TRIGGER product_forecasts_live_fixture ON football.product_forecasts;
DROP TRIGGER context_snapshots_live_fixture ON football.product_context_snapshots;
DROP TRIGGER result_review_cases_live_fixture ON football.product_result_review_cases;
DROP TRIGGER official_result_decisions_live_fixture ON football.official_result_decisions;
DROP TRIGGER statistic_decisions_live_fixture ON football.fixture_statistic_decisions;
DROP TRIGGER statistic_observations_live_fixture ON football.fixture_statistic_observations;
DROP TRIGGER mapping_decisions_live_candidate_fixture ON football.product_provider_mapping_decisions;
DROP TRIGGER product_fixtures_require_fixture_tombstone ON football.product_fixtures;
DROP TRIGGER matches_require_fixture_tombstone ON football.matches;
DROP FUNCTION football.require_fixture_tombstone();
DROP FUNCTION football.require_live_fixture_reference();
