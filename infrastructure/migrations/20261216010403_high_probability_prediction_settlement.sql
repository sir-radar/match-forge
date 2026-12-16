-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds high_probability_settlement_work, high_probability_prediction_settlements, enqueue triggers on finished/disputed/observed fixtures, HIGH_PROBABILITY_SETTLEMENT sync type on its own lane, and backfills existing finished/voided fixtures with prematch forecasts. Existing sync types, reads, and writes continue unchanged."}
-- +goose Up

ALTER TABLE football.product_sync_runs DROP CONSTRAINT product_sync_runs_sync_type_check;
ALTER TABLE football.product_sync_runs ADD CONSTRAINT product_sync_runs_sync_type_check CHECK (
    sync_type IN ('MVP_SYNC','OPENFOOTBALL','FOOTBALL_DATA_UK','HISTORY_BACKFILL',
        'FORECAST_REFRESH','CONTEXT_REPORTS','PUBLIC_REPORTS','EXTERNAL_PREDICTIONS',
        'EXTERNAL_PREDICTION_SETTLEMENT','HIGH_PROBABILITY_SETTLEMENT','FOTMOB_SYNC',
        'PITCHAPI_SYNC','ALL_DATA','MANUAL_BACKUP','STORAGE_LIFECYCLE','RESULT_RECOVERY',
        'RIVALRY_MAINTENANCE','OFFICIAL_SOURCES','SOCCERWAY_LIVE','SOCCERWAY_BACKFILL',
        'STATISTICS_RECOVERY','PROVIDER_INTEGRITY','SOCCERWAY_FIXTURES',
        'PROVIDER_COVERAGE_AUDIT','COVERAGE_GAP_REPAIR','RETRY_RECOVERABLE_MAPPINGS',
        'SOCCERVITAL_SYNC','SOCCERVITAL_LIVE')
);

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE sync_type
        WHEN 'FOTMOB_SYNC' THEN ARRAY['LIVE_FOTMOB']
        WHEN 'PITCHAPI_SYNC' THEN ARRAY['LIVE_PITCHAPI']
        WHEN 'SOCCERWAY_LIVE' THEN ARRAY['LIVE_SOCCERWAY']
        WHEN 'SOCCERWAY_BACKFILL' THEN ARRAY['SOCCERWAY_BACKFILL']
        WHEN 'SOCCERWAY_FIXTURES' THEN ARRAY['SOCCERWAY_FIXTURES']
        WHEN 'SOCCERVITAL_SYNC' THEN ARRAY['SOCCERVITAL_SYNC']
        WHEN 'SOCCERVITAL_LIVE' THEN ARRAY['LIVE_SOCCERVITAL']
        WHEN 'CONTEXT_REPORTS' THEN ARRAY['PUBLIC_REPORTS']
        WHEN 'PUBLIC_REPORTS' THEN ARRAY['PUBLIC_REPORTS']
        WHEN 'RESULT_RECOVERY' THEN ARRAY['RESULT_RECOVERY']
        WHEN 'RIVALRY_MAINTENANCE' THEN ARRAY['RIVALRIES']
        WHEN 'FORECAST_REFRESH' THEN ARRAY['FORECASTS']
        WHEN 'EXTERNAL_PREDICTIONS' THEN ARRAY['EXTERNAL_PREDICTIONS']
        WHEN 'EXTERNAL_PREDICTION_SETTLEMENT' THEN ARRAY['EXTERNAL_PREDICTIONS']
        WHEN 'HIGH_PROBABILITY_SETTLEMENT' THEN ARRAY['HIGH_PROBABILITY_SETTLEMENT']
        WHEN 'HISTORY_BACKFILL' THEN ARRAY['BULK']
        WHEN 'MVP_SYNC' THEN ARRAY['BULK','FORECASTS']
        WHEN 'OPENFOOTBALL' THEN ARRAY['BULK','FORECASTS']
        WHEN 'FOOTBALL_DATA_UK' THEN ARRAY['BULK','FORECASTS']
        WHEN 'ALL_DATA' THEN ARRAY['BULK','EXTERNAL_PREDICTIONS','FORECASTS']
        WHEN 'MANUAL_BACKUP' THEN ARRAY['BULK','EXTERNAL_PREDICTIONS','FORECASTS','RESULT_RECOVERY']
        WHEN 'STORAGE_LIFECYCLE' THEN ARRAY['BULK','EXTERNAL_PREDICTIONS','FORECASTS','RESULT_RECOVERY']
        WHEN 'STATISTICS_RECOVERY' THEN ARRAY['STATISTICS']
        WHEN 'PROVIDER_INTEGRITY' THEN ARRAY['PROVIDER_INTEGRITY']
        WHEN 'PROVIDER_COVERAGE_AUDIT' THEN ARRAY['PROVIDER_COVERAGE']
        WHEN 'COVERAGE_GAP_REPAIR' THEN ARRAY['PROVIDER_COVERAGE']
        WHEN 'RETRY_RECOVERABLE_MAPPINGS' THEN ARRAY['PROVIDER_COVERAGE']
    END
