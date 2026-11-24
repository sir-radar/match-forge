-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Existing active writes keep their original lanes and lease transitions. Only new Soccerway requests with soccerway_manual=true and no worker wait without holding a lane; older builds never write that marker. Known non-source operations keep their original lanes and the source-specific overload is unchanged."}
-- +goose Up
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE sync_type
        WHEN 'FOTMOB_SYNC' THEN ARRAY['LIVE_FOTMOB']
        WHEN 'PITCHAPI_SYNC' THEN ARRAY['LIVE_PITCHAPI']
        WHEN 'SOCCERWAY_LIVE' THEN ARRAY['LIVE_SOCCERWAY']
        WHEN 'SOCCERWAY_BACKFILL' THEN ARRAY['SOCCERWAY_BACKFILL']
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
    END
$$;
-- +goose StatementEnd

CREATE INDEX product_sync_runs_soccerway_waiting
ON football.product_sync_runs (sync_type, requested_at, run_id)
WHERE status='QUEUED' AND worker_id IS NULL AND parameters->>'soccerway_manual'='true';

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.claim_sync_run_lanes() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    old_claimed boolean := false;
    new_claimed boolean;
    lanes text[];
BEGIN
    IF TG_OP = 'UPDATE' THEN
        old_claimed := OLD.status IN ('QUEUED','RUNNING') AND NOT (
            OLD.status='QUEUED' AND OLD.worker_id IS NULL
            AND OLD.sync_type IN ('SOCCERWAY_LIVE','SOCCERWAY_BACKFILL')
            AND coalesce(OLD.parameters->>'soccerway_manual','false')='true');
    END IF;
    new_claimed := NEW.status IN ('QUEUED','RUNNING') AND NOT (
        NEW.status='QUEUED' AND NEW.worker_id IS NULL
        AND NEW.sync_type IN ('SOCCERWAY_LIVE','SOCCERWAY_BACKFILL')
        AND coalesce(NEW.parameters->>'soccerway_manual','false')='true');
    IF new_claimed AND NOT old_claimed THEN
        lanes := football.sync_run_lanes(NEW.sync_type, NEW.parameters);
        IF coalesce(cardinality(lanes),0)=0 THEN
            RAISE EXCEPTION 'No execution lane for sync type %', NEW.sync_type;
        END IF;
        INSERT INTO football.product_sync_run_lane_claims (lane, run_id)
        SELECT lane, NEW.run_id FROM unnest(lanes) AS lane ORDER BY lane;
    ELSIF old_claimed AND NOT new_claimed THEN
        DELETE FROM football.product_sync_run_lane_claims WHERE run_id=NEW.run_id;
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

-- +goose Down
LOCK TABLE football.product_sync_runs IN SHARE ROW EXCLUSIVE MODE;
-- +goose StatementBegin
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM football.product_sync_runs
               WHERE status='QUEUED' AND worker_id IS NULL
                 AND parameters->>'soccerway_manual'='true') THEN
        RAISE EXCEPTION 'finish or cancel queued manual Soccerway requests before rolling back';
    END IF;
END;
$$;
CREATE OR REPLACE FUNCTION football.claim_sync_run_lanes() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IN ('QUEUED','RUNNING')
       AND (TG_OP = 'INSERT' OR OLD.status NOT IN ('QUEUED','RUNNING')) THEN
        INSERT INTO football.product_sync_run_lane_claims (lane, run_id)
        SELECT lane, NEW.run_id
        FROM unnest(football.sync_run_lanes(NEW.sync_type, NEW.parameters)) AS lane
        ORDER BY lane;
    ELSIF TG_OP = 'UPDATE' AND OLD.status IN ('QUEUED','RUNNING')
          AND NEW.status NOT IN ('QUEUED','RUNNING') THEN
        DELETE FROM football.product_sync_run_lane_claims WHERE run_id = NEW.run_id;
    END IF;
    RETURN NULL;
END;
$$;
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE sync_type
        WHEN 'FOTMOB_SYNC' THEN ARRAY['LIVE_FOTMOB']
        WHEN 'PITCHAPI_SYNC' THEN ARRAY['LIVE_PITCHAPI']
        WHEN 'SOCCERWAY_LIVE' THEN ARRAY['LIVE_SOCCERWAY']
        WHEN 'SOCCERWAY_BACKFILL' THEN ARRAY['SOCCERWAY_BACKFILL']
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
        ELSE ARRAY['BULK','EXTERNAL_PREDICTIONS','FORECASTS','RESULT_RECOVERY']
    END
$$;
-- +goose StatementEnd
DROP INDEX football.product_sync_runs_soccerway_waiting;
