-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": false, "reason": "Closes provider bypass paths 12-18 and enforces fixture attribution (docs/architecture/provider-integrity-center.md, PR 11). Every creation or change of a product fixture's schedule, status or result must name its source: a provider snapshot that holds the values, the fixture_kickoff_corrections row it applies or reverses, or the journaled change it undoes; a change naming none, or a snapshot that contradicts it, is refused. The effect journal also records creations. Updates of a history row's score, kickoff or snapshot need its provider's CANONICAL FULL permission. Provider fixture observations keep their evidence columns and cannot be deleted; a fixture or history row can be deleted only with its deletion tombstone; none of the three can be truncated. History changes are journaled with their writer. Not compatible with the previous build, whose schedule and correction writers name no source: the release fences writers and recovers forward. No stored row changes."}
-- +goose Up

-- Whether the provider may write this fixture's canonical schedule and result now, for
-- writers that skip a provider rather than fail. The guards stay the authority; an
-- unknown country or any error counts as not permitted.
-- +goose StatementBegin
CREATE FUNCTION football.provider_may_write_fixture(p_code text, p_match uuid, p_snapshot uuid)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, football AS $$
    SELECT p.level = 'FULL'
    FROM football.provider_permission(p_code, 'CANONICAL', NULL, jsonb_build_object(
        'country', NULL,
        'competition_id', (SELECT m.competition_id FROM football.matches m WHERE m.id = p_match),
        'season_id', (SELECT m.season_id FROM football.matches m WHERE m.id = p_match),
        'source_revision', (SELECT s.source_revision FROM football.source_snapshots s
                            WHERE s.id = p_snapshot),
        'data_types', '["RESULT", "SCHEDULE"]'::jsonb)) p
$$;
-- +goose StatementEnd

-- The correction named for the write in progress, or null.
-- +goose StatementBegin
CREATE FUNCTION football.product_fixture_write_correction() RETURNS uuid
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, football AS $$
DECLARE
    v_correction text := NULLIF(current_setting('matchforge.source_correction_id', true), '');
BEGIN
    IF v_correction !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
        RAISE EXCEPTION 'malformed product_fixtures correction attribution: %', v_correction
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN v_correction::uuid;
END;
$$;
-- +goose StatementEnd

-- A correction covers a change it records for this fixture: the kickoff move it applied,
-- that move undone after its reversal, or postponing a fixture whose kickoff it tracks as
-- unresolved. It never supplies a score, only clears one, and never a played status.
-- +goose StatementBegin
CREATE FUNCTION football.fixture_correction_covers(
    p_correction uuid, p_old football.product_fixtures, p_new football.product_fixtures)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, football AS $$
    SELECT EXISTS (
        SELECT 1 FROM football.fixture_kickoff_corrections c
        WHERE c.correction_id = p_correction AND c.fixture_id = p_new.fixture_id
          AND p_new.result_score_basis IS NOT DISTINCT FROM p_old.result_score_basis
          AND ((p_new.home_score, p_new.away_score)
                   IS NOT DISTINCT FROM (p_old.home_score, p_old.away_score)
               OR (p_new.home_score IS NULL AND p_new.away_score IS NULL
                   AND p_new.status = 'SCHEDULED'))
          AND CASE
              WHEN c.status = 'APPLIED' THEN
                  (p_new.status = p_old.status
                   OR (p_old.status = 'POSTPONED' AND p_new.status = 'SCHEDULED'))
                  AND CASE WHEN c.reversed_at IS NULL
                      THEN (p_old.kickoff_at, p_new.kickoff_at)
                           = (c.prior_kickoff_at, c.kickoff_at)
                      ELSE (p_old.kickoff_at, p_new.kickoff_at)
                           = (c.kickoff_at, c.prior_kickoff_at) END
              ELSE c.reversed_at IS NULL
                  AND (p_old.status, p_new.status) = ('SCHEDULED', 'POSTPONED')
                  AND p_old.kickoff_at = c.prior_kickoff_at
                  AND p_new.kickoff_at = c.prior_kickoff_at
              END)
$$;
-- +goose StatementEnd

