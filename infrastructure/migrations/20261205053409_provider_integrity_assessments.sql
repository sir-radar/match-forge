-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds the append-only provider integrity policy, assessment and finding tables with guard triggers, and allows the PROVIDER_INTEGRITY sync type on its own PROVIDER_INTEGRITY lane. No existing table, row or trigger changes; the previous build never writes the new tables or requests the new sync type, so its writes are unaffected."}
-- +goose Up

-- Provider Integrity Center, section 3 (docs/architecture/provider-integrity-center.md).
-- An assessment reads product data and writes only these rows. Clean records are
-- counted in the run's outcome counts and covered by population_sha256, so findings
-- stay proportional to problems.

-- One row per policy version, loaded from config/provider-integrity/policy-v<N>.json.
-- A change is a new version; a registered body never changes.
CREATE TABLE football.provider_integrity_policies (
    version integer PRIMARY KEY CHECK (version > 0),
    sha256 football.sha256_hex NOT NULL UNIQUE,
    body jsonb NOT NULL CHECK (
        jsonb_typeof(body) = 'object' AND (body ->> 'version')::integer = version),
    registered_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TRIGGER provider_integrity_policies_immutable BEFORE UPDATE OR DELETE
    ON football.provider_integrity_policies FOR EACH ROW
    EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER provider_integrity_policies_no_truncate BEFORE TRUNCATE
    ON football.provider_integrity_policies FOR EACH STATEMENT
    EXECUTE FUNCTION football.guard_multi_model_immutable();

-- One assessment run of one provider.
CREATE TABLE football.provider_integrity_assessments (
    assessment_id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL REFERENCES football.providers (code),
    kind text NOT NULL CHECK (kind IN ('FULL', 'INCREMENTAL', 'VERIFICATION', 'TRIAL', 'IMPACT')),
    policy_version integer NOT NULL REFERENCES football.provider_integrity_policies (version),
    method_version text NOT NULL CHECK (length(method_version) BETWEEN 1 AND 128),
    -- The upstream revision a TRIAL read, or the revision a FULL run found in the data.
    source_revision text CHECK (source_revision IS NULL OR length(source_revision) BETWEEN 1 AND 128),
    -- The assessment a VERIFICATION run re-derives.
    basis_assessment_id uuid REFERENCES football.provider_integrity_assessments (assessment_id),
    -- Product data the run read was committed at or before this time.
    knowledge_watermark timestamptz,
    population_definition jsonb NOT NULL CHECK (
        jsonb_typeof(population_definition) = 'object' AND population_definition <> '{}'::jsonb),
    population_count integer CHECK (population_count >= 0),
    population_sha256 football.sha256_hex,
    -- Exclusive outcomes per scope; they sum to the scope's population.
    outcome_counts jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(outcome_counts) = 'object'),
    -- Overlapping flag counts per scope; never added to outcome counts.
    flag_counts jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(flag_counts) = 'object'),
    -- Health per scope with the rule that fired, its counts and coverage.
    health jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(health) = 'object'),
    coverage jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(coverage) = 'object'),
    summary jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(summary) = 'object'),
    status text NOT NULL DEFAULT 'RUNNING' CHECK (status IN ('RUNNING', 'COMPLETED', 'FAILED')),
    error text CHECK (error IS NULL OR length(error) BETWEEN 1 AND 2000),
    actor text NOT NULL CHECK (length(actor) BETWEEN 1 AND 128),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    evidence_sha256 football.sha256_hex,
    CHECK ((status = 'RUNNING') = (finished_at IS NULL)),
    CHECK ((status = 'FAILED') = (error IS NOT NULL)),
    CHECK (status <> 'COMPLETED' OR (
        knowledge_watermark IS NOT NULL AND population_count IS NOT NULL
        AND population_sha256 IS NOT NULL AND evidence_sha256 IS NOT NULL)),
    CHECK ((kind = 'VERIFICATION') = (basis_assessment_id IS NOT NULL)),
    CHECK (kind <> 'TRIAL' OR source_revision IS NOT NULL)
);

CREATE INDEX provider_integrity_assessments_latest
    ON football.provider_integrity_assessments (provider_code, kind, started_at DESC);

