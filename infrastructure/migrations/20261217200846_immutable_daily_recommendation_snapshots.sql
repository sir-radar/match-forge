-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds new daily_recommendation_snapshots, daily_recommendation_items, and daily_recommendation_odds_state tables, indexes, and immutability trigger functions; existing tables, reads, and writes remain untouched and compatible."}
-- +goose Up

CREATE TABLE football.daily_recommendation_snapshots (
    snapshot_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    recommendation_date date NOT NULL,
    timezone text NOT NULL,
    scope text NOT NULL DEFAULT 'DEFAULT',
    generation_status text NOT NULL CHECK (generation_status IN ('NOT_STARTED', 'GENERATING', 'FAILED', 'PUBLISHED')),
    policy_version bigint NOT NULL DEFAULT 0,
    global_default_threshold_pct double precision NOT NULL DEFAULT 80.0,
    model_version_summary text NOT NULL DEFAULT '',
    strategy_version text NOT NULL DEFAULT 'v1',
    odds_provider text NOT NULL DEFAULT '',
    odds_bookmaker_key text NOT NULL DEFAULT '',
    odds_bookmaker_name text NOT NULL DEFAULT '',
    total_fixtures integer NOT NULL DEFAULT 0,
    qualifying_fixtures integer NOT NULL DEFAULT 0,
    recommended_fixtures integer NOT NULL DEFAULT 0,
    total_recommendations integer NOT NULL DEFAULT 0,
    qualifying_markets_evaluated integer NOT NULL DEFAULT 0,
    odds_matched_markets integer NOT NULL DEFAULT 0,
    probability_only_fixtures_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    summary_metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    is_empty boolean NOT NULL DEFAULT false,
    generation_started_at timestamptz,
    generated_at timestamptz,
    published_at timestamptz,
    failure_reason text,
    generation_attempt integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (recommendation_date, timezone, scope)
);

CREATE INDEX daily_recommendation_snapshots_status_idx
    ON football.daily_recommendation_snapshots (generation_status, recommendation_date DESC);

CREATE TABLE football.daily_recommendation_items (
    item_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    snapshot_id uuid NOT NULL REFERENCES football.daily_recommendation_snapshots(snapshot_id) ON DELETE CASCADE,
    strategy_id text NOT NULL CHECK (strategy_id IN ('STANDARD', 'ONE_PICK_PER_FEATURE')),
    fixture_id uuid NOT NULL REFERENCES football.product_fixtures(fixture_id) ON DELETE CASCADE,
    recommendation_date date NOT NULL,
    timezone text NOT NULL,
    competition_id uuid NOT NULL,
    competition_name text NOT NULL,
    competition_country text NOT NULL DEFAULT '',
    competition_continent text NOT NULL DEFAULT '',
    competition_season text NOT NULL DEFAULT '',
    competition_snapshot_json jsonb NOT NULL,
    home_team_id uuid NOT NULL,
    home_team_name text NOT NULL,
    away_team_id uuid NOT NULL,
    away_team_name text NOT NULL,
    original_kickoff_at timestamptz NOT NULL,
    fixture_snapshot_json jsonb NOT NULL,
    feature_key text NOT NULL DEFAULT '',
    feature_label text NOT NULL DEFAULT '',
    selection_note text NOT NULL DEFAULT '',
    feature_candidate_count integer NOT NULL DEFAULT 0,
    market_id text NOT NULL,
    market_name text NOT NULL,
    market_category text NOT NULL,
    market_line text,
    selection_key text NOT NULL,
    selection_label text NOT NULL,
    market_qualifiers_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    fixture_rank_order integer NOT NULL DEFAULT 0,
    rank_position integer NOT NULL,
    eligible_market_count integer NOT NULL DEFAULT 1,
    odds_matched_count integer NOT NULL DEFAULT 1,
    qualifying_markets_count integer NOT NULL DEFAULT 1,
    model_probability double precision NOT NULL,
    probability_pct double precision NOT NULL,
    confidence_score double precision,
    threshold_pct double precision NOT NULL,
    threshold_source text NOT NULL,
    model_id text NOT NULL,
    model_version text NOT NULL,
    forecast_id uuid NOT NULL,
    model_agreement_count integer NOT NULL DEFAULT 1,
    strategy_version text NOT NULL DEFAULT 'v1',
    reasons_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    comparison_note text NOT NULL DEFAULT '',
    alignment_json jsonb,
    metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    original_recommended_odds double precision,
    original_odds_provider text,
    original_bookmaker_key text,
    original_bookmaker_name text,
    original_odds_observed_at timestamptz,
    original_implied_probability_pct double precision,
    original_estimated_ev_pct double precision,
    generated_at timestamptz NOT NULL,
    published_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (snapshot_id, strategy_id, fixture_id, market_id, selection_key)
);

CREATE INDEX daily_recommendation_items_snapshot_idx
    ON football.daily_recommendation_items (snapshot_id, strategy_id, fixture_rank_order, rank_position);

