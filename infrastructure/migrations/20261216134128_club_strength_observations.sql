-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Registers statsultra in football.providers and creates new tables football.club_strength_observations and football.club_strength_sync_runs without modifying existing tables, constraints, or team_elo_history."}
-- +goose Up
INSERT INTO football.providers (code, name, source_type)
VALUES ('statsultra', 'StatsUltra', 'http_api')
ON CONFLICT (code) DO NOTHING;

CREATE TABLE football.club_strength_observations (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL REFERENCES football.providers (code),
    observed_date date NOT NULL,
    source_updated_at timestamptz,
    ingested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    provider_club_key text NOT NULL CHECK (btrim(provider_club_key) <> ''),
    club_name text NOT NULL CHECK (btrim(club_name) <> ''),
    club_abbreviation text,
    league_name text NOT NULL CHECK (btrim(league_name) <> ''),
    country_name text NOT NULL CHECK (btrim(country_name) <> ''),
    country_code text,
    canonical_team_id uuid REFERENCES football.teams (id),
    canonical_competition_id uuid REFERENCES football.competitions (id),
    overall_rating double precision NOT NULL CHECK (
        overall_rating > '-Infinity'::double precision
        AND overall_rating < 'Infinity'::double precision
    ),
    attack_rating double precision CHECK (
        attack_rating IS NULL
        OR (
            attack_rating > '-Infinity'::double precision
            AND attack_rating < 'Infinity'::double precision
        )
    ),
    defence_rating double precision CHECK (
        defence_rating IS NULL
        OR (
            defence_rating > '-Infinity'::double precision
            AND defence_rating < 'Infinity'::double precision
        )
    ),
    global_rank integer NOT NULL CHECK (global_rank > 0),
    attack_rank integer CHECK (attack_rank IS NULL OR attack_rank > 0),
    defence_rank integer CHECK (defence_rank IS NULL OR defence_rank > 0),
    league_rank integer CHECK (league_rank IS NULL OR league_rank > 0),
    league_size integer CHECK (league_size IS NULL OR league_size > 0),
    rank_7d_delta integer,
    rating_7d_delta double precision,
    rating_90d_delta double precision,
    trend_series jsonb,
    source_url text,
    raw_payload_sha256 football.sha256_hex NOT NULL,
    UNIQUE (provider_code, observed_date, provider_club_key)
);

CREATE INDEX club_strength_observations_date_rank_idx
    ON football.club_strength_observations (provider_code, observed_date DESC, global_rank ASC);

CREATE INDEX club_strength_observations_team_idx
    ON football.club_strength_observations (canonical_team_id, provider_code, observed_date DESC)
    WHERE canonical_team_id IS NOT NULL;

CREATE TABLE football.club_strength_sync_runs (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL REFERENCES football.providers (code),
    status text NOT NULL CHECK (status IN ('RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED')),
    observed_date date NOT NULL,
    source_updated_at timestamptz,
    expected_club_count integer,
    discovered_club_count integer NOT NULL DEFAULT 0,
    imported_count integer NOT NULL DEFAULT 0,
    updated_count integer NOT NULL DEFAULT 0,
    unchanged_count integer NOT NULL DEFAULT 0,
    resolved_club_count integer NOT NULL DEFAULT 0,
    unresolved_club_count integer NOT NULL DEFAULT 0,
    missing_club_count integer NOT NULL DEFAULT 0,
    raw_payload_sha256 football.sha256_hex,
    error_message text,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz
);

CREATE INDEX club_strength_sync_runs_latest_idx
    ON football.club_strength_sync_runs (provider_code, started_at DESC);

-- +goose Down
DROP TABLE IF EXISTS football.club_strength_sync_runs;
DROP TABLE IF EXISTS football.club_strength_observations;
DELETE FROM football.providers WHERE code = 'statsultra';