$$;
-- +goose StatementEnd

CREATE TABLE football.high_probability_settlement_work (
    fixture_id uuid PRIMARY KEY REFERENCES football.product_fixtures(fixture_id) ON DELETE CASCADE,
    generation bigint NOT NULL DEFAULT 1 CHECK (generation > 0),
    completed_generation bigint NOT NULL DEFAULT 0
        CHECK (completed_generation >= 0 AND completed_generation <= generation),
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz,
    retry_at timestamptz NOT NULL DEFAULT '-infinity'::timestamptz,
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_error text
);

CREATE INDEX high_probability_settlement_pending_idx
    ON football.high_probability_settlement_work (retry_at, requested_at, fixture_id)
    WHERE generation > completed_generation;

CREATE TABLE football.high_probability_prediction_settlements (
    fixture_id uuid NOT NULL REFERENCES football.product_fixtures(fixture_id) ON DELETE CASCADE,
    forecast_id uuid NOT NULL,
    model_id text NOT NULL,
    model_version text NOT NULL,
    market_id text NOT NULL,
    selection_key text NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('WON', 'LOST', 'VOID', 'PENDING')),
    outcome_detail text NOT NULL,
    blocker text,
    fixture_status text NOT NULL,
    score_basis text NOT NULL,
    home_score smallint,
    away_score smallint,
    policy_version bigint NOT NULL,
    settled_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (fixture_id, forecast_id, model_id, model_version, market_id, selection_key)
);

