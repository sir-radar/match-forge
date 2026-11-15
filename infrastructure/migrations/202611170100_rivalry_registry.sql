-- +goose Up
-- RivalryDefinitionV1 registry. Rivalry membership is display-only: no forecast,
-- feature, calibration, simulation or enrichment-hash input may read these tables.
-- Fixtures are matched through canonical team ids bound to registry clubs, so
-- provider ids, team-name spellings and home/away order never decide membership.

CREATE TABLE football.rivalry_registry_imports (
    import_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    registry_version text NOT NULL CHECK (registry_version <> ''),
    file_sha256 text NOT NULL CHECK (file_sha256 ~ '^[0-9a-f]{64}$'),
    imported_by text NOT NULL CHECK (imported_by <> ''),
    imported_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    summary jsonb NOT NULL CHECK (jsonb_typeof(summary) = 'object'),
    UNIQUE (registry_version, file_sha256)
);

-- A club is a real-world football club. Its key is the Wikidata item for
-- reference-backed clubs, or the canonical team that nominated a discovery
-- candidate. normalized_aliases use football.product.domain.normalize_team_name.
CREATE TABLE football.rivalry_clubs (
    club_key text PRIMARY KEY CHECK (club_key ~ '^(wikidata:Q[1-9][0-9]*|team:[0-9a-f-]{36})$'),
    name text NOT NULL CHECK (name <> ''),
    country text NOT NULL CHECK (country <> ''),
    aliases text[] NOT NULL CHECK (cardinality(aliases) > 0),
    normalized_aliases text[] NOT NULL CHECK (cardinality(normalized_aliases) > 0),
    founded date,
    dissolved date,
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp()
);

CREATE TABLE football.rivalry_definitions (
    rivalry_id text PRIMARY KEY CHECK (rivalry_id ~ '^[a-z0-9][a-z0-9-]{0,159}$'),
    name text NOT NULL CHECK (name <> '' AND length(name) <= 160),
    display_kind text NOT NULL CHECK (display_kind IN ('DERBY', 'RIVALRY')),
    rivalry_types text[] NOT NULL CHECK (
        cardinality(rivalry_types) > 0 AND rivalry_types <@ ARRAY[
            'SAME_CITY', 'REGIONAL', 'HISTORIC', 'CULTURAL_OR_POLITICAL', 'INSTITUTIONAL'
        ]::text[]),
    geographic_scope text NOT NULL CHECK (geographic_scope IN ('CITY', 'REGION', 'NATIONAL', 'INTERNATIONAL')),
    -- Friendlies stay out unless an entry is separately authorized to include them.
    competition_scope text[] NOT NULL DEFAULT ARRAY['LEAGUE', 'CUP']::text[] CHECK (
        cardinality(competition_scope) > 0
        AND competition_scope <@ ARRAY['LEAGUE', 'CUP', 'FRIENDLY']::text[]),
    valid_from date NOT NULL,
    valid_to date CHECK (valid_to IS NULL OR valid_to > valid_from),
    club_a text NOT NULL REFERENCES football.rivalry_clubs (club_key),
    club_b text NOT NULL REFERENCES football.rivalry_clubs (club_key),
    summary text NOT NULL CHECK (summary <> '' AND length(summary) <= 500),
    source_references jsonb NOT NULL CHECK (jsonb_typeof(source_references) = 'array'),
    review_status text NOT NULL CHECK (review_status IN ('VERIFIED', 'CANDIDATE', 'REJECTED', 'DISABLED')),
    origin text NOT NULL CHECK (origin IN ('REGISTRY', 'DISCOVERY', 'ADMIN')),
    registry_version text,
    discovery_reason text,
    reviewed_by text,
    reviewed_at timestamptz,
    notes text,
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK (club_a < club_b),
    -- Verification needs a reviewer and at least one linked reference; metadata
    -- such as a shared venue may nominate a candidate but never verifies it.
    CHECK (review_status <> 'VERIFIED' OR (
        reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL
        AND jsonb_path_exists(source_references, '$[*] ? (@.kind != "METADATA" && exists(@.url))')))
);

CREATE UNIQUE INDEX rivalry_definitions_pair_period_idx
    ON football.rivalry_definitions (club_a, club_b, valid_from);
CREATE INDEX rivalry_definitions_status_idx
    ON football.rivalry_definitions (review_status, name);

-- A canonical team belongs to at most one club. Several canonical teams may
-- belong to one club because providers can create separate identities for it.
-- A REJECTED row records an Admin decision and blocks automatic re-binding.
CREATE TABLE football.rivalry_team_bindings (
    club_key text NOT NULL REFERENCES football.rivalry_clubs (club_key),
    team_id uuid NOT NULL REFERENCES football.product_teams (team_id),
    status text NOT NULL CHECK (status IN ('ACTIVE', 'REJECTED')),
    method text NOT NULL CHECK (method IN ('NAME_COUNTRY', 'ADMIN', 'DISCOVERY_SOURCE')),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    decided_by text NOT NULL CHECK (decided_by <> ''),
    decided_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (club_key, team_id)
);

