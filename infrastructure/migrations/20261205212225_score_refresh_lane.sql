-- matchforge-release: {"effect":"BEHAVIOR_CHANGE","previous_build_compatible":true,"reason":"Redefines sync_run_lanes(text, jsonb) only. A result recovery run carrying score_refresh_matchday (written only by the new build's Fixtures score refresh) claims its own SCORE_REFRESH lane instead of RESULT_RECOVERY, so a one-matchday refresh neither waits behind nor blocks scheduled recovery; per-provider date leases still prevent duplicate acquisition. Backups and storage lifecycle also claim SCORE_REFRESH, as they claim RESULT_RECOVERY. Every run a previous build writes keeps its lanes. No table or row changes."}
-- +goose Up

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text, parameters jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN sync_type='EXTERNAL_PREDICTION_SETTLEMENT' AND parameters->>'pending_only'='true'
            THEN ARRAY['EXTERNAL_SETTLEMENT_QUEUE']
        WHEN sync_type IN ('MANUAL_BACKUP','STORAGE_LIFECYCLE')
            THEN football.sync_run_lanes(sync_type)||ARRAY['EXTERNAL_SETTLEMENT_QUEUE','SCORE_REFRESH']
        WHEN sync_type='RESULT_RECOVERY' AND nullif(parameters->>'score_refresh_matchday','') IS NOT NULL
            THEN ARRAY['SCORE_REFRESH']
        WHEN sync_type='EXTERNAL_PREDICTIONS' AND nullif(parameters->>'source','') IS NOT NULL
            THEN ARRAY['EXTERNAL_SOURCE:' || (parameters->>'source')]
        WHEN sync_type='OFFICIAL_SOURCES' AND nullif(parameters->>'official_scope','') IS NOT NULL
            THEN ARRAY['OFFICIAL_SOURCE:' || (parameters->>'source') || '/' || (parameters->>'official_scope')]
        WHEN sync_type='OFFICIAL_SOURCES'
            THEN ARRAY['OFFICIAL_SOURCES:' || coalesce(nullif(parameters->>'source_operation',''), 'catalog')]
        ELSE football.sync_run_lanes(sync_type)
    END
$$;
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text, parameters jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN sync_type='EXTERNAL_PREDICTION_SETTLEMENT' AND parameters->>'pending_only'='true'
            THEN ARRAY['EXTERNAL_SETTLEMENT_QUEUE']
        WHEN sync_type IN ('MANUAL_BACKUP','STORAGE_LIFECYCLE')
            THEN football.sync_run_lanes(sync_type)||ARRAY['EXTERNAL_SETTLEMENT_QUEUE']
        WHEN sync_type='EXTERNAL_PREDICTIONS' AND nullif(parameters->>'source','') IS NOT NULL
            THEN ARRAY['EXTERNAL_SOURCE:' || (parameters->>'source')]
        WHEN sync_type='OFFICIAL_SOURCES' AND nullif(parameters->>'official_scope','') IS NOT NULL
            THEN ARRAY['OFFICIAL_SOURCE:' || (parameters->>'source') || '/' || (parameters->>'official_scope')]
        WHEN sync_type='OFFICIAL_SOURCES'
            THEN ARRAY['OFFICIAL_SOURCES:' || coalesce(nullif(parameters->>'source_operation',''), 'catalog')]
        ELSE football.sync_run_lanes(sync_type)
    END
$$;
-- +goose StatementEnd
