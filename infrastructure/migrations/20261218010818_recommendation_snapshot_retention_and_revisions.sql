-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds revision lineage and data_cutoff_at columns to daily_recommendation_snapshots, replaces the unconditional unique constraint with an active-only unique index, removes ON DELETE CASCADE foreign keys from recommendation history tables to product_fixtures, and enforces DELETE+UPDATE immutability triggers on recommendation items, odds state, and legacy decision snapshots (DO blocks drop existing constraints by catalog lookup)."}
-- +goose Up

ALTER TABLE football.daily_recommendation_snapshots
    ADD COLUMN IF NOT EXISTS revision_number integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS is_active boolean NOT NULL DEFAULT true,
    ADD COLUMN IF NOT EXISTS supersedes_snapshot_id uuid REFERENCES football.daily_recommendation_snapshots(snapshot_id),
    ADD COLUMN IF NOT EXISTS superseded_by_snapshot_id uuid REFERENCES football.daily_recommendation_snapshots(snapshot_id),
    ADD COLUMN IF NOT EXISTS superseded_at timestamptz,
    ADD COLUMN IF NOT EXISTS revision_reason text,
    ADD COLUMN IF NOT EXISTS revision_authorized_by text,
    ADD COLUMN IF NOT EXISTS data_cutoff_at timestamptz,
    ADD COLUMN IF NOT EXISTS evaluation_trigger text NOT NULL DEFAULT 'EXPLICIT_USER';

-- +goose StatementBegin
DO $$
DECLARE
    rec record;
BEGIN
    FOR rec IN
        SELECT conname
        FROM pg_constraint
        WHERE conrelid = 'football.daily_recommendation_snapshots'::regclass
          AND contype = 'u'
    LOOP
        EXECUTE format(
            'ALTER TABLE football.daily_recommendation_snapshots DROP CONSTRAINT %I',
            rec.conname
        );
    END LOOP;
END;
$$;
-- +goose StatementEnd

CREATE UNIQUE INDEX IF NOT EXISTS daily_recommendation_snapshots_active_scope_uidx
    ON football.daily_recommendation_snapshots (recommendation_date, timezone, scope)
    WHERE is_active = true;

CREATE INDEX IF NOT EXISTS daily_recommendation_snapshots_lineage_idx
    ON football.daily_recommendation_snapshots (recommendation_date, timezone, scope, revision_number DESC);

-- Remove destructive ON DELETE CASCADE foreign keys to product_fixtures so historical
-- recommendation decisions survive fixture merges, hiding, and duplicate deletions.
-- +goose StatementBegin
DO $$
DECLARE
    tbl regclass;
    rec record;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'football.daily_recommendation_items'::regclass,
        'football.daily_recommendation_odds_state'::regclass,
        'football.recommendation_decision_snapshots'::regclass
    ]
    LOOP
        FOR rec IN
            SELECT conname
            FROM pg_constraint
            WHERE conrelid = tbl
              AND contype = 'f'
              AND confrelid = 'football.product_fixtures'::regclass
        LOOP
            EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', tbl, rec.conname);
        END LOOP;
    END LOOP;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_published_daily_recommendation_snapshot()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.generation_status = 'PUBLISHED' THEN
            RAISE EXCEPTION 'published daily_recommendation_snapshots row % is immutable', OLD.snapshot_id;
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.generation_status = 'PUBLISHED' THEN
        IF OLD.is_active = true
           AND NEW.is_active = false
           AND NEW.superseded_by_snapshot_id IS NOT NULL
           AND NEW.superseded_at IS NOT NULL
           AND COALESCE(trim(NEW.revision_reason), '') <> ''
           AND COALESCE(trim(NEW.revision_authorized_by), '') <> ''
           AND NEW.snapshot_id = OLD.snapshot_id
           AND NEW.recommendation_date = OLD.recommendation_date
           AND NEW.timezone = OLD.timezone
           AND NEW.scope = OLD.scope
           AND NEW.generation_status = OLD.generation_status
           AND NEW.policy_version = OLD.policy_version
           AND NEW.global_default_threshold_pct = OLD.global_default_threshold_pct
           AND NEW.model_version_summary = OLD.model_version_summary
           AND NEW.strategy_version = OLD.strategy_version
           AND NEW.odds_provider = OLD.odds_provider
           AND NEW.odds_bookmaker_key = OLD.odds_bookmaker_key
           AND NEW.odds_bookmaker_name = OLD.odds_bookmaker_name
           AND NEW.total_fixtures = OLD.total_fixtures
           AND NEW.qualifying_fixtures = OLD.qualifying_fixtures
           AND NEW.recommended_fixtures = OLD.recommended_fixtures
           AND NEW.total_recommendations = OLD.total_recommendations
           AND NEW.qualifying_markets_evaluated = OLD.qualifying_markets_evaluated
           AND NEW.odds_matched_markets = OLD.odds_matched_markets
           AND NEW.probability_only_fixtures_json = OLD.probability_only_fixtures_json
           AND NEW.summary_metadata_json = OLD.summary_metadata_json
           AND NEW.is_empty = OLD.is_empty
           AND NEW.generated_at IS NOT DISTINCT FROM OLD.generated_at
           AND NEW.published_at IS NOT DISTINCT FROM OLD.published_at
           AND NEW.revision_number = OLD.revision_number
           AND NEW.supersedes_snapshot_id IS NOT DISTINCT FROM OLD.supersedes_snapshot_id
           AND NEW.data_cutoff_at IS NOT DISTINCT FROM OLD.data_cutoff_at
           AND NEW.evaluation_trigger = OLD.evaluation_trigger THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'published daily_recommendation_snapshots row % is immutable', OLD.snapshot_id;
    END IF;

    RETURN NEW;
