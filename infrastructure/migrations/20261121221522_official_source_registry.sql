-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Creates the official-source registry tables and inserts the single default discovery-settings row into the new official_source_settings table while migrating (discovery off). No existing row changes. It replaces the product_sync_runs sync_type CHECK with a superset that adds OFFICIAL_SOURCES and redefines sync_run_lanes(text, jsonb) with OFFICIAL_SOURCES branches only; every existing sync type keeps its lanes. Immutability triggers fire only on the new tables, which previous builds never read or write."}
-- +goose Up
-- Durable official-source registry. config/official-source-catalog.json seeds it;
-- Admin proposals and discovery add publishers and scopes without code changes.
-- Nothing here writes canonical football data.
CREATE TABLE football.official_source_publishers (
    publisher_code text PRIMARY KEY CHECK (publisher_code ~ '^[a-z][a-z0-9_]{0,62}$'),
    publisher_name text NOT NULL CHECK (btrim(publisher_name) <> '' AND length(publisher_name) <= 200),
    region text NOT NULL CHECK (region IN ('GLOBAL','EUROPE','AFRICA','AMERICAS','ASIA','OCEANIA')),
    country_code text CHECK (country_code ~ '^[A-Z]{2}$'),
    website text NOT NULL CHECK (website ~ '^https://'),
    -- Lowercase hostname without a leading www. One publisher per domain.
    canonical_domain text NOT NULL UNIQUE CHECK (canonical_domain ~ '^[a-z0-9.-]+$'),
    aliases text[] NOT NULL DEFAULT '{}',
    ownership_evidence_urls text[] NOT NULL DEFAULT '{}',
    terms_url text CHECK (terms_url ~ '^https://'),
    terms_notes text,
    origin text NOT NULL CHECK (origin IN ('CATALOG','ADMIN','DISCOVERY')),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp()
);
-- Names are not unique (two leagues use "Ligue de Football Professionnel"), so
-- a matching name is a duplicate warning rather than a constraint.
CREATE INDEX official_source_publishers_name_idx
    ON football.official_source_publishers (lower(publisher_name));

CREATE TABLE football.official_source_scopes (
    publisher_code text NOT NULL REFERENCES football.official_source_publishers,
    scope_code text NOT NULL CHECK (scope_code ~ '^[a-z][a-z0-9_]{0,62}$'),
    name text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 200),
    url text NOT NULL CHECK (url ~ '^https://'),
    status text NOT NULL CHECK (status IN (
        'DISCOVERED','INSPECTION_REQUIRED','ACCESS_RESTRICTED','EXTRACTABLE','MAPPING_REQUIRED',
        'ADAPTER_REQUIRED','ADMITTED','ENABLED','PAUSED','BLOCKED','REJECTED','RETIRED')),
    reason_code text NOT NULL CHECK (reason_code ~ '^[A-Z][A-Z0-9_]*$'),
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    evidence_urls text[] NOT NULL DEFAULT '{}',
    competition_type text,
    gender text,
    age_category text,
    season_label text CHECK (season_label IS NULL OR btrim(season_label) <> ''),
    score_basis text CHECK (score_basis IN ('REGULATION_90','EXTRA_TIME','PENALTY_SHOOTOUT')),
    acquisition_method text,
    resources text[],
    -- A code-owned parser from football.product.official_sources.ADAPTERS.
    adapter text CHECK (adapter ~ '^[A-Z][A-Z0-9_]*$'),
    -- The competition code inside the resource, such as a CSV Div value.
    source_competition_code text CHECK (source_competition_code ~ '^[A-Za-z0-9._-]{1,40}$'),
    -- Explicit crosswalk to a MatchForge competition, set by an Admin mapping.
    competition_id uuid REFERENCES football.product_competitions (competition_id),
    origin text NOT NULL CHECK (origin IN ('CATALOG','ADMIN','DISCOVERY')),
    discovery jsonb,
    inspection jsonb,
    inspected_at timestamptz,
    schedule_interval_hours integer CHECK (schedule_interval_hours BETWEEN 1 AND 720),
    -- Bumped by every Admin change; catalog reseeds only touch revision 1.
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (publisher_code, scope_code),
    -- Admission needs evidence, a supported adapter, a mapped competition and a score basis.
    CONSTRAINT official_source_scopes_admission_check CHECK (
        status NOT IN ('ADMITTED','ENABLED','PAUSED') OR (
            cardinality(evidence_urls) > 0 AND adapter IS NOT NULL
            AND competition_id IS NOT NULL AND score_basis IS NOT NULL)),
    CONSTRAINT official_source_scopes_schedule_check CHECK (
        status <> 'ENABLED' OR schedule_interval_hours IS NOT NULL)
);
-- Several competitions can share one landing page, so a scope is unique by
-- name and season within its publisher, not by URL.
CREATE UNIQUE INDEX official_source_scopes_name_idx
    ON football.official_source_scopes (publisher_code, lower(name), coalesce(season_label, ''));
CREATE INDEX official_source_scopes_status_idx ON football.official_source_scopes (status);
CREATE INDEX official_source_scopes_competition_idx
    ON football.official_source_scopes (competition_id) WHERE competition_id IS NOT NULL;

