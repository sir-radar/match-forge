-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds nullable verified-timezone columns, checked to carry their authority and HTTPS evidence, to official source scopes and a new immutable extraction table. Previous builds neither read nor write them, so the checks never refuse their writes."}
-- +goose Up
-- A verified IANA timezone for a scope's local kickoff times, with the
-- authority that establishes it. Without one, local times stay DATE_ONLY.
ALTER TABLE football.official_source_scopes
    ADD COLUMN kickoff_timezone text
        CHECK (kickoff_timezone ~ '^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$'),
    ADD COLUMN kickoff_timezone_evidence jsonb,
    ADD CONSTRAINT official_source_scopes_timezone_evidence_check CHECK (
        (kickoff_timezone IS NULL) = (kickoff_timezone_evidence IS NULL)
        AND (kickoff_timezone_evidence IS NULL OR (
            jsonb_typeof(kickoff_timezone_evidence) = 'object'
            AND kickoff_timezone_evidence->>'evidence_url' ~ '^https://'
            AND btrim(coalesce(kickoff_timezone_evidence->>'authority', '')) <> '')));

-- Each parse of an immutable snapshot by one adapter version under one
-- timezone rule. Re-extraction after a verified timezone or adapter change adds
-- a row; earlier rows stay as they were, so earlier reads are reproducible.
CREATE TABLE football.official_source_extractions (
    extraction_id uuid PRIMARY KEY DEFAULT uuidv7(),
    snapshot_id uuid NOT NULL REFERENCES football.official_source_snapshots,
    adapter text NOT NULL CHECK (adapter ~ '^[A-Z][A-Z0-9_]*$'),
    extraction_version text NOT NULL CHECK (extraction_version ~ '^[a-z0-9_.-]{1,40}$'),
    kickoff_timezone text,
    run_id uuid REFERENCES football.product_sync_runs (run_id),
    records_seen integer NOT NULL CHECK (records_seen >= 0),
    fixtures integer NOT NULL CHECK (fixtures >= 0),
    results integer NOT NULL CHECK (results >= 0),
    exact_kickoffs integer NOT NULL CHECK (exact_kickoffs >= 0),
    date_only_kickoffs integer NOT NULL CHECK (date_only_kickoffs >= 0),
    -- Finding counts by rule code and a bounded sample of messages.
    finding_counts jsonb NOT NULL DEFAULT '{}',
    findings jsonb NOT NULL DEFAULT '[]',
    extracted_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK (exact_kickoffs + date_only_kickoffs = fixtures)
);
CREATE UNIQUE INDEX official_source_extractions_identity_idx
    ON football.official_source_extractions
    (snapshot_id, adapter, extraction_version, coalesce(kickoff_timezone, ''));
CREATE TRIGGER official_source_extractions_immutable BEFORE UPDATE OR DELETE ON football.official_source_extractions
    FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER official_source_extractions_no_truncate BEFORE TRUNCATE ON football.official_source_extractions
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- +goose Down
DROP TABLE football.official_source_extractions;
ALTER TABLE football.official_source_scopes
    DROP CONSTRAINT official_source_scopes_timezone_evidence_check,
    DROP COLUMN kickoff_timezone_evidence,
    DROP COLUMN kickoff_timezone;