CREATE UNIQUE INDEX rivalry_team_bindings_one_active_club_idx
    ON football.rivalry_team_bindings (team_id) WHERE status = 'ACTIVE';

-- Append-only audit of imports, discovery, reviews, corrections and bindings.
CREATE TABLE football.rivalry_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_type text NOT NULL CHECK (subject_type IN ('RIVALRY', 'BINDING', 'IMPORT', 'DISCOVERY')),
    subject_id text NOT NULL CHECK (subject_id <> ''),
    action text NOT NULL CHECK (action <> ''),
    actor text NOT NULL CHECK (actor <> ''),
    reason text,
    before jsonb,
    after jsonb,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp()
);
CREATE INDEX rivalry_events_subject_idx ON football.rivalry_events (subject_type, subject_id, event_id);

CREATE TRIGGER rivalry_events_immutable BEFORE UPDATE OR DELETE ON football.rivalry_events
    FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER rivalry_events_no_truncate BEFORE TRUNCATE ON football.rivalry_events
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- The one fixture lookup. Two index probes per fixture; no forecast is read.
-- Kickoff date is taken in UTC so validity never depends on a viewer's zone.
-- +goose StatementBegin
CREATE FUNCTION football.fixture_rivalry(
    home_team uuid, away_team uuid, kickoff timestamptz,
    competition_type text, competition_name text
) RETURNS TABLE (
    rivalry_id text, name text, display_kind text, rivalry_types text[], summary text
) LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT d.rivalry_id, d.name, d.display_kind, d.rivalry_types, d.summary
    FROM football.rivalry_team_bindings home_binding
    JOIN football.rivalry_team_bindings away_binding
      ON away_binding.team_id = away_team AND away_binding.status = 'ACTIVE'
    JOIN football.rivalry_definitions d
      ON d.club_a = LEAST(home_binding.club_key, away_binding.club_key)
     AND d.club_b = GREATEST(home_binding.club_key, away_binding.club_key)
    WHERE home_binding.team_id = home_team AND home_binding.status = 'ACTIVE'
      AND home_binding.club_key <> away_binding.club_key
      AND d.review_status = 'VERIFIED'
      AND (kickoff AT TIME ZONE 'UTC')::date >= d.valid_from
      AND (d.valid_to IS NULL OR (kickoff AT TIME ZONE 'UTC')::date < d.valid_to)
      AND football.product_competition_scope(competition_type, competition_name) = ANY (d.competition_scope)
    ORDER BY d.valid_from DESC, d.rivalry_id
    LIMIT 1
$$;
-- +goose StatementEnd

-- Scheduled binding refresh and candidate discovery run through the existing
-- sync runner in their own lane.
ALTER TABLE football.product_sync_runs DROP CONSTRAINT product_sync_runs_sync_type_check;
ALTER TABLE football.product_sync_runs ADD CONSTRAINT product_sync_runs_sync_type_check CHECK (
    sync_type IN ('MVP_SYNC','OPENFOOTBALL','FOOTBALL_DATA_UK','HISTORY_BACKFILL',
        'FORECAST_REFRESH','CONTEXT_REPORTS','PUBLIC_REPORTS','EXTERNAL_PREDICTIONS',
        'EXTERNAL_PREDICTION_SETTLEMENT','FOTMOB_SYNC','PITCHAPI_SYNC','ALL_DATA',
        'MANUAL_BACKUP','STORAGE_LIFECYCLE','RESULT_RECOVERY','RIVALRY_MAINTENANCE')
);

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE sync_type
        WHEN 'FOTMOB_SYNC' THEN ARRAY['LIVE_FOTMOB']
        WHEN 'PITCHAPI_SYNC' THEN ARRAY['LIVE_PITCHAPI']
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

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text) RETURNS text[]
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
DELETE FROM football.product_sync_runs WHERE sync_type = 'RIVALRY_MAINTENANCE';
ALTER TABLE football.product_sync_runs DROP CONSTRAINT product_sync_runs_sync_type_check;
ALTER TABLE football.product_sync_runs ADD CONSTRAINT product_sync_runs_sync_type_check CHECK (
    sync_type IN ('MVP_SYNC','OPENFOOTBALL','FOOTBALL_DATA_UK','HISTORY_BACKFILL',
        'FORECAST_REFRESH','CONTEXT_REPORTS','PUBLIC_REPORTS','EXTERNAL_PREDICTIONS',
        'EXTERNAL_PREDICTION_SETTLEMENT','FOTMOB_SYNC','PITCHAPI_SYNC','ALL_DATA',
        'MANUAL_BACKUP','STORAGE_LIFECYCLE','RESULT_RECOVERY')
);
DROP FUNCTION football.fixture_rivalry(uuid, uuid, timestamptz, text, text);
DROP TABLE football.rivalry_events;
DROP TABLE football.rivalry_team_bindings;
DROP TABLE football.rivalry_definitions;
DROP TABLE football.rivalry_clubs;
DROP TABLE football.rivalry_registry_imports;
