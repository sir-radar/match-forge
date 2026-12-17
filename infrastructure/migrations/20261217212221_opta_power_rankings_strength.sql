-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Registers opta_power_rankings in football.providers and creates physically separate Opta Power Rankings tables (opta_men_club_rankings, opta_women_club_rankings, opta_men_league_rankings, opta_women_league_rankings, opta_power_rankings_sync_runs) without modifying StatsUltra tables or team_elo_history."}
-- +goose Up
INSERT INTO football.providers (code, name, source_type)
VALUES ('opta_power_rankings', 'Opta Power Rankings', 'http_api')
ON CONFLICT (code) DO NOTHING;

CREATE TABLE football.opta_men_club_rankings (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL DEFAULT 'opta_power_rankings'
        REFERENCES football.providers (code) CHECK (provider_code = 'opta_power_rankings'),
    gender text NOT NULL DEFAULT 'MEN' CHECK (gender = 'MEN'),
    observed_date date NOT NULL,
    source_published_date date,
    source_updated_at timestamptz,
    ingested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    contestant_id text NOT NULL CHECK (btrim(contestant_id) <> ''),
    opta_id integer,
    club_name text CHECK (club_name IS NULL OR btrim(club_name) <> ''),
    short_name text,
    full_club_name text,
    club_code text,
    country_id text,
    country_name text,
    confederation_id text,
    confederation_name text,
    league_id text,
    league_name text,
    canonical_team_id uuid REFERENCES football.teams (id),
    canonical_competition_id uuid REFERENCES football.competitions (id),
    mapping_status text NOT NULL DEFAULT 'UNMATCHED'
        CHECK (mapping_status IN ('MATCHED', 'UNMATCHED', 'AMBIGUOUS')),
    global_rank integer NOT NULL CHECK (global_rank > 0),
    confederation_rank integer CHECK (confederation_rank IS NULL OR confederation_rank > 0),
    league_global_rank integer CHECK (league_global_rank IS NULL OR league_global_rank > 0),
    league_confederation_rank integer CHECK (
        league_confederation_rank IS NULL OR league_confederation_rank > 0
    ),
    current_rating double precision NOT NULL CHECK (
        current_rating >= 0 AND current_rating <= 100
    ),
    highest_season_rating double precision,
    lowest_season_rating double precision,
    season_average_rating double precision,
    last_week_rating double precision,
    last_week_global_rank integer,
    last_week_confederation_rank integer,
    rank_7d_delta integer,
    rating_7d_delta double precision,
    tournaments jsonb NOT NULL DEFAULT '[]'::jsonb,
    source_url text,
    raw_payload_sha256 football.sha256_hex NOT NULL,
    UNIQUE (observed_date, contestant_id)
);

CREATE INDEX opta_men_club_rankings_date_rank_idx
    ON football.opta_men_club_rankings (observed_date DESC, global_rank ASC);

CREATE INDEX opta_men_club_rankings_team_idx
    ON football.opta_men_club_rankings (canonical_team_id, observed_date DESC)
    WHERE canonical_team_id IS NOT NULL;

CREATE TABLE football.opta_women_club_rankings (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL DEFAULT 'opta_power_rankings'
        REFERENCES football.providers (code) CHECK (provider_code = 'opta_power_rankings'),
    gender text NOT NULL DEFAULT 'WOMEN' CHECK (gender = 'WOMEN'),
    observed_date date NOT NULL,
    source_published_date date,
    source_updated_at timestamptz,
    ingested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    contestant_id text NOT NULL CHECK (btrim(contestant_id) <> ''),
    opta_id integer,
    club_name text CHECK (club_name IS NULL OR btrim(club_name) <> ''),
    short_name text,
    full_club_name text,
    club_code text,
    country_id text,
    country_name text,
    confederation_id text,
    confederation_name text,
    league_id text,
    league_name text,
    canonical_team_id uuid REFERENCES football.teams (id),
    canonical_competition_id uuid REFERENCES football.competitions (id),
    mapping_status text NOT NULL DEFAULT 'UNMATCHED'
        CHECK (mapping_status IN ('MATCHED', 'UNMATCHED', 'AMBIGUOUS')),
    global_rank integer NOT NULL CHECK (global_rank > 0),
    confederation_rank integer CHECK (confederation_rank IS NULL OR confederation_rank > 0),
    league_global_rank integer CHECK (league_global_rank IS NULL OR league_global_rank > 0),
    league_confederation_rank integer CHECK (
        league_confederation_rank IS NULL OR league_confederation_rank > 0
    ),
    current_rating double precision NOT NULL CHECK (
        current_rating >= 0 AND current_rating <= 100
    ),
    highest_season_rating double precision,
    lowest_season_rating double precision,
    season_average_rating double precision,
    last_week_rating double precision,
    last_week_global_rank integer,
    last_week_confederation_rank integer,
    rank_7d_delta integer,
    rating_7d_delta double precision,
    tournaments jsonb NOT NULL DEFAULT '[]'::jsonb,
    source_url text,
    raw_payload_sha256 football.sha256_hex NOT NULL,
    UNIQUE (observed_date, contestant_id)
);