-- One subject with a problem in one run.
CREATE TABLE football.provider_integrity_findings (
    finding_id uuid PRIMARY KEY DEFAULT uuidv7(),
    assessment_id uuid NOT NULL REFERENCES football.provider_integrity_assessments (assessment_id),
    -- MATCH_MAPPING: a current provider match mapping (subject_id is the fixture);
    -- PROVIDER_RECORD: a raw upstream entry a TRIAL read (subject_id is the native ID).
    subject_kind text NOT NULL CHECK (subject_kind IN ('MATCH_MAPPING', 'PROVIDER_RECORD')),
    subject_id text NOT NULL CHECK (length(subject_id) BETWEEN 1 AND 256),
    -- Kept without a foreign key: findings outlive governed deletion of their subject.
    fixture_id uuid,
    provider_native_id text NOT NULL CHECK (length(provider_native_id) BETWEEN 1 AND 512),
    source_snapshot_id uuid,
    source_revision text,
    scope_key text NOT NULL CHECK (length(scope_key) BETWEEN 1 AND 256),
    check_code text NOT NULL CHECK (check_code ~ '^[A-Z][A-Z0-9_]{0,63}$'),
    -- The record's exclusive outcome in this run.
    outcome text NOT NULL CHECK (outcome IN (
        'CONFIRMED_INVALID', 'SUSPECTED_INVALID', 'DISPUTED', 'DUPLICATE', 'VERIFIED',
        'UNVERIFIABLE')),
    flags text[] NOT NULL CHECK (cardinality(flags) > 0 AND flags <@ ARRAY[
        'SCORE', 'DATE', 'KICKOFF', 'STATUS', 'DUPLICATE_INTERNAL', 'DUPLICATE_CROSS_PROVIDER',
        'SEASON_ASSIGNMENT', 'IDENTITY_MISMATCH', 'INCOMPLETE', 'DATE_ONLY',
        'PROVIDER_ID_UNSTABLE', 'OUT_OF_SEASON', 'HISTORICAL_REVISION', 'RECURRENCE']::text[]),
    field text CHECK (field IS NULL OR length(field) BETWEEN 1 AND 64),
    stored_value jsonb,
    raw_value jsonb,
    independent_values jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(independent_values) = 'array'),
    status text NOT NULL CHECK (status IN ('CONFIRMED', 'SUSPECTED', 'DISPUTED', 'REFUTED')),
    status_reason text NOT NULL CHECK (length(status_reason) BETWEEN 1 AND 500),
    root_cause_layer text CHECK (root_cause_layer IN (
        'UPSTREAM', 'PARSER', 'NORMALIZATION', 'IDENTITY', 'ADMISSION')),
    root_cause_key text CHECK (root_cause_key IS NULL OR root_cause_key ~ '^[A-Z][A-Z0-9_]{0,127}$'),
    -- Provider, natural key, field and wrong value (section 3, Recurrence).
    fingerprint football.sha256_hex NOT NULL,
    evidence jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(evidence) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX provider_integrity_findings_assessment
    ON football.provider_integrity_findings (assessment_id, status, check_code);
CREATE INDEX provider_integrity_findings_fixture
    ON football.provider_integrity_findings (fixture_id) WHERE fixture_id IS NOT NULL;
CREATE INDEX provider_integrity_findings_fingerprint
    ON football.provider_integrity_findings (fingerprint);

-- An assessment row changes only to finish a RUNNING run, once; findings join only a
-- RUNNING run and never change afterwards.
-- +goose StatementBegin
CREATE FUNCTION football.guard_provider_integrity_assessment() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'provider integrity assessments are append-only'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    IF OLD.status <> 'RUNNING' THEN
        RAISE EXCEPTION 'provider integrity assessment % is finished', OLD.assessment_id
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    IF (NEW.assessment_id, NEW.provider_code, NEW.kind, NEW.policy_version, NEW.method_version,
        NEW.basis_assessment_id, NEW.actor, NEW.started_at)
       IS DISTINCT FROM
       (OLD.assessment_id, OLD.provider_code, OLD.kind, OLD.policy_version, OLD.method_version,
        OLD.basis_assessment_id, OLD.actor, OLD.started_at) THEN
        RAISE EXCEPTION 'provider integrity assessment identity is immutable'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER provider_integrity_assessments_guard BEFORE UPDATE OR DELETE
    ON football.provider_integrity_assessments FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_integrity_assessment();
