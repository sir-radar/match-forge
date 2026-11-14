-- +goose Up
-- Replace the one-row-per-lane unique index with per-run lane claims. A run can
-- now claim several lanes, so syncs that write different data run side by side
-- while syncs that share data still exclude each other.
--
-- Lanes and the data they protect:
--   BULK                  canonical fixtures and match history from bulk imports
--   FORECASTS             forecast rows written by full forecast refreshes
--   EXTERNAL_PREDICTIONS  external prediction collection and settlement
--   RESULT_RECOVERY       result recovery state and its recovery provider budget
--   LIVE_FOTMOB, LIVE_PITCHAPI, PUBLIC_REPORTS  unchanged
--
-- Imports that refresh forecasts at the end also claim FORECASTS. ALL_DATA also
-- runs external predictions. Backup and storage lifecycle keep their existing
-- exclusion of every former bulk-lane sync.
-- +goose StatementBegin
CREATE FUNCTION football.sync_run_lanes(sync_type text) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE sync_type
        WHEN 'FOTMOB_SYNC' THEN ARRAY['LIVE_FOTMOB']
        WHEN 'PITCHAPI_SYNC' THEN ARRAY['LIVE_PITCHAPI']
        WHEN 'CONTEXT_REPORTS' THEN ARRAY['PUBLIC_REPORTS']
        WHEN 'PUBLIC_REPORTS' THEN ARRAY['PUBLIC_REPORTS']
        WHEN 'RESULT_RECOVERY' THEN ARRAY['RESULT_RECOVERY']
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

CREATE TABLE football.product_sync_run_lane_claims (
    lane text PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES football.product_sync_runs (run_id) ON DELETE CASCADE
);
CREATE INDEX product_sync_run_lane_claims_run_idx
    ON football.product_sync_run_lane_claims (run_id);

-- +goose StatementBegin
CREATE FUNCTION football.claim_sync_run_lanes() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IN ('QUEUED','RUNNING')
       AND (TG_OP = 'INSERT' OR OLD.status NOT IN ('QUEUED','RUNNING')) THEN
        -- Sorted inserts keep concurrent multi-lane claims free of lock cycles.
        -- A held lane raises unique_violation (23505), which the runner reports
        -- as a conflict naming the run that holds it.
        INSERT INTO football.product_sync_run_lane_claims (lane, run_id)
        SELECT lane, NEW.run_id
        FROM unnest(football.sync_run_lanes(NEW.sync_type)) AS lane
        ORDER BY lane;
    ELSIF TG_OP = 'UPDATE' AND OLD.status IN ('QUEUED','RUNNING')
          AND NEW.status NOT IN ('QUEUED','RUNNING') THEN
        DELETE FROM football.product_sync_run_lane_claims WHERE run_id = NEW.run_id;
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

INSERT INTO football.product_sync_run_lane_claims (lane, run_id)
SELECT lane, run.run_id
FROM football.product_sync_runs run
CROSS JOIN LATERAL unnest(football.sync_run_lanes(run.sync_type)) AS lane
WHERE run.status IN ('QUEUED','RUNNING')
ORDER BY lane
ON CONFLICT (lane) DO NOTHING;

-- Not UPDATE OF status: the work trigger can cancel a run from a worker_id update.
CREATE TRIGGER product_sync_runs_claim_lanes
    AFTER INSERT OR UPDATE ON football.product_sync_runs
    FOR EACH ROW EXECUTE FUNCTION football.claim_sync_run_lanes();

DROP INDEX football.product_sync_runs_one_active_lane_idx;

-- +goose Down
DROP TRIGGER product_sync_runs_claim_lanes ON football.product_sync_runs;
DROP FUNCTION football.claim_sync_run_lanes();
DROP TABLE football.product_sync_run_lane_claims;
DROP FUNCTION football.sync_run_lanes(text);
CREATE UNIQUE INDEX product_sync_runs_one_active_lane_idx
    ON football.product_sync_runs ((CASE
        WHEN sync_type='FOTMOB_SYNC' THEN 'LIVE_FOTMOB'
        WHEN sync_type='PITCHAPI_SYNC' THEN 'LIVE_PITCHAPI'
        WHEN sync_type IN ('CONTEXT_REPORTS','PUBLIC_REPORTS') THEN 'PUBLIC_REPORTS'
        ELSE 'BULK' END)) WHERE status IN ('QUEUED','RUNNING');