CREATE INDEX opta_women_club_rankings_date_rank_idx
    ON football.opta_women_club_rankings (observed_date DESC, global_rank ASC);

CREATE INDEX opta_women_club_rankings_team_idx
    ON football.opta_women_club_rankings (canonical_team_id, observed_date DESC)
    WHERE canonical_team_id IS NOT NULL;

CREATE TABLE football.opta_men_league_rankings (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL DEFAULT 'opta_power_rankings'
        REFERENCES football.providers (code) CHECK (provider_code = 'opta_power_rankings'),
    gender text NOT NULL DEFAULT 'MEN' CHECK (gender = 'MEN'),
    observed_date date NOT NULL,
    source_published_date date,
    source_updated_at timestamptz,
    ingested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    league_id text NOT NULL CHECK (btrim(league_id) <> ''),
    league_name text NOT NULL CHECK (btrim(league_name) <> ''),
    country_id text,
    country_name text,
    confederation_id text,
    confederation_name text,
    canonical_competition_id uuid REFERENCES football.competitions (id),
    mapping_status text NOT NULL DEFAULT 'UNMATCHED'
        CHECK (mapping_status IN ('MATCHED', 'UNMATCHED', 'AMBIGUOUS')),
    league_size integer NOT NULL CHECK (league_size > 0),
    global_rank integer CHECK (global_rank IS NULL OR global_rank > 0),
    last_week_global_rank integer,
    confederation_rank integer CHECK (confederation_rank IS NULL OR confederation_rank > 0),
    last_week_confederation_rank integer,
    season_average_rating double precision NOT NULL CHECK (
        season_average_rating >= 0 AND season_average_rating <= 100
    ),
    last_week_season_average_rating double precision,
    top_10_rating double precision,
    top_5_rating double precision,
    rank_7d_delta integer,
    rating_7d_delta double precision,
    rating_source text NOT NULL CHECK (
        rating_source IN ('source_reported', 'derived_from_opta_club_ratings')
    ),
    derivation_method text,
    completeness_ratio double precision CHECK (
        completeness_ratio IS NULL OR (completeness_ratio >= 0 AND completeness_ratio <= 1)
    ),
    source_url text,
    raw_payload_sha256 football.sha256_hex NOT NULL,
    UNIQUE (observed_date, league_id, rating_source)
);

CREATE INDEX opta_men_league_rankings_date_rank_idx
    ON football.opta_men_league_rankings (observed_date DESC, global_rank ASC);

CREATE INDEX opta_men_league_rankings_comp_idx
    ON football.opta_men_league_rankings (canonical_competition_id, observed_date DESC)
    WHERE canonical_competition_id IS NOT NULL;

