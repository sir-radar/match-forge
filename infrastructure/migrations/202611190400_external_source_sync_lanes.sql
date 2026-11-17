-- +goose Up
-- Fence run writes while moving any already active source claim to its own lane.
LOCK TABLE football.product_sync_runs IN SHARE ROW EXCLUSIVE MODE;

-- +goose StatementBegin
CREATE FUNCTION football.sync_run_lanes(sync_type text, parameters jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN sync_type='EXTERNAL_PREDICTIONS' AND nullif(parameters->>'source','') IS NOT NULL
            THEN ARRAY['EXTERNAL_SOURCE:' || (parameters->>'source')]
        ELSE football.sync_run_lanes(sync_type)
    END
$$;
-- +goose StatementEnd

UPDATE football.product_sync_run_lane_claims claim
SET lane = 'EXTERNAL_SOURCE:' || (run.parameters->>'source')
FROM football.product_sync_runs run
WHERE claim.run_id=run.run_id AND claim.lane='EXTERNAL_PREDICTIONS'
  AND run.sync_type='EXTERNAL_PREDICTIONS' AND nullif(run.parameters->>'source','') IS NOT NULL;

-- +goose StatementBegin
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
-- +goose StatementEnd

-- +goose Down
LOCK TABLE football.product_sync_runs IN SHARE ROW EXCLUSIVE MODE;

-- +goose StatementBegin
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM football.product_sync_run_lane_claims WHERE lane LIKE 'EXTERNAL_SOURCE:%') THEN
        RAISE EXCEPTION 'let active external source jobs finish before rolling back source lanes';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION football.claim_sync_run_lanes() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IN ('QUEUED','RUNNING')
       AND (TG_OP = 'INSERT' OR OLD.status NOT IN ('QUEUED','RUNNING')) THEN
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

DROP FUNCTION football.sync_run_lanes(text, jsonb);
