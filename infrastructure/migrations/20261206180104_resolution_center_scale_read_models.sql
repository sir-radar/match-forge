-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds descending timestamp indexes on the six Resolution Center history sources and a read model holding each provider native's latest fixture observation, maintained by an owner-defined (SECURITY DEFINER) trigger on observation insert, update of its identity, time or fixture, and delete, then backfilled (about 170,000 rows from 630,000 observations). Observations are unchanged; the previous build's writes succeed and only also maintain the read model, and the previous build never reads it. Building the decisions index blocks decision inserts for about 20 s."}
-- +goose Up

-- Resolution Center at production scale (1.1M reviewed natives on a restored copy):
-- the fixtures page found each reviewed native's latest observation per request,
-- 36 s of index probes plus an 18 s sort, and History sorted 4.5M audit rows for
-- every page. This read model keeps the latest observation per native; the indexes
-- let History merge its sources newest first.

CREATE INDEX product_provider_mapping_decisions_created_idx
    ON football.product_provider_mapping_decisions (created_at DESC);
CREATE INDEX fixture_identity_resolutions_created_idx
    ON football.fixture_identity_resolutions (created_at DESC);
CREATE INDEX product_identity_admissions_decided_idx
    ON football.product_identity_admissions (decided_at DESC);
CREATE INDEX resolution_review_events_recorded_idx
    ON football.resolution_review_events (recorded_at DESC);
CREATE INDEX product_result_review_revisions_recorded_idx
    ON football.product_result_review_revisions (recorded_at DESC);
CREATE INDEX resolution_case_dispositions_recorded_idx
    ON football.resolution_case_dispositions (recorded_at DESC);

-- "Latest" is observed_at DESC, then observation_id DESC (uuidv7: the later insert),
-- the order of product_provider_fixture_latest_idx.
CREATE TABLE football.native_latest_fixture_observations (
    provider_code text NOT NULL,
    provider_match_id text NOT NULL,
    observation_id uuid NOT NULL,
    canonical_fixture_id uuid,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (provider_code, provider_match_id)
);

-- +goose StatementBegin
-- Recompute one native from its observations; removes the row when none remain.
CREATE FUNCTION football.refresh_native_latest_fixture_observation(code text, match_id text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    DELETE FROM football.native_latest_fixture_observations
     WHERE provider_code = code AND provider_match_id = match_id;
    INSERT INTO football.native_latest_fixture_observations (
        provider_code, provider_match_id, observation_id, canonical_fixture_id, observed_at)
    SELECT o.provider_code, o.provider_match_id, o.observation_id, o.canonical_fixture_id,
           o.observed_at
    FROM football.product_provider_fixture_observations o
    WHERE o.provider_code = code AND o.provider_match_id = match_id
    ORDER BY o.observed_at DESC, o.observation_id DESC LIMIT 1;
END;
$$;

-- Owner-defined with a fixed search_path (ADR 0006): runtime roles write
-- observations but have no grant on the read model.
CREATE FUNCTION football.record_native_latest_fixture_observation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO football.native_latest_fixture_observations AS latest (
            provider_code, provider_match_id, observation_id, canonical_fixture_id, observed_at)
        VALUES (NEW.provider_code, NEW.provider_match_id, NEW.observation_id,
                NEW.canonical_fixture_id, NEW.observed_at)
        ON CONFLICT (provider_code, provider_match_id) DO UPDATE
           SET observation_id = EXCLUDED.observation_id,
               canonical_fixture_id = EXCLUDED.canonical_fixture_id,
               observed_at = EXCLUDED.observed_at
         WHERE (EXCLUDED.observed_at, EXCLUDED.observation_id)
               > (latest.observed_at, latest.observation_id);
        RETURN NEW;
    END IF;
    PERFORM football.refresh_native_latest_fixture_observation(OLD.provider_code,
                                                              OLD.provider_match_id);
    IF TG_OP = 'UPDATE' AND (NEW.provider_code, NEW.provider_match_id)
                            IS DISTINCT FROM (OLD.provider_code, OLD.provider_match_id) THEN
        PERFORM football.refresh_native_latest_fixture_observation(NEW.provider_code,
                                                                  NEW.provider_match_id);
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER record_native_latest_fixture_observation_insert
    AFTER INSERT ON football.product_provider_fixture_observations
    FOR EACH ROW EXECUTE FUNCTION football.record_native_latest_fixture_observation();
-- Live score updates leave these columns alone and pay nothing.
CREATE TRIGGER record_native_latest_fixture_observation_update
    AFTER UPDATE ON football.product_provider_fixture_observations
    FOR EACH ROW WHEN ((OLD.provider_code, OLD.provider_match_id, OLD.observed_at,
                        OLD.canonical_fixture_id)
                       IS DISTINCT FROM (NEW.provider_code, NEW.provider_match_id,
                                         NEW.observed_at, NEW.canonical_fixture_id))
    EXECUTE FUNCTION football.record_native_latest_fixture_observation();
CREATE TRIGGER record_native_latest_fixture_observation_delete
    AFTER DELETE ON football.product_provider_fixture_observations
    FOR EACH ROW EXECUTE FUNCTION football.record_native_latest_fixture_observation();

-- Backfill after the triggers exist: CREATE TRIGGER blocks concurrent observation
-- writes until this transaction commits, so none is missed.
INSERT INTO football.native_latest_fixture_observations (
    provider_code, provider_match_id, observation_id, canonical_fixture_id, observed_at)
SELECT DISTINCT ON (provider_code, provider_match_id)
       provider_code, provider_match_id, observation_id, canonical_fixture_id, observed_at
FROM football.product_provider_fixture_observations
ORDER BY provider_code, provider_match_id, observed_at DESC, observation_id DESC;

ANALYZE football.native_latest_fixture_observations;

-- +goose Down
DROP TRIGGER record_native_latest_fixture_observation_delete
    ON football.product_provider_fixture_observations;
DROP TRIGGER record_native_latest_fixture_observation_update
    ON football.product_provider_fixture_observations;
DROP TRIGGER record_native_latest_fixture_observation_insert
    ON football.product_provider_fixture_observations;
DROP FUNCTION football.record_native_latest_fixture_observation();
DROP FUNCTION football.refresh_native_latest_fixture_observation(text, text);
DROP TABLE football.native_latest_fixture_observations;
DROP INDEX football.resolution_case_dispositions_recorded_idx;
DROP INDEX football.product_result_review_revisions_recorded_idx;
DROP INDEX football.resolution_review_events_recorded_idx;
DROP INDEX football.product_identity_admissions_decided_idx;
DROP INDEX football.fixture_identity_resolutions_created_idx;
DROP INDEX football.product_provider_mapping_decisions_created_idx;
