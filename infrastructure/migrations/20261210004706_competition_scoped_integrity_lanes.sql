-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Redefines football.sync_run_lanes(text, jsonb) so RESULT_RECOVERY runs carrying both competition_id and score_refresh_matchday or duplicate_resolution_matchday claim competition-scoped lanes (SCORE_REFRESH:<competition_id> or DUPLICATE_RESOLUTION:<competition_id>), allowing concurrent execution across distinct competitions while serializing conflicting operations on the same competition. Matchday-wide runs, backups, storage lifecycle, and all previous-build runs keep their existing lanes."}
-- +goose Up

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text, parameters jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN sync_type='EXTERNAL_PREDICTION_SETTLEMENT' AND parameters->>'pending_only'='true'
            THEN ARRAY['EXTERNAL_SETTLEMENT_QUEUE']
        WHEN sync_type IN ('MANUAL_BACKUP','STORAGE_LIFECYCLE')
            THEN football.sync_run_lanes(sync_type)||ARRAY['EXTERNAL_SETTLEMENT_QUEUE','SCORE_REFRESH','DUPLICATE_RESOLUTION']
        WHEN sync_type='RESULT_RECOVERY' AND nullif(parameters->>'score_refresh_matchday','') IS NOT NULL AND nullif(parameters->>'competition_id','') IS NOT NULL
            THEN ARRAY['SCORE_REFRESH:' || (parameters->>'competition_id')]
        WHEN sync_type='RESULT_RECOVERY' AND nullif(parameters->>'score_refresh_matchday','') IS NOT NULL
            THEN ARRAY['SCORE_REFRESH']
        WHEN sync_type='RESULT_RECOVERY' AND nullif(parameters->>'duplicate_resolution_matchday','') IS NOT NULL AND nullif(parameters->>'competition_id','') IS NOT NULL
            THEN ARRAY['DUPLICATE_RESOLUTION:' || (parameters->>'competition_id')]
        WHEN sync_type='RESULT_RECOVERY' AND nullif(parameters->>'duplicate_resolution_matchday','') IS NOT NULL
            THEN ARRAY['DUPLICATE_RESOLUTION']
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
            THEN football.sync_run_lanes(sync_type)||ARRAY['EXTERNAL_SETTLEMENT_QUEUE','SCORE_REFRESH','DUPLICATE_RESOLUTION']
        WHEN sync_type='RESULT_RECOVERY' AND nullif(parameters->>'score_refresh_matchday','') IS NOT NULL
            THEN ARRAY['SCORE_REFRESH']
        WHEN sync_type='RESULT_RECOVERY' AND nullif(parameters->>'duplicate_resolution_matchday','') IS NOT NULL
            THEN ARRAY['DUPLICATE_RESOLUTION']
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