-- The journaled change that the write in progress undoes, or null.
-- +goose StatementBegin
CREATE FUNCTION football.product_fixture_write_undoes() RETURNS bigint
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, football AS $$
DECLARE
    v_effect text := NULLIF(current_setting('matchforge.undoes_effect_id', true), '');
BEGIN
    IF v_effect !~ '^[0-9]{1,18}$' THEN
        RAISE EXCEPTION 'malformed product_fixtures undo attribution: %', v_effect
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN v_effect::bigint;
END;
$$;
-- +goose StatementEnd

-- An undo restores exactly the status and result that the named change replaced, while the
-- fixture still shows what that change wrote. The kickoff stays.
-- +goose StatementBegin
CREATE FUNCTION football.fixture_effect_undone(
    p_effect bigint, p_old football.product_fixtures, p_new football.product_fixtures)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, football AS $$
    SELECT p_new.kickoff_at = p_old.kickoff_at AND EXISTS (
        SELECT 1 FROM football.product_fixture_effects e
        WHERE e.effect_id = p_effect AND e.fixture_id = p_new.fixture_id
          AND e.old_status IS NOT NULL
          AND (e.new_status, e.new_home_score, e.new_away_score, e.new_score_basis)
              IS NOT DISTINCT FROM
              (p_old.status, p_old.home_score, p_old.away_score, p_old.result_score_basis)
          AND (e.old_status, e.old_home_score, e.old_away_score, e.old_score_basis)
              IS NOT DISTINCT FROM
              (p_new.status, p_new.home_score, p_new.away_score, p_new.result_score_basis))
$$;
-- +goose StatementEnd

