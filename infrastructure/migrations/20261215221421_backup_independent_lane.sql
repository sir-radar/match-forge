-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Gives MANUAL_BACKUP its own MANUAL_BACKUP lane in football.sync_run_lanes(text) and football.sync_run_lanes(text, jsonb) so snapshot-based backups do not wait on or block live-score, forecast, settlement, score-refresh, duplicate-resolution, or bulk syncs. Two MANUAL_BACKUP runs still serialize against each other, and all other sync types keep their exact lanes."}
-- +goose Up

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
        WHEN 'MANUAL_BACKUP' THEN ARRAY['MANUAL_BACKUP']
        WHEN 'STORAGE_LIFECYCLE' THEN ARRAY['BULK','EXTERNAL_PREDICTIONS','FORECASTS','RESULT_RECOVERY']
        WHEN 'STATISTICS_RECOVERY' THEN ARRAY['STATISTICS']
        WHEN 'PROVIDER_INTEGRITY' THEN ARRAY['PROVIDER_INTEGRITY']
        WHEN 'PROVIDER_COVERAGE_AUDIT' THEN ARRAY['PROVIDER_COVERAGE']
        WHEN 'COVERAGE_GAP_REPAIR' THEN ARRAY['PROVIDER_COVERAGE']
        WHEN 'RETRY_RECOVERABLE_MAPPINGS' THEN ARRAY['PROVIDER_COVERAGE']
    END
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text, parameters jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN sync_type='EXTERNAL_PREDICTION_SETTLEMENT' AND parameters->>'pending_only'='true'
            THEN ARRAY['EXTERNAL_SETTLEMENT_QUEUE']
        WHEN sync_type='STORAGE_LIFECYCLE'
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