END;
$$;
-- +goose StatementEnd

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

DROP TRIGGER IF EXISTS daily_recommendation_items_immutable_guard ON football.daily_recommendation_items;
CREATE TRIGGER daily_recommendation_items_immutable_guard
    BEFORE UPDATE OR DELETE ON football.daily_recommendation_items
    FOR EACH ROW
    EXECUTE FUNCTION football.guard_immutable_daily_recommendation_item();

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_daily_recommendation_odds_state()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'daily_recommendation_odds_state row % cannot be deleted', OLD.item_id;
    END IF;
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

DROP TRIGGER IF EXISTS daily_recommendation_odds_state_lifecycle_guard ON football.daily_recommendation_odds_state;
CREATE TRIGGER daily_recommendation_odds_state_lifecycle_guard
    BEFORE UPDATE OR DELETE ON football.daily_recommendation_odds_state
    FOR EACH ROW
    EXECUTE FUNCTION football.guard_daily_recommendation_odds_state();

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_immutable_recommendation_decision_snapshot()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'recommendation_decision_snapshots row % is append-only and immutable', OLD.snapshot_id;
END;
$$;
-- +goose StatementEnd

DROP TRIGGER IF EXISTS recommendation_decision_snapshots_immutable_guard ON football.recommendation_decision_snapshots;
CREATE TRIGGER recommendation_decision_snapshots_immutable_guard
    BEFORE UPDATE OR DELETE ON football.recommendation_decision_snapshots
    FOR EACH ROW
    EXECUTE FUNCTION football.guard_immutable_recommendation_decision_snapshot();

-- +goose Down
DROP TRIGGER IF EXISTS recommendation_decision_snapshots_immutable_guard ON football.recommendation_decision_snapshots;
DROP FUNCTION IF EXISTS football.guard_immutable_recommendation_decision_snapshot();

DROP TRIGGER IF EXISTS daily_recommendation_odds_state_lifecycle_guard ON football.daily_recommendation_odds_state;
CREATE TRIGGER daily_recommendation_odds_state_lifecycle_guard
    BEFORE UPDATE ON football.daily_recommendation_odds_state
    FOR EACH ROW
    EXECUTE FUNCTION football.guard_daily_recommendation_odds_state();

DROP TRIGGER IF EXISTS daily_recommendation_items_immutable_guard ON football.daily_recommendation_items;
CREATE TRIGGER daily_recommendation_items_immutable_guard
    BEFORE UPDATE ON football.daily_recommendation_items
    FOR EACH ROW
    EXECUTE FUNCTION football.guard_immutable_daily_recommendation_item();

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

DROP INDEX IF EXISTS football.daily_recommendation_snapshots_lineage_idx;
DROP INDEX IF EXISTS football.daily_recommendation_snapshots_active_scope_uidx;

ALTER TABLE football.daily_recommendation_snapshots
    DROP COLUMN IF EXISTS evaluation_trigger,
    DROP COLUMN IF EXISTS data_cutoff_at,
    DROP COLUMN IF EXISTS revision_authorized_by,
    DROP COLUMN IF EXISTS revision_reason,
    DROP COLUMN IF EXISTS superseded_at,
    DROP COLUMN IF EXISTS superseded_by_snapshot_id,
    DROP COLUMN IF EXISTS supersedes_snapshot_id,
    DROP COLUMN IF EXISTS is_active,
    DROP COLUMN IF EXISTS revision_number;

ALTER TABLE football.daily_recommendation_snapshots
    ADD CONSTRAINT daily_recommendation_snapshots_recommendation_date_timezone_s_key
    UNIQUE (recommendation_date, timezone, scope);
