-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Provider observation guards and fixture attribution (docs/architecture/provider-integrity-center.md, PR 6). Inserts into provider fixture and resource observations, fixture statistics, lineups, and StatsBomb and Football-Data.co.uk match and event observations now need the source provider's FETCH permission for the row's competition, season, data type and channel, so a scoped suspension stops that provider's evidence. product_fixtures writes may name their provider and snapshot (matchforge.source_provider and matchforge.source_snapshot_id): an attributed write is refused when the snapshot belongs to another provider or the provider lacks CANONICAL FULL for the fixture's scope, and the effect journal records provider, snapshot and whether a stored observation or history row from that snapshot holds the written values. Unattributed writes are still accepted and journaled as unattributed, so the previous build keeps working; refusing them is PR 11. No stored row changes."}
-- +goose Up

-- Every guarded write evaluates permission through one routine: it takes the provider
-- row FOR SHARE (Concurrency and stale permissions), resolves only the scope dimensions
-- some current decision of that provider uses, and raises when the level is too low.
-- FETCH needs at least STAGING_ONLY on the run's channel; CANONICAL needs FULL.
-- +goose StatementBegin
CREATE FUNCTION football.require_provider_write(
    p_code text, p_operation text, p_target text, p_match uuid, p_snapshot uuid,
    p_data_types jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_channel text;
    v_scope jsonb := '{}';
    v_kinds text[];
    v_pinned boolean;
    v_competition uuid;
    v_season uuid;
    v_revision text;
    v_permission record;
    v_required integer;
    v_reasons text;
BEGIN
    PERFORM 1 FROM football.providers p WHERE p.code = p_code FOR SHARE;
    SELECT COALESCE(array_agg(DISTINCT c.scope_kind), '{}'),
           COALESCE(bool_or(c.scope_kind = 'PROVIDER' AND c.approved_revision IS NOT NULL), false)
    INTO v_kinds, v_pinned
    FROM football.provider_admission_current c
    WHERE c.provider_code = p_code AND c.kind = 'TRUST';
    IF p_operation = 'FETCH' THEN
        v_channel := football.provider_write_channel();
    END IF;
    IF 'COMPETITION' = ANY (v_kinds) OR 'SEASON' = ANY (v_kinds) THEN
        -- An unresolved fixture has unknown competition and season (rule 5).
        SELECT m.competition_id, m.season_id INTO v_competition, v_season
        FROM football.matches m WHERE m.id = p_match;
        v_scope := v_scope || jsonb_build_object(
            'competition_id', v_competition, 'season_id', v_season);
    END IF;
    IF 'SOURCE_REVISION' = ANY (v_kinds) OR v_pinned THEN
        SELECT s.source_revision INTO v_revision
        FROM football.source_snapshots s WHERE s.id = p_snapshot;
        v_scope := v_scope || jsonb_build_object('source_revision', v_revision);
    END IF;
    IF 'COUNTRY' = ANY (v_kinds) THEN
        -- MatchForge holds no ISO country per competition yet: unknown (rule 5).
        v_scope := v_scope || '{"country": null}';
    END IF;
    IF 'DATA_TYPE' = ANY (v_kinds) THEN
        v_scope := v_scope || jsonb_build_object('data_types', p_data_types);
    END IF;
    SELECT * INTO v_permission
    FROM football.evaluate_provider_permission(p_code, p_operation, v_channel, v_scope);
    v_required := CASE p_operation WHEN 'FETCH' THEN 1 ELSE 3 END;
    IF football.provider_level_rank(v_permission.level) < v_required THEN
        SELECT string_agg(COALESCE(lower(r->>'state') || ' (' || (r->>'cause') || ') at '
                                   || (r->>'scope_kind') || ' ' || (r->>'scope_value'),
                                   r->>'rule'), '; ')
        INTO v_reasons FROM jsonb_array_elements(v_permission.reasons) r;
        RAISE EXCEPTION 'provider % may not write %: % permission is % (%)',
            p_code, p_target, p_operation, v_permission.level, v_reasons
            USING ERRCODE = 'check_violation', DETAIL = v_permission.reasons::text,
                  HINT = 'See football.provider_permission() and football.provider_admission_current.';
    END IF;
END;
$$;
-- +goose StatementEnd

-- Provider observations, statistics, lineups and events (Scope per write path): the
-- provider is the snapshot's, which the foreign keys fix; a row naming a different
-- registered provider in its own column is checked against that provider too. The data
-- type comes from the table, or from the resource type; an unknown type is null, so
-- every data-type decision applies.
-- +goose StatementBegin
CREATE FUNCTION football.guard_provider_observation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_code text;
    v_named text;
    v_match uuid;
    v_data_types jsonb;
BEGIN
    IF TG_TABLE_NAME = 'product_provider_fixture_observations' THEN
        v_named := NEW.provider_code;
        v_match := NEW.canonical_fixture_id;
        v_data_types := '["RESULT", "SCHEDULE"]';
    ELSIF TG_TABLE_NAME = 'product_provider_resource_observations' THEN
        v_named := NEW.provider_code;
        v_match := NEW.canonical_fixture_id;
        v_data_types := CASE
            WHEN NEW.resource_type IN ('EVENTS', 'NORMALIZED_EVENTS', 'SHOTS', 'MOMENTUM')
                THEN '["EVENTS"]'
            WHEN NEW.resource_type IN ('STATISTICS', 'NORMALIZED_STATISTICS', 'PLAYER_RATINGS')
                THEN '["STATISTICS"]'
            WHEN NEW.resource_type = 'LINEUPS' THEN '["LINEUPS"]'
            WHEN NEW.resource_type IN ('MATCH_DETAILS', 'H2H') THEN '["RESULT", "SCHEDULE"]'
            ELSE 'null' END::jsonb;
    ELSIF TG_TABLE_NAME = 'fixture_statistic_observations' THEN
        v_named := NEW.provider_code;
        v_match := NEW.fixture_id;
        v_data_types := '["STATISTICS"]';
    ELSIF TG_TABLE_NAME = 'product_lineup_observations' THEN
        v_named := NEW.provider;
        v_match := NEW.fixture_id;
        v_data_types := '["LINEUPS"]';
    ELSIF TG_TABLE_NAME = 'match_observations' THEN
        v_match := NEW.match_id;
        v_data_types := '["RESULT", "SCHEDULE"]';
    ELSIF TG_TABLE_NAME = 'event_observations' THEN
        v_match := NEW.match_id;
        v_data_types := '["EVENTS"]';
    ELSE
        RAISE EXCEPTION 'guard_provider_observation does not cover %', TG_TABLE_NAME;
    END IF;
    SELECT p.code INTO v_code
    FROM football.source_snapshots s JOIN football.providers p ON p.id = s.provider_id
    WHERE s.id = NEW.source_snapshot_id;
    IF v_code IS NULL THEN
        RETURN NEW;  -- The snapshot foreign key refuses the row.
    END IF;
    PERFORM football.require_provider_write(
        v_code, 'FETCH', TG_TABLE_NAME, v_match, NEW.source_snapshot_id, v_data_types);
    IF v_named IS DISTINCT FROM v_code
       AND EXISTS (SELECT 1 FROM football.providers p WHERE p.code = v_named) THEN
        PERFORM football.require_provider_write(
            v_named, 'FETCH', TG_TABLE_NAME, v_match, NEW.source_snapshot_id, v_data_types);
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- Attribution (section 2). Writers name provider and snapshot with transaction-local
-- settings through football.product.fixture_attribution. Any session can set them, so
-- they are verified: the snapshot must belong to the named provider. The value check
-- classifies the write: OBSERVED when a provider fixture observation, history row or
-- match observation from that snapshot holds every changed value, UNMATCHED when such
-- rows exist but none holds them, SNAPSHOT when the snapshot stored no such row (API
-- writers keep the value only in the raw resource). PR 11 refuses unattributed and
-- unmatched changes once every writer sets attribution.
-- +goose StatementBegin
CREATE FUNCTION football.product_fixture_attribution(
    p_provider text, p_snapshot uuid, p_fixture uuid,
    p_kickoff_changed boolean, p_kickoff timestamptz,
    p_score_changed boolean, p_home integer, p_away integer,
    p_status_changed boolean, p_status text)
RETURNS text LANGUAGE sql STABLE SET search_path = pg_catalog, football AS $$
    WITH evidence AS (
        SELECT o.kickoff_at, o.home_score, o.away_score, o.canonical_status AS status
        FROM football.product_provider_fixture_observations o
        WHERE o.source_snapshot_id = p_snapshot AND o.canonical_fixture_id = p_fixture
        UNION ALL
        SELECT h.kickoff_at, h.home_goals, h.away_goals, NULL
        FROM football.product_team_match_history h
        WHERE h.source_snapshot_id = p_snapshot AND h.fixture_id = p_fixture
          AND h.source_provider_code = p_provider
        UNION ALL
        SELECT m.kickoff_at, m.home_score, m.away_score, NULL
        FROM football.match_observations m
        WHERE m.source_snapshot_id = p_snapshot AND m.match_id = p_fixture
    )
    SELECT CASE
        WHEN NOT EXISTS (SELECT 1 FROM evidence) THEN 'SNAPSHOT'
        WHEN EXISTS (
            SELECT 1 FROM evidence e
            WHERE (NOT p_kickoff_changed OR e.kickoff_at IS NOT DISTINCT FROM p_kickoff)
              AND (NOT p_score_changed
                   OR (e.home_score, e.away_score) IS NOT DISTINCT FROM (p_home, p_away))
              AND (NOT p_status_changed OR e.status IS NULL OR e.status = p_status))
            THEN 'OBSERVED'
        ELSE 'UNMATCHED' END
$$;
-- +goose StatementEnd

-- The attribution named for the write in progress: (provider, snapshot), or nulls when
-- unattributed. A partial or malformed attribution raises.
-- +goose StatementBegin
CREATE FUNCTION football.product_fixture_write_source(OUT provider text, OUT snapshot uuid)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, football AS $$
DECLARE
    v_provider text := NULLIF(current_setting('matchforge.source_provider', true), '');
    v_snapshot text := NULLIF(current_setting('matchforge.source_snapshot_id', true), '');
BEGIN
    IF v_provider IS NULL AND v_snapshot IS NULL THEN
        RETURN;
    END IF;
    IF v_provider IS NULL OR v_snapshot IS NULL
       OR v_snapshot !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
        RAISE EXCEPTION 'incomplete product_fixtures attribution: provider %, snapshot %',
            v_provider, v_snapshot USING ERRCODE = 'check_violation';
    END IF;
    provider := v_provider;
    snapshot := v_snapshot::uuid;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.guard_product_fixture_write() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_source record;
    v_owner text;
    v_schedule boolean;
    v_result boolean;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        v_schedule := (OLD.kickoff_at, OLD.status) IS DISTINCT FROM (NEW.kickoff_at, NEW.status);
        v_result := (OLD.status, OLD.home_score, OLD.away_score, OLD.result_score_basis)
            IS DISTINCT FROM (NEW.status, NEW.home_score, NEW.away_score, NEW.result_score_basis);
        IF NOT (v_schedule OR v_result) THEN
            RETURN NEW;
        END IF;
    ELSE
        v_schedule := true;
        v_result := NEW.home_score IS NOT NULL OR NEW.away_score IS NOT NULL;
    END IF;
    SELECT * INTO v_source FROM football.product_fixture_write_source();
    IF v_source.provider IS NULL THEN
        RETURN NEW;  -- Unattributed: journaled as such.
    END IF;
    SELECT p.code INTO v_owner
    FROM football.source_snapshots s JOIN football.providers p ON p.id = s.provider_id
    WHERE s.id = v_source.snapshot;
    IF v_owner IS DISTINCT FROM v_source.provider THEN
        RAISE EXCEPTION 'forged product_fixtures attribution: snapshot % belongs to %, not %',
            v_source.snapshot, COALESCE(v_owner, 'no provider'), v_source.provider
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM football.require_provider_write(
        v_source.provider, 'CANONICAL', 'product_fixtures', NEW.fixture_id, v_source.snapshot,
        CASE WHEN v_schedule AND v_result THEN '["RESULT", "SCHEDULE"]'
             WHEN v_result THEN '["RESULT"]' ELSE '["SCHEDULE"]' END::jsonb);
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

ALTER TABLE football.product_fixture_effects
    ADD COLUMN source_provider text,
    ADD COLUMN source_snapshot_id uuid,
    -- NULL on rows journaled before attribution existed.
    ADD COLUMN attribution text CHECK (attribution IN (
        'UNATTRIBUTED', 'OBSERVED', 'SNAPSHOT', 'UNMATCHED')),
    ADD CONSTRAINT product_fixture_effects_attribution_source CHECK (
        (attribution IN ('OBSERVED', 'SNAPSHOT', 'UNMATCHED'))
        = (source_provider IS NOT NULL AND source_snapshot_id IS NOT NULL));

-- The journal records the attribution the guard verified before the row changed.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.journal_product_fixture_effect() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_source record;
BEGIN
    SELECT * INTO v_source FROM football.product_fixture_write_source();
    INSERT INTO football.product_fixture_effects
        (fixture_id, old_status, new_status, old_kickoff_at, new_kickoff_at,
         old_home_score, new_home_score, old_away_score, new_away_score,
         old_score_basis, new_score_basis, source_provider, source_snapshot_id, attribution)
    VALUES (NEW.fixture_id, OLD.status, NEW.status, OLD.kickoff_at, NEW.kickoff_at,
            OLD.home_score, NEW.home_score, OLD.away_score, NEW.away_score,
            OLD.result_score_basis, NEW.result_score_basis, v_source.provider, v_source.snapshot,
            CASE WHEN v_source.provider IS NULL THEN 'UNATTRIBUTED'
                 ELSE football.product_fixture_attribution(
                     v_source.provider, v_source.snapshot, NEW.fixture_id,
                     OLD.kickoff_at IS DISTINCT FROM NEW.kickoff_at, NEW.kickoff_at,
                     (OLD.home_score, OLD.away_score) IS DISTINCT FROM (NEW.home_score, NEW.away_score),
                     NEW.home_score, NEW.away_score,
                     OLD.status IS DISTINCT FROM NEW.status, NEW.status) END);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

REVOKE ALL ON FUNCTION football.require_provider_write(text, text, text, uuid, uuid, jsonb)
    FROM PUBLIC;
REVOKE ALL ON FUNCTION football.guard_provider_observation() FROM PUBLIC;
REVOKE ALL ON FUNCTION football.guard_product_fixture_write() FROM PUBLIC;

CREATE TRIGGER product_provider_fixture_observations_provider_permission BEFORE INSERT
    ON football.product_provider_fixture_observations FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_observation();
CREATE TRIGGER product_provider_resource_observations_provider_permission BEFORE INSERT
    ON football.product_provider_resource_observations FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_observation();
CREATE TRIGGER fixture_statistic_observations_provider_permission BEFORE INSERT
    ON football.fixture_statistic_observations FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_observation();
CREATE TRIGGER product_lineup_observations_provider_permission BEFORE INSERT
    ON football.product_lineup_observations FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_observation();
CREATE TRIGGER match_observations_provider_permission BEFORE INSERT
    ON football.match_observations FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_observation();
CREATE TRIGGER event_observations_provider_permission BEFORE INSERT
    ON football.event_observations FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_observation();
CREATE TRIGGER product_fixtures_provider_attribution
    BEFORE INSERT OR UPDATE OF status, kickoff_at, home_score, away_score, result_score_basis
    ON football.product_fixtures FOR EACH ROW
    EXECUTE FUNCTION football.guard_product_fixture_write();

-- +goose Down
-- +goose StatementBegin
DO $down$
BEGIN
    IF EXISTS (SELECT 1 FROM football.product_fixture_effects WHERE source_provider IS NOT NULL) THEN
        RAISE EXCEPTION 'attributed fixture effects are journaled; roll forward';
    END IF;
END
$down$;
-- +goose StatementEnd
DROP TRIGGER product_fixtures_provider_attribution ON football.product_fixtures;
DROP TRIGGER event_observations_provider_permission ON football.event_observations;
DROP TRIGGER match_observations_provider_permission ON football.match_observations;
DROP TRIGGER product_lineup_observations_provider_permission
    ON football.product_lineup_observations;
DROP TRIGGER fixture_statistic_observations_provider_permission
    ON football.fixture_statistic_observations;
DROP TRIGGER product_provider_resource_observations_provider_permission
    ON football.product_provider_resource_observations;
DROP TRIGGER product_provider_fixture_observations_provider_permission
    ON football.product_provider_fixture_observations;
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.journal_product_fixture_effect() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.product_fixture_effects
        (fixture_id, old_status, new_status, old_kickoff_at, new_kickoff_at,
         old_home_score, new_home_score, old_away_score, new_away_score,
         old_score_basis, new_score_basis)
    VALUES (NEW.fixture_id, OLD.status, NEW.status, OLD.kickoff_at, NEW.kickoff_at,
            OLD.home_score, NEW.home_score, OLD.away_score, NEW.away_score,
            OLD.result_score_basis, NEW.result_score_basis);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
ALTER TABLE football.product_fixture_effects
    DROP CONSTRAINT product_fixture_effects_attribution_source,
    DROP COLUMN attribution, DROP COLUMN source_snapshot_id, DROP COLUMN source_provider;
DROP FUNCTION football.guard_product_fixture_write();
DROP FUNCTION football.product_fixture_write_source();
DROP FUNCTION football.product_fixture_attribution(
    text, uuid, uuid, boolean, timestamptz, boolean, integer, integer, boolean, text);
DROP FUNCTION football.guard_provider_observation();
DROP FUNCTION football.require_provider_write(text, text, text, uuid, uuid, jsonb);