CREATE TRIGGER provider_integrity_assessments_no_truncate BEFORE TRUNCATE
    ON football.provider_integrity_assessments FOR EACH STATEMENT
    EXECUTE FUNCTION football.guard_multi_model_immutable();

-- +goose StatementBegin
CREATE FUNCTION football.guard_provider_integrity_finding() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'provider integrity findings are append-only'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM football.provider_integrity_assessments a
                   WHERE a.assessment_id = NEW.assessment_id AND a.status = 'RUNNING') THEN
        RAISE EXCEPTION 'findings join only a running provider integrity assessment'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER provider_integrity_findings_guard BEFORE INSERT OR UPDATE OR DELETE
    ON football.provider_integrity_findings FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_integrity_finding();
CREATE TRIGGER provider_integrity_findings_no_truncate BEFORE TRUNCATE
    ON football.provider_integrity_findings FOR EACH STATEMENT
    EXECUTE FUNCTION football.guard_multi_model_immutable();

-- Each assessment is a CommandSyncRunner type with its own lane, so it gets run
-- history, stop and the Data Sync audit log without waiting for acquisition.
ALTER TABLE football.product_sync_runs DROP CONSTRAINT product_sync_runs_sync_type_check;
ALTER TABLE football.product_sync_runs ADD CONSTRAINT product_sync_runs_sync_type_check CHECK (
    sync_type IN ('MVP_SYNC','OPENFOOTBALL','FOOTBALL_DATA_UK','HISTORY_BACKFILL',
        'FORECAST_REFRESH','CONTEXT_REPORTS','PUBLIC_REPORTS','EXTERNAL_PREDICTIONS',
        'EXTERNAL_PREDICTION_SETTLEMENT','FOTMOB_SYNC','PITCHAPI_SYNC','ALL_DATA',
        'MANUAL_BACKUP','STORAGE_LIFECYCLE','RESULT_RECOVERY','RIVALRY_MAINTENANCE',
        'OFFICIAL_SOURCES','SOCCERWAY_LIVE','SOCCERWAY_BACKFILL','STATISTICS_RECOVERY',
        'PROVIDER_INTEGRITY')
);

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
        WHEN 'STATISTICS_RECOVERY' THEN ARRAY['STATISTICS']
        WHEN 'PROVIDER_INTEGRITY' THEN ARRAY['PROVIDER_INTEGRITY']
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
    END
$$;
-- +goose StatementEnd
DELETE FROM football.product_sync_runs WHERE sync_type = 'PROVIDER_INTEGRITY';
ALTER TABLE football.product_sync_runs DROP CONSTRAINT product_sync_runs_sync_type_check;
ALTER TABLE football.product_sync_runs ADD CONSTRAINT product_sync_runs_sync_type_check CHECK (
    sync_type IN ('MVP_SYNC','OPENFOOTBALL','FOOTBALL_DATA_UK','HISTORY_BACKFILL',
        'FORECAST_REFRESH','CONTEXT_REPORTS','PUBLIC_REPORTS','EXTERNAL_PREDICTIONS',
        'EXTERNAL_PREDICTION_SETTLEMENT','FOTMOB_SYNC','PITCHAPI_SYNC','ALL_DATA',
        'MANUAL_BACKUP','STORAGE_LIFECYCLE','RESULT_RECOVERY','RIVALRY_MAINTENANCE',
        'OFFICIAL_SOURCES','SOCCERWAY_LIVE','SOCCERWAY_BACKFILL','STATISTICS_RECOVERY')
);
DROP TABLE football.provider_integrity_findings;
DROP FUNCTION football.guard_provider_integrity_finding();
DROP TABLE football.provider_integrity_assessments;
DROP FUNCTION football.guard_provider_integrity_assessment();
DROP TABLE football.provider_integrity_policies;