-- The one place that refuses a write for lack of a source, or an edit of kept evidence.
-- +goose StatementBegin
CREATE FUNCTION football.refuse_protected_write(p_message text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, football AS $$
BEGIN
    RAISE EXCEPTION '%', p_message USING ERRCODE = 'check_violation',
        HINT = 'Name the source with football.product.fixture_attribution; see docs/architecture/provider-integrity-center.md, Attribution.';
END;
$$;
-- +goose StatementEnd

ALTER TABLE football.product_fixture_effects
    ADD COLUMN source_correction_id uuid,
    ADD COLUMN undoes_effect_id bigint,
    DROP CONSTRAINT product_fixture_effects_attribution_check;
ALTER TABLE football.product_fixture_effects
    ADD CONSTRAINT product_fixture_effects_attribution_check CHECK (attribution IN (
        'UNATTRIBUTED', 'OBSERVED', 'SNAPSHOT', 'UNMATCHED', 'CORRECTION', 'UNDO')) NOT VALID,
    ADD CONSTRAINT product_fixture_effects_undo_source CHECK (
        (attribution IS NOT DISTINCT FROM 'UNDO')
        = (undoes_effect_id IS NOT NULL)) NOT VALID,
    ADD CONSTRAINT product_fixture_effects_correction_source CHECK (
        (attribution IS NOT DISTINCT FROM 'CORRECTION')
        = (source_correction_id IS NOT NULL)) NOT VALID;

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_product_fixture_write() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_source record;
    v_correction uuid := football.product_fixture_write_correction();
    v_undoes bigint := football.product_fixture_write_undoes();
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
    IF num_nonnulls(v_source.provider, v_correction, v_undoes) > 1 THEN
        RAISE EXCEPTION 'product_fixtures attribution names more than one source: snapshot %, correction %, undo %',
            v_source.snapshot, v_correction, v_undoes USING ERRCODE = 'check_violation';
    END IF;
    IF v_correction IS NOT NULL THEN
        IF TG_OP <> 'UPDATE' OR NOT football.fixture_correction_covers(v_correction, OLD, NEW) THEN
            RAISE EXCEPTION 'correction % does not record this change to product fixture %',
                v_correction, NEW.fixture_id USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF v_undoes IS NOT NULL THEN
        IF TG_OP <> 'UPDATE' OR NOT football.fixture_effect_undone(v_undoes, OLD, NEW) THEN
            RAISE EXCEPTION 'change % is not undone by this change to product fixture %',
                v_undoes, NEW.fixture_id USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF v_source.provider IS NULL THEN
        RETURN NEW;  -- Refused by the journal trigger if the row really changes.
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

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.journal_product_fixture_effect() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_source record;
    v_correction uuid := football.product_fixture_write_correction();
    v_undoes bigint := football.product_fixture_write_undoes();
    v_attribution text;
BEGIN
    -- For a creation every OLD value is null.
    SELECT * INTO v_source FROM football.product_fixture_write_source();
    v_attribution := CASE
        WHEN v_correction IS NOT NULL THEN 'CORRECTION'
        WHEN v_undoes IS NOT NULL THEN 'UNDO'
        WHEN v_source.provider IS NULL THEN 'UNATTRIBUTED'
        ELSE football.product_fixture_attribution(
            v_source.provider, v_source.snapshot, NEW.fixture_id,
            OLD.kickoff_at IS DISTINCT FROM NEW.kickoff_at, NEW.kickoff_at,
            (OLD.home_score, OLD.away_score) IS DISTINCT FROM (NEW.home_score, NEW.away_score),
            NEW.home_score, NEW.away_score,
            OLD.status IS DISTINCT FROM NEW.status, NEW.status) END;
    IF v_attribution = 'UNATTRIBUTED' THEN
        PERFORM football.refuse_protected_write(format(
            'product fixture %s: the write names no source', NEW.fixture_id));
    ELSIF v_attribution = 'UNMATCHED' THEN
        PERFORM football.refuse_protected_write(format(
            'product fixture %s: snapshot %s of %s reports other values',
            NEW.fixture_id, v_source.snapshot, v_source.provider));
    END IF;
    INSERT INTO football.product_fixture_effects
        (fixture_id, old_status, new_status, old_kickoff_at, new_kickoff_at,
         old_home_score, new_home_score, old_away_score, new_away_score,
         old_score_basis, new_score_basis, source_provider, source_snapshot_id,
         source_correction_id, undoes_effect_id, attribution)
    VALUES (NEW.fixture_id, OLD.status, NEW.status, OLD.kickoff_at, NEW.kickoff_at,
            OLD.home_score, NEW.home_score, OLD.away_score, NEW.away_score,
            OLD.result_score_basis, NEW.result_score_basis, v_source.provider, v_source.snapshot,
            v_correction, v_undoes, v_attribution);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

-- History values (pathway 15): the score, kickoff and snapshot are guarded as the provider is.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_provider_write() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_code text;
    v_operation text;
    v_channel text;
    v_scope jsonb := '{}';
    v_match uuid;
    v_snapshot uuid;
    v_competition uuid;
    v_season uuid;
    v_revision text;
    v_data_types jsonb;
    v_kinds text[];
    v_pinned boolean;
    v_permission record;
    v_required integer;
    v_reasons text;
BEGIN
    IF TG_TABLE_NAME = 'product_team_match_history' THEN
        IF TG_OP = 'UPDATE' AND NEW.source_provider_code IS NOT DISTINCT FROM OLD.source_provider_code
        THEN
            IF (NEW.home_goals, NEW.away_goals, NEW.kickoff_at, NEW.source_snapshot_id)
               IS NOT DISTINCT FROM
               (OLD.home_goals, OLD.away_goals, OLD.kickoff_at, OLD.source_snapshot_id) THEN
                RETURN NEW;
            END IF;
            -- A row that takes its canonical fixture's kickoff admits no provider data: a
            -- governed correction must also reach the history of a held provider.
            IF (NEW.home_goals, NEW.away_goals, NEW.source_snapshot_id) IS NOT DISTINCT FROM
               (OLD.home_goals, OLD.away_goals, OLD.source_snapshot_id)
               AND EXISTS (SELECT 1 FROM football.product_fixtures f
                           WHERE f.fixture_id = NEW.fixture_id AND f.kickoff_at = NEW.kickoff_at)
            THEN
                RETURN NEW;
            END IF;
        END IF;
        v_code := NEW.source_provider_code;
        PERFORM 1 FROM football.providers p WHERE p.code = v_code FOR SHARE;
        v_operation := 'CANONICAL';
        v_match := NEW.fixture_id;
        v_snapshot := NEW.source_snapshot_id;
        v_competition := NEW.competition_id;
        v_data_types := '["RESULT", "SCHEDULE"]';
    ELSE
        SELECT p.code INTO v_code FROM football.providers p WHERE p.id = NEW.provider_id FOR SHARE;
        IF v_code IS NULL THEN
            RETURN NEW;  -- The provider foreign key refuses the row.
        END IF;
        IF TG_TABLE_NAME = 'match_provider_mappings' THEN
            v_operation := 'CANONICAL';
            v_match := NEW.match_id;
            v_snapshot := NEW.source_snapshot_id;
            v_data_types := '["IDENTITY"]';
        ELSE
            v_operation := 'FETCH';
            v_channel := football.provider_write_channel();
            v_scope := jsonb_build_object('source_revision', NEW.source_revision);
        END IF;
    END IF;
    -- Resolve only the dimensions some current decision of this provider uses.
    SELECT COALESCE(array_agg(DISTINCT c.scope_kind), '{}'),
           COALESCE(bool_or(c.scope_kind = 'PROVIDER' AND c.approved_revision IS NOT NULL), false)
    INTO v_kinds, v_pinned
    FROM football.provider_admission_current c
    WHERE c.provider_code = v_code AND c.kind = 'TRUST';
    IF v_operation = 'CANONICAL' THEN
        IF 'COMPETITION' = ANY (v_kinds) OR 'SEASON' = ANY (v_kinds) THEN
            SELECT COALESCE(v_competition, m.competition_id), m.season_id
            INTO v_competition, v_season FROM football.matches m WHERE m.id = v_match;
            v_scope := v_scope || jsonb_build_object(
                'competition_id', v_competition, 'season_id', v_season);
        END IF;
        IF 'SOURCE_REVISION' = ANY (v_kinds) OR v_pinned THEN
            SELECT s.source_revision INTO v_revision
            FROM football.source_snapshots s WHERE s.id = v_snapshot;
            v_scope := v_scope || jsonb_build_object('source_revision', v_revision);
        END IF;
        IF 'COUNTRY' = ANY (v_kinds) THEN
            -- MatchForge holds no ISO country per competition yet: unknown (rule 5).
            v_scope := v_scope || '{"country": null}';
        END IF;
        IF 'DATA_TYPE' = ANY (v_kinds) THEN
            v_scope := v_scope || jsonb_build_object('data_types', v_data_types);
        END IF;
    END IF;
    SELECT * INTO v_permission
    FROM football.evaluate_provider_permission(v_code, v_operation, v_channel, v_scope);
    v_required := CASE v_operation WHEN 'FETCH' THEN 1 ELSE 3 END;
    IF football.provider_level_rank(v_permission.level) < v_required THEN
        SELECT string_agg(COALESCE(lower(r->>'state') || ' (' || (r->>'cause') || ') at '
                                   || (r->>'scope_kind') || ' ' || (r->>'scope_value'),
                                   r->>'rule'), '; ')
        INTO v_reasons FROM jsonb_array_elements(v_permission.reasons) r;
        RAISE EXCEPTION 'provider % may not write %: % permission is % (%)',
            v_code, TG_TABLE_NAME, v_operation, v_permission.level, v_reasons
            USING ERRCODE = 'check_violation', DETAIL = v_permission.reasons::text,
                  HINT = 'See football.provider_permission() and football.provider_admission_current.';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

DROP TRIGGER product_team_match_history_provider_permission ON football.product_team_match_history;
CREATE TRIGGER product_team_match_history_provider_permission
    BEFORE INSERT OR UPDATE OF source_provider_code, home_goals, away_goals, kickoff_at,
        source_snapshot_id
    ON football.product_team_match_history FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_write();

CREATE TRIGGER product_fixture_effects_journal_creation AFTER INSERT
    ON football.product_fixtures FOR EACH ROW
    EXECUTE FUNCTION football.journal_product_fixture_effect();

-- The decision log keeps every earlier value, provider and snapshot of a history row.
-- This journal adds who wrote each change, with the row before and after. Rows written
-- before this migration have no entry: their writer is unknown.
CREATE TABLE football.product_history_writes (
    write_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    fixture_id uuid NOT NULL,
    operation text NOT NULL CHECK (operation IN ('INSERT', 'UPDATE', 'DELETE')),
    written_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    transaction_id xid8 NOT NULL DEFAULT pg_current_xact_id(),
    writer_role text NOT NULL DEFAULT session_user,
    writer_application text NOT NULL DEFAULT current_setting('application_name'),
    sync_run_id text DEFAULT nullif(current_setting('matchforge.sync_run_id', true), ''),
    old_row jsonb,
    new_row jsonb
);
CREATE INDEX product_history_writes_fixture_idx
    ON football.product_history_writes (fixture_id, write_id);

-- +goose StatementBegin
CREATE FUNCTION football.journal_product_history_write() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.product_history_writes (fixture_id, operation, old_row, new_row)
    VALUES (COALESCE(NEW.fixture_id, OLD.fixture_id), TG_OP,
            CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END,
            CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.journal_product_history_write() FROM PUBLIC;
CREATE TRIGGER product_team_match_history_journal
    AFTER INSERT OR DELETE ON football.product_team_match_history
    FOR EACH ROW EXECUTE FUNCTION football.journal_product_history_write();
-- An update that changes nothing is not a write worth keeping.
CREATE TRIGGER product_team_match_history_journal_update
    AFTER UPDATE ON football.product_team_match_history
    FOR EACH ROW WHEN (OLD IS DISTINCT FROM NEW)
    EXECUTE FUNCTION football.journal_product_history_write();
CREATE TRIGGER product_history_writes_immutable
    BEFORE UPDATE OR DELETE ON football.product_history_writes
    FOR EACH ROW EXECUTE FUNCTION football.product_fixture_effects_append_only();
CREATE TRIGGER product_history_writes_no_truncate
    BEFORE TRUNCATE ON football.product_history_writes
    FOR EACH STATEMENT EXECUTE FUNCTION football.product_fixture_effects_append_only();

-- What a provider reported never changes: a correction is a new observation. Freshness
-- columns, a canonical fixture link and missing names may still be filled in.
-- +goose StatementBegin
CREATE FUNCTION football.keep_provider_observation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, football AS $$
DECLARE
    v_mutable text[] := ARRAY['canonical_fixture_id', 'cache_expires_at', 'stale_after',
        'last_fetched_at', 'provider_competition_name', 'provider_home_team_name',
        'provider_away_team_name'];
BEGIN
    IF to_jsonb(OLD) - v_mutable IS DISTINCT FROM to_jsonb(NEW) - v_mutable THEN
        PERFORM football.refuse_protected_write(format(
            'provider fixture observation %s is evidence and cannot change', OLD.observation_id));
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER product_provider_fixture_observations_keep_evidence
    BEFORE UPDATE OF observation_id, semantic_sha256, provider_code, provider_match_id,
        provider_competition_id, source_snapshot_id, kickoff_at, canonical_status,
        provider_status, home_score, away_score, match_minute, added_time, period,
        source_updated_at, observed_at, provider_home_team_id, provider_away_team_id,
        result_score_basis
    ON football.product_provider_fixture_observations FOR EACH ROW
    EXECUTE FUNCTION football.keep_provider_observation();

-- +goose StatementBegin
CREATE FUNCTION football.guard_fixture_evidence_removal() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        PERFORM football.refuse_protected_write(format('%s cannot be truncated', TG_TABLE_NAME));
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME = 'product_provider_fixture_observations' THEN
        PERFORM football.refuse_protected_write('provider fixture observations are kept');
    ELSIF NOT EXISTS (SELECT 1 FROM football.deleted_fixtures d
                      WHERE d.fixture_id = OLD.fixture_id) THEN
        PERFORM football.refuse_protected_write(format(
            '%s %s has no deletion tombstone', TG_TABLE_NAME, OLD.fixture_id));
    END IF;
    RETURN OLD;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.guard_fixture_evidence_removal() FROM PUBLIC;
CREATE TRIGGER product_fixtures_removal BEFORE DELETE ON football.product_fixtures
    FOR EACH ROW EXECUTE FUNCTION football.guard_fixture_evidence_removal();
CREATE TRIGGER product_fixtures_no_truncate BEFORE TRUNCATE ON football.product_fixtures
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_fixture_evidence_removal();
CREATE TRIGGER product_team_match_history_removal BEFORE DELETE ON football.product_team_match_history
    FOR EACH ROW EXECUTE FUNCTION football.guard_fixture_evidence_removal();
CREATE TRIGGER product_team_match_history_no_truncate BEFORE TRUNCATE ON football.product_team_match_history
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_fixture_evidence_removal();
CREATE TRIGGER product_provider_fixture_observations_removal BEFORE DELETE ON football.product_provider_fixture_observations
    FOR EACH ROW EXECUTE FUNCTION football.guard_fixture_evidence_removal();
CREATE TRIGGER product_provider_fixture_observations_no_truncate BEFORE TRUNCATE ON football.product_provider_fixture_observations
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_fixture_evidence_removal();

-- +goose Down
-- +goose StatementBegin
DO $down$
BEGIN
    IF EXISTS (SELECT 1 FROM football.product_fixture_effects
               WHERE source_correction_id IS NOT NULL OR undoes_effect_id IS NOT NULL) THEN
        RAISE EXCEPTION 'corrections or undos are journaled as fixture attribution; roll forward';
    END IF;
END
$down$;
-- +goose StatementEnd
DROP TRIGGER product_fixtures_no_truncate ON football.product_fixtures;
DROP TRIGGER product_fixtures_removal ON football.product_fixtures;
DROP TRIGGER product_team_match_history_no_truncate ON football.product_team_match_history;
DROP TRIGGER product_team_match_history_removal ON football.product_team_match_history;
DROP TRIGGER product_provider_fixture_observations_no_truncate ON football.product_provider_fixture_observations;
DROP TRIGGER product_provider_fixture_observations_removal ON football.product_provider_fixture_observations;
DROP TRIGGER product_provider_fixture_observations_keep_evidence
    ON football.product_provider_fixture_observations;
DROP FUNCTION football.guard_fixture_evidence_removal();
DROP FUNCTION football.keep_provider_observation();
DROP TRIGGER product_team_match_history_journal ON football.product_team_match_history;
DROP TRIGGER product_team_match_history_journal_update ON football.product_team_match_history;
DROP TABLE football.product_history_writes;
DROP FUNCTION football.journal_product_history_write();
DROP TRIGGER product_fixture_effects_journal_creation ON football.product_fixtures;
DROP TRIGGER product_team_match_history_provider_permission ON football.product_team_match_history;
CREATE TRIGGER product_team_match_history_provider_permission
    BEFORE INSERT OR UPDATE OF source_provider_code
    ON football.product_team_match_history FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_write();
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_provider_write() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_code text;
    v_operation text;
    v_channel text;
    v_scope jsonb := '{}';
    v_match uuid;
    v_snapshot uuid;
    v_competition uuid;
    v_season uuid;
    v_revision text;
    v_data_types jsonb;
    v_kinds text[];
    v_pinned boolean;
    v_permission record;
    v_required integer;
    v_reasons text;
BEGIN
    IF TG_TABLE_NAME = 'product_team_match_history' THEN
        IF TG_OP = 'UPDATE' AND NEW.source_provider_code IS NOT DISTINCT FROM OLD.source_provider_code THEN
            RETURN NEW;
        END IF;
        v_code := NEW.source_provider_code;
        PERFORM 1 FROM football.providers p WHERE p.code = v_code FOR SHARE;
        v_operation := 'CANONICAL';
        v_match := NEW.fixture_id;
        v_snapshot := NEW.source_snapshot_id;
        v_competition := NEW.competition_id;
        v_data_types := '["RESULT", "SCHEDULE"]';
    ELSE
        SELECT p.code INTO v_code FROM football.providers p WHERE p.id = NEW.provider_id FOR SHARE;
        IF v_code IS NULL THEN
            RETURN NEW;  -- The provider foreign key refuses the row.
        END IF;
        IF TG_TABLE_NAME = 'match_provider_mappings' THEN
            v_operation := 'CANONICAL';
            v_match := NEW.match_id;
            v_snapshot := NEW.source_snapshot_id;
            v_data_types := '["IDENTITY"]';
        ELSE
            v_operation := 'FETCH';
            v_channel := football.provider_write_channel();
            v_scope := jsonb_build_object('source_revision', NEW.source_revision);
        END IF;
    END IF;
    -- Resolve only the dimensions some current decision of this provider uses.
    SELECT COALESCE(array_agg(DISTINCT c.scope_kind), '{}'),
           COALESCE(bool_or(c.scope_kind = 'PROVIDER' AND c.approved_revision IS NOT NULL), false)
    INTO v_kinds, v_pinned
    FROM football.provider_admission_current c
    WHERE c.provider_code = v_code AND c.kind = 'TRUST';
    IF v_operation = 'CANONICAL' THEN
        IF 'COMPETITION' = ANY (v_kinds) OR 'SEASON' = ANY (v_kinds) THEN
            SELECT COALESCE(v_competition, m.competition_id), m.season_id
            INTO v_competition, v_season FROM football.matches m WHERE m.id = v_match;
            v_scope := v_scope || jsonb_build_object(
                'competition_id', v_competition, 'season_id', v_season);
        END IF;
        IF 'SOURCE_REVISION' = ANY (v_kinds) OR v_pinned THEN
            SELECT s.source_revision INTO v_revision
            FROM football.source_snapshots s WHERE s.id = v_snapshot;
            v_scope := v_scope || jsonb_build_object('source_revision', v_revision);
        END IF;
        IF 'COUNTRY' = ANY (v_kinds) THEN
            -- MatchForge holds no ISO country per competition yet: unknown (rule 5).
            v_scope := v_scope || '{"country": null}';
        END IF;
        IF 'DATA_TYPE' = ANY (v_kinds) THEN
            v_scope := v_scope || jsonb_build_object('data_types', v_data_types);
        END IF;
    END IF;
    SELECT * INTO v_permission
    FROM football.evaluate_provider_permission(v_code, v_operation, v_channel, v_scope);
    v_required := CASE v_operation WHEN 'FETCH' THEN 1 ELSE 3 END;
    IF football.provider_level_rank(v_permission.level) < v_required THEN
        SELECT string_agg(COALESCE(lower(r->>'state') || ' (' || (r->>'cause') || ') at '
                                   || (r->>'scope_kind') || ' ' || (r->>'scope_value'),
                                   r->>'rule'), '; ')
        INTO v_reasons FROM jsonb_array_elements(v_permission.reasons) r;
        RAISE EXCEPTION 'provider % may not write %: % permission is % (%)',
            v_code, TG_TABLE_NAME, v_operation, v_permission.level, v_reasons
            USING ERRCODE = 'check_violation', DETAIL = v_permission.reasons::text,
                  HINT = 'See football.provider_permission() and football.provider_admission_current.';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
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
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_product_fixture_write() RETURNS trigger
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
    DROP CONSTRAINT product_fixture_effects_correction_source,
    DROP CONSTRAINT product_fixture_effects_undo_source,
    DROP CONSTRAINT product_fixture_effects_attribution_check,
    DROP COLUMN source_correction_id,
    DROP COLUMN undoes_effect_id,
    ADD CONSTRAINT product_fixture_effects_attribution_check CHECK (attribution IN (
        'UNATTRIBUTED', 'OBSERVED', 'SNAPSHOT', 'UNMATCHED'));
DROP FUNCTION football.fixture_correction_covers(
    uuid, football.product_fixtures, football.product_fixtures);
DROP FUNCTION football.product_fixture_write_correction();
DROP FUNCTION football.fixture_effect_undone(
    bigint, football.product_fixtures, football.product_fixtures);
DROP FUNCTION football.product_fixture_write_undoes();
DROP FUNCTION football.refuse_protected_write(text);
DROP FUNCTION football.provider_may_write_fixture(text, uuid, uuid);