CREATE INDEX high_probability_settlements_fixture_idx
    ON football.high_probability_prediction_settlements (fixture_id);

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_high_probability_settlement(target_fixture uuid)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF target_fixture IS NULL THEN
        RETURN;
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM football.product_prematch_forecasts f
        WHERE f.fixture_id = target_fixture
    ) THEN
        RETURN;
    END IF;
    INSERT INTO football.high_probability_settlement_work (fixture_id)
    VALUES (target_fixture)
    ON CONFLICT (fixture_id) DO UPDATE
    SET generation = football.high_probability_settlement_work.generation + 1,
        requested_at = CASE
            WHEN football.high_probability_settlement_work.generation >
                 football.high_probability_settlement_work.completed_generation
            THEN football.high_probability_settlement_work.requested_at
            ELSE clock_timestamp()
        END,
        completed_at = NULL,
        retry_at = '-infinity'::timestamptz,
        last_error = NULL;
    PERFORM pg_notify('matchforge_high_probability_settlement', '');
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_hp_settlement_on_fixture_change()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.enqueue_high_probability_settlement(NEW.fixture_id);
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER enqueue_hp_settlement_fixture_change
    AFTER UPDATE OF status, home_score, away_score, result_score_basis, identity_status
    ON football.product_fixtures
    FOR EACH ROW
    WHEN (
        NEW.status IN ('FINISHED', 'CANCELLED', 'ABANDONED', 'AWARDED')
        OR OLD.status IN ('FINISHED', 'CANCELLED', 'ABANDONED', 'AWARDED')
    )
    EXECUTE FUNCTION football.enqueue_hp_settlement_on_fixture_change();

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_hp_settlement_on_conflict_change()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.enqueue_high_probability_settlement(COALESCE(NEW.canonical_match_id, OLD.canonical_match_id));
    RETURN COALESCE(NEW, OLD);
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER enqueue_hp_settlement_conflict_change
    AFTER INSERT OR UPDATE OR DELETE ON football.product_source_result_conflicts
    FOR EACH ROW
    EXECUTE FUNCTION football.enqueue_hp_settlement_on_conflict_change();

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_hp_settlement_on_observation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.enqueue_high_probability_settlement(NEW.canonical_fixture_id);
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER enqueue_hp_settlement_observation
    AFTER INSERT ON football.product_provider_fixture_observations
    FOR EACH ROW
    WHEN (
        NEW.canonical_fixture_id IS NOT NULL
        AND NEW.canonical_status IN ('FINISHED', 'CANCELLED', 'ABANDONED', 'AWARDED')
    )
    EXECUTE FUNCTION football.enqueue_hp_settlement_on_observation();

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_hp_settlement_on_forecast()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM football.product_fixtures pf
        WHERE pf.fixture_id = NEW.fixture_id
          AND pf.status IN ('FINISHED', 'CANCELLED', 'ABANDONED', 'AWARDED')
    ) THEN
        PERFORM football.enqueue_high_probability_settlement(NEW.fixture_id);
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER enqueue_hp_settlement_forecast
    AFTER INSERT ON football.product_forecasts
    FOR EACH ROW
    EXECUTE FUNCTION football.enqueue_hp_settlement_on_forecast();

-- Backfill existing eligible finished/voided fixtures that have prematch forecasts.
SELECT football.enqueue_high_probability_settlement(pf.fixture_id)
FROM football.product_fixtures pf
WHERE pf.identity_status = 'VERIFIED'
  AND pf.status IN ('FINISHED', 'CANCELLED', 'ABANDONED', 'AWARDED')
  AND EXISTS (
      SELECT 1 FROM football.product_prematch_forecasts f
      WHERE f.fixture_id = pf.fixture_id
  )
ORDER BY pf.kickoff_at DESC;