CREATE TABLE football.official_source_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    publisher_code text NOT NULL,
    scope_code text,
    action text NOT NULL CHECK (action ~ '^[A-Z][A-Z_]*$'),
    from_status text,
    to_status text,
    actor text NOT NULL CHECK (actor <> ''),
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    details jsonb NOT NULL DEFAULT '{}',
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp()
);
CREATE INDEX official_source_events_subject_idx
    ON football.official_source_events (publisher_code, scope_code, event_id DESC);
CREATE TRIGGER official_source_events_immutable BEFORE UPDATE OR DELETE ON football.official_source_events
    FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER official_source_events_no_truncate BEFORE TRUNCATE ON football.official_source_events
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- Immutable raw resources acquired for a scope. The bytes live under the data
-- root; a repeated identical resource is recorded once.
CREATE TABLE football.official_source_snapshots (
    snapshot_id uuid PRIMARY KEY DEFAULT uuidv7(),
    publisher_code text NOT NULL,
    scope_code text NOT NULL,
    run_id uuid REFERENCES football.product_sync_runs (run_id),
    url text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes integer NOT NULL CHECK (size_bytes >= 0),
    content_type text NOT NULL,
    raw_path text NOT NULL,
    adapter text NOT NULL,
    records_seen integer NOT NULL CHECK (records_seen >= 0),
    fixtures integer NOT NULL CHECK (fixtures >= 0),
    results integer NOT NULL CHECK (results >= 0),
    findings jsonb NOT NULL DEFAULT '[]',
    acquired_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    FOREIGN KEY (publisher_code, scope_code) REFERENCES football.official_source_scopes,
    UNIQUE (publisher_code, scope_code, sha256)
);
CREATE TRIGGER official_source_snapshots_immutable BEFORE UPDATE OR DELETE ON football.official_source_snapshots
    FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();

-- Singleton discovery settings and the catalog revision the registry holds.
CREATE TABLE football.official_source_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    discovery_enabled boolean NOT NULL DEFAULT false,
    discovery_interval_hours integer NOT NULL DEFAULT 168 CHECK (discovery_interval_hours BETWEEN 1 AND 2160),
    discovery_max_candidates integer NOT NULL DEFAULT 25 CHECK (discovery_max_candidates BETWEEN 1 AND 200),
    catalog_sha256 text CHECK (catalog_sha256 ~ '^[0-9a-f]{64}$'),
    catalog_reconciled_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp()
);
INSERT INTO football.official_source_settings DEFAULT VALUES;

ALTER TABLE football.product_sync_runs DROP CONSTRAINT product_sync_runs_sync_type_check;
ALTER TABLE football.product_sync_runs ADD CONSTRAINT product_sync_runs_sync_type_check CHECK (
    sync_type IN ('MVP_SYNC','OPENFOOTBALL','FOOTBALL_DATA_UK','HISTORY_BACKFILL',
        'FORECAST_REFRESH','CONTEXT_REPORTS','PUBLIC_REPORTS','EXTERNAL_PREDICTIONS',
        'EXTERNAL_PREDICTION_SETTLEMENT','FOTMOB_SYNC','PITCHAPI_SYNC','ALL_DATA',
        'MANUAL_BACKUP','STORAGE_LIFECYCLE','RESULT_RECOVERY','RIVALRY_MAINTENANCE',
        'OFFICIAL_SOURCES')
);

-- A scope job holds only its own lane, so publishers run independently and one
-- scope never runs twice at once. Catalog and discovery jobs have one lane each.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text, parameters jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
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
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM football.product_sync_run_lane_claims WHERE lane LIKE 'OFFICIAL_SOURCE%') THEN
        RAISE EXCEPTION 'let active official source jobs finish before rolling back';
    END IF;
END;
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text, parameters jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN sync_type='EXTERNAL_PREDICTIONS' AND nullif(parameters->>'source','') IS NOT NULL
            THEN ARRAY['EXTERNAL_SOURCE:' || (parameters->>'source')]
        ELSE football.sync_run_lanes(sync_type)
    END
$$;
-- +goose StatementEnd
DROP TABLE football.official_source_snapshots;
DELETE FROM football.product_sync_runs WHERE sync_type = 'OFFICIAL_SOURCES';
ALTER TABLE football.product_sync_runs DROP CONSTRAINT product_sync_runs_sync_type_check;
ALTER TABLE football.product_sync_runs ADD CONSTRAINT product_sync_runs_sync_type_check CHECK (
    sync_type IN ('MVP_SYNC','OPENFOOTBALL','FOOTBALL_DATA_UK','HISTORY_BACKFILL',
        'FORECAST_REFRESH','CONTEXT_REPORTS','PUBLIC_REPORTS','EXTERNAL_PREDICTIONS',
        'EXTERNAL_PREDICTION_SETTLEMENT','FOTMOB_SYNC','PITCHAPI_SYNC','ALL_DATA',
        'MANUAL_BACKUP','STORAGE_LIFECYCLE','RESULT_RECOVERY','RIVALRY_MAINTENANCE')
);
DROP TABLE football.official_source_settings;
DROP TABLE football.official_source_events;
DROP TABLE football.official_source_scopes;
DROP TABLE football.official_source_publishers;