CREATE INDEX daily_recommendation_items_fixture_idx
    ON football.daily_recommendation_items (fixture_id, recommendation_date);

CREATE TABLE football.daily_recommendation_odds_state (
    item_id uuid PRIMARY KEY REFERENCES football.daily_recommendation_items(item_id) ON DELETE CASCADE,
    fixture_id uuid NOT NULL REFERENCES football.product_fixtures(fixture_id) ON DELETE CASCADE,
    market_id text NOT NULL,
    selection_key text NOT NULL,
    odds_lifecycle_state text NOT NULL CHECK (odds_lifecycle_state IN ('DYNAMIC', 'TEMPORARILY_UNAVAILABLE', 'LOCKED')),
    original_recommended_odds double precision,
    original_odds_provider text,
    original_bookmaker_key text,
    original_bookmaker_name text,
    original_odds_observed_at timestamptz,
    current_odds double precision,
    current_odds_provider text,
    current_bookmaker_key text,
    current_bookmaker_name text,
    current_odds_observed_at timestamptz,
    current_odds_updated_at timestamptz,
    current_implied_probability_pct double precision,
    current_estimated_ev_pct double precision,
    availability_note text,
    locked_odds double precision,
    locked_odds_provider text,
    locked_bookmaker_key text,
    locked_bookmaker_name text,
    locked_odds_observed_at timestamptz,
    odds_locked_at timestamptz,
    lock_reason text,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX daily_recommendation_odds_state_active_idx
    ON football.daily_recommendation_odds_state (odds_lifecycle_state, fixture_id)
    WHERE odds_lifecycle_state <> 'LOCKED';

CREATE INDEX daily_recommendation_odds_state_fixture_idx
    ON football.daily_recommendation_odds_state (fixture_id);

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_published_daily_recommendation_snapshot()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.generation_status = 'PUBLISHED' THEN
        RAISE EXCEPTION 'published daily_recommendation_snapshots row % is immutable', OLD.snapshot_id;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER daily_recommendation_snapshots_immutable_guard
    BEFORE UPDATE OR DELETE ON football.daily_recommendation_snapshots
    FOR EACH ROW
    EXECUTE FUNCTION football.guard_published_daily_recommendation_snapshot();

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_immutable_daily_recommendation_item()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'daily_recommendation_items row % is immutable once published', OLD.item_id;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER daily_recommendation_items_immutable_guard
    BEFORE UPDATE ON football.daily_recommendation_items
    FOR EACH ROW
    EXECUTE FUNCTION football.guard_immutable_daily_recommendation_item();

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_daily_recommendation_odds_state()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.odds_lifecycle_state = 'LOCKED' THEN
        RAISE EXCEPTION 'locked daily_recommendation_odds_state row % is permanently immutable', OLD.item_id;
    END IF;
    IF NEW.fixture_id <> OLD.fixture_id
       OR NEW.market_id <> OLD.market_id
       OR NEW.selection_key <> OLD.selection_key
       OR NEW.original_recommended_odds IS DISTINCT FROM OLD.original_recommended_odds THEN
        RAISE EXCEPTION 'identity and original_recommended_odds on daily_recommendation_odds_state row % are immutable', OLD.item_id;
    END IF;
    IF NEW.odds_lifecycle_state = 'DYNAMIC'
       AND OLD.current_odds_observed_at IS NOT NULL
       AND NEW.current_odds_observed_at IS NOT NULL
       AND NEW.current_odds_observed_at < OLD.current_odds_observed_at THEN
        RAISE EXCEPTION 'out-of-order odds update rejected for item % (% < %)', OLD.item_id, NEW.current_odds_observed_at, OLD.current_odds_observed_at;
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER daily_recommendation_odds_state_lifecycle_guard
    BEFORE UPDATE ON football.daily_recommendation_odds_state
    FOR EACH ROW
    EXECUTE FUNCTION football.guard_daily_recommendation_odds_state();

-- +goose Down
DROP TRIGGER IF EXISTS daily_recommendation_odds_state_lifecycle_guard ON football.daily_recommendation_odds_state;
DROP FUNCTION IF EXISTS football.guard_daily_recommendation_odds_state();
DROP TRIGGER IF EXISTS daily_recommendation_items_immutable_guard ON football.daily_recommendation_items;
DROP FUNCTION IF EXISTS football.guard_immutable_daily_recommendation_item();
DROP TRIGGER IF EXISTS daily_recommendation_snapshots_immutable_guard ON football.daily_recommendation_snapshots;
DROP FUNCTION IF EXISTS football.guard_published_daily_recommendation_snapshot();
DROP TABLE IF EXISTS football.daily_recommendation_odds_state;
DROP TABLE IF EXISTS football.daily_recommendation_items;
DROP TABLE IF EXISTS football.daily_recommendation_snapshots;