-- +goose Down
DROP TRIGGER IF EXISTS enqueue_hp_settlement_forecast ON football.product_forecasts;
DROP FUNCTION IF EXISTS football.enqueue_hp_settlement_on_forecast();
DROP TRIGGER IF EXISTS enqueue_hp_settlement_observation ON football.product_provider_fixture_observations;
DROP FUNCTION IF EXISTS football.enqueue_hp_settlement_on_observation();
DROP TRIGGER IF EXISTS enqueue_hp_settlement_conflict_change ON football.product_source_result_conflicts;
DROP FUNCTION IF EXISTS football.enqueue_hp_settlement_on_conflict_change();
DROP TRIGGER IF EXISTS enqueue_hp_settlement_fixture_change ON football.product_fixtures;
DROP FUNCTION IF EXISTS football.enqueue_hp_settlement_on_fixture_change();
DROP FUNCTION IF EXISTS football.enqueue_high_probability_settlement(uuid);
DROP TABLE IF EXISTS football.high_probability_prediction_settlements;
DROP TABLE IF EXISTS football.high_probability_settlement_work;

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE sync_type
        WHEN 'FOTMOB_SYNC' THEN ARRAY['LIVE_FOTMOB']
        WHEN 'PITCHAPI_SYNC' THEN ARRAY['LIVE_PITCHAPI']
        WHEN 'SOCCERWAY_LIVE' THEN ARRAY['LIVE_SOCCERWAY']
        WHEN 'SOCCERWAY_BACKFILL' THEN ARRAY['SOCCERWAY_BACKFILL']
        WHEN 'SOCCERWAY_FIXTURES' THEN ARRAY['SOCCERWAY_FIXTURES']
        WHEN 'SOCCERVITAL_SYNC' THEN ARRAY['SOCCERVITAL_SYNC']
        WHEN 'SOCCERVITAL_LIVE' THEN ARRAY['LIVE_SOCCERVITAL']
        WHEN 'CONTEXT_REPORTS' THEN ARRAY['PUBLIC_REPORTS']
        WHEN 'PUBLIC_REPORTS' THEN ARRAY['PUBLIC_REPORTS']
        WHEN 'RESULT_RECOVERY' THEN ARRAY['RESULT_RECOVERY']
        WHEN 'RIVALRY_MAINTENANCE' THEN ARRAY['RIVALRIES']
        WHEN 'FORECAST_REFRESH' THEN ARRAY['FORECASTS']
        WHEN 'EXTERNAL_PREDICTIONS' THEN ARRAY['EXTERNAL_PREDICTIONS']
        WHEN 'EXTERNAL_PREDICTION_SETTLEMENT' THEN ARRAY['EXTERNAL_PREDICTIONS']
        WHEN 'HISTORY_BACKFILL' THEN ARRAY['BULK']
        WHEN 'MVP_SYNC' THEN ARRAY['BULK','FORECASTS']
        WHEN 'OPENFOOTBALL' THEN ARRAY['BULK','FORECASTS']
        WHEN 'FOOTBALL_DATA_UK' THEN ARRAY['BULK','FORECASTS']
        WHEN 'ALL_DATA' THEN ARRAY['BULK','EXTERNAL_PREDICTIONS','FORECASTS']
        WHEN 'MANUAL_BACKUP' THEN ARRAY['BULK','EXTERNAL_PREDICTIONS','FORECASTS','RESULT_RECOVERY']
        WHEN 'STORAGE_LIFECYCLE' THEN ARRAY['BULK','EXTERNAL_PREDICTIONS','FORECASTS','RESULT_RECOVERY']
        WHEN 'STATISTICS_RECOVERY' THEN ARRAY['STATISTICS']
        WHEN 'PROVIDER_INTEGRITY' THEN ARRAY['PROVIDER_INTEGRITY']
        WHEN 'PROVIDER_COVERAGE_AUDIT' THEN ARRAY['PROVIDER_COVERAGE']
        WHEN 'COVERAGE_GAP_REPAIR' THEN ARRAY['PROVIDER_COVERAGE']
        WHEN 'RETRY_RECOVERABLE_MAPPINGS' THEN ARRAY['PROVIDER_COVERAGE']
    END
$$;
-- +goose StatementEnd

ALTER TABLE football.product_sync_runs DROP CONSTRAINT product_sync_runs_sync_type_check;
ALTER TABLE football.product_sync_runs ADD CONSTRAINT product_sync_runs_sync_type_check CHECK (
    sync_type IN ('MVP_SYNC','OPENFOOTBALL','FOOTBALL_DATA_UK','HISTORY_BACKFILL',
        'FORECAST_REFRESH','CONTEXT_REPORTS','PUBLIC_REPORTS','EXTERNAL_PREDICTIONS',
        'EXTERNAL_PREDICTION_SETTLEMENT','FOTMOB_SYNC','PITCHAPI_SYNC','ALL_DATA',
        'MANUAL_BACKUP','STORAGE_LIFECYCLE','RESULT_RECOVERY','RIVALRY_MAINTENANCE',
        'OFFICIAL_SOURCES','SOCCERWAY_LIVE','SOCCERWAY_BACKFILL','STATISTICS_RECOVERY',
        'PROVIDER_INTEGRITY','SOCCERWAY_FIXTURES',
        'PROVIDER_COVERAGE_AUDIT','COVERAGE_GAP_REPAIR','RETRY_RECOVERABLE_MAPPINGS',
        'SOCCERVITAL_SYNC','SOCCERVITAL_LIVE')
);