CREATE TABLE football.opta_women_league_rankings (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL DEFAULT 'opta_power_rankings'
        REFERENCES football.providers (code) CHECK (provider_code = 'opta_power_rankings'),
    gender text NOT NULL DEFAULT 'WOMEN' CHECK (gender = 'WOMEN'),
    observed_date date NOT NULL,
    source_published_date date,
    source_updated_at timestamptz,
    ingested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    league_id text NOT NULL CHECK (btrim(league_id) <> ''),
    league_name text NOT NULL CHECK (btrim(league_name) <> ''),
    country_id text,
    country_name text,
    confederation_id text,
    confederation_name text,
    canonical_competition_id uuid REFERENCES football.competitions (id),
    mapping_status text NOT NULL DEFAULT 'UNMATCHED'
        CHECK (mapping_status IN ('MATCHED', 'UNMATCHED', 'AMBIGUOUS')),
    league_size integer NOT NULL CHECK (league_size > 0),
    global_rank integer CHECK (global_rank IS NULL OR global_rank > 0),
    last_week_global_rank integer,
    confederation_rank integer CHECK (confederation_rank IS NULL OR confederation_rank > 0),
    last_week_confederation_rank integer,
    season_average_rating double precision NOT NULL CHECK (
        season_average_rating >= 0 AND season_average_rating <= 100
    ),
    last_week_season_average_rating double precision,
    top_10_rating double precision,
    top_5_rating double precision,
    rank_7d_delta integer,
    rating_7d_delta double precision,
    rating_source text NOT NULL CHECK (
        rating_source IN ('source_reported', 'derived_from_opta_club_ratings')
    ),
    derivation_method text,
    completeness_ratio double precision CHECK (
        completeness_ratio IS NULL OR (completeness_ratio >= 0 AND completeness_ratio <= 1)
    ),
    source_url text,
    raw_payload_sha256 football.sha256_hex NOT NULL,
    UNIQUE (observed_date, league_id, rating_source)
);

CREATE INDEX opta_women_league_rankings_date_rank_idx
    ON football.opta_women_league_rankings (observed_date DESC, global_rank ASC);

CREATE INDEX opta_women_league_rankings_comp_idx
    ON football.opta_women_league_rankings (canonical_competition_id, observed_date DESC)
    WHERE canonical_competition_id IS NOT NULL;

CREATE TABLE football.opta_power_rankings_sync_runs (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL DEFAULT 'opta_power_rankings'
        REFERENCES football.providers (code) CHECK (provider_code = 'opta_power_rankings'),
    dataset_scope text NOT NULL CHECK (
        dataset_scope IN ('MEN_CLUBS', 'WOMEN_CLUBS', 'MEN_LEAGUES', 'WOMEN_LEAGUES')
    ),
    gender text NOT NULL CHECK (gender IN ('MEN', 'WOMEN')),
    status text NOT NULL CHECK (status IN ('RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED')),
    freshness_status text NOT NULL DEFAULT 'UNKNOWN' CHECK (
        freshness_status IN ('CURRENT', 'STALE', 'AWAITING_PUBLICATION', 'UNKNOWN')
    ),
    scheduled_for timestamptz,
    observed_date date NOT NULL,
    source_published_date date,
    source_updated_at timestamptz,
    source_url text,
    retrieved_count integer NOT NULL DEFAULT 0 CHECK (retrieved_count >= 0),
    parsed_count integer NOT NULL DEFAULT 0 CHECK (parsed_count >= 0),
    accepted_count integer NOT NULL DEFAULT 0 CHECK (accepted_count >= 0),
    rejected_count integer NOT NULL DEFAULT 0 CHECK (rejected_count >= 0),
    imported_count integer NOT NULL DEFAULT 0 CHECK (imported_count >= 0),
    updated_count integer NOT NULL DEFAULT 0 CHECK (updated_count >= 0),
    unchanged_count integer NOT NULL DEFAULT 0 CHECK (unchanged_count >= 0),
    matched_count integer NOT NULL DEFAULT 0 CHECK (matched_count >= 0),
    unmatched_count integer NOT NULL DEFAULT 0 CHECK (unmatched_count >= 0),
    ambiguous_count integer NOT NULL DEFAULT 0 CHECK (ambiguous_count >= 0),
    missing_count integer NOT NULL DEFAULT 0 CHECK (missing_count >= 0),
    rating_source text,
    raw_payload_sha256 football.sha256_hex,
    rejection_diagnostics jsonb NOT NULL DEFAULT '[]'::jsonb,
    error_message text,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz
);

CREATE INDEX opta_power_rankings_sync_runs_scope_idx
    ON football.opta_power_rankings_sync_runs (dataset_scope, started_at DESC);

-- +goose Down
DROP TABLE IF EXISTS football.opta_power_rankings_sync_runs;
DROP TABLE IF EXISTS football.opta_women_league_rankings;
DROP TABLE IF EXISTS football.opta_men_league_rankings;
DROP TABLE IF EXISTS football.opta_women_club_rankings;
DROP TABLE IF EXISTS football.opta_men_club_rankings;
