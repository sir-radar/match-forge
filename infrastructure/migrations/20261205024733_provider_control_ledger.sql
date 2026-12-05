-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Provider control ledger (docs/architecture/provider-integrity-center.md, PR 4). Adds kind, channel, levels, cause, origin, references and control_seq columns to the append-only provider_admission_decisions ledger (existing rows unchanged, new-row rules NOT VALID), providers.control_seq, provider_permission(), the record_provider_decision() SECURITY DEFINER writer, a transition trigger, a registration trigger that records every newly registered provider as RESTRICTED/NEW_PROVIDER with canonical STAGING_ONLY and model input NONE, and the provider event entity type and admin:providers event scope. Inserts one baseline TRUST decision (CONDITIONAL, FULL/FULL) and one INTENT decision (ENABLED) per existing provider, and restates the PR #721 OpenFootball suspension as SUSPENDED/INTEGRITY with canonical NONE and model input CONFIRMED_ONLY; no row is updated or deleted. Replaces the PR #721 suspended-provider triggers on source_snapshots, match_provider_mappings and product_team_match_history with scoped guards in the same transaction. The previous build's writes for every existing provider are unaffected (baseline CONDITIONAL, FULL); OpenFootball stays refused throughout; its provider_admission_current reads keep their columns and still see OpenFootball SUSPENDED. A provider the previous build registers after this migration may write snapshots but not mappings or history, which is the designed new-provider rule."}
-- +goose Up

-- Provider control ledger: administrative intent, trust and effective permission
-- (docs/architecture/provider-integrity-center.md, section 1 and PR 4).
-- provider_admission_decisions stays the one append-only ledger. Rows written by
-- PR #721 keep their values; each is restated below with explicit levels.

-- Lock up front, guarded tables first: a writer inserts into one of them before its
-- trigger reads providers or the ledger, so it either finishes first or waits holding
-- nothing this migration needs.
LOCK TABLE football.source_snapshots, football.match_provider_mappings,
    football.product_team_match_history IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE football.provider_admission_decisions, football.providers IN ACCESS EXCLUSIVE MODE;

CREATE SEQUENCE football.provider_control_seq AS bigint;

ALTER TABLE football.providers
    ADD COLUMN control_seq bigint NOT NULL DEFAULT 0 CHECK (control_seq >= 0);
COMMENT ON COLUMN football.providers.control_seq IS
    'control_seq of the provider''s latest admission decision; changed only by football.record_provider_decision.';

ALTER TABLE football.provider_admission_decisions
    ADD COLUMN kind text NOT NULL DEFAULT 'TRUST' CHECK (kind IN ('TRUST', 'INTENT')),
    ADD COLUMN channel text NOT NULL DEFAULT 'ALL'
        CHECK (channel IN ('ALL', 'SCHEDULED', 'MANUAL', 'BACKFILL')),
    ADD COLUMN canonical_level text
        CHECK (canonical_level IN ('FULL', 'CONFIRMED_ONLY', 'STAGING_ONLY', 'NONE')),
    ADD COLUMN model_input_level text
        CHECK (model_input_level IN ('FULL', 'CONFIRMED_ONLY', 'NONE')),
    ADD COLUMN cause text
        CHECK (cause IN ('BASELINE', 'NEW_PROVIDER', 'INTEGRITY', 'LICENSING', 'OPERATIONAL')),
    ADD COLUMN origin text CHECK (origin IN ('MANUAL', 'AUTOMATED', 'MIGRATION', 'OPERATION')),
    ADD COLUMN policy_version text CHECK (length(policy_version) BETWEEN 1 AND 64),
    ADD COLUMN incident_id uuid,
    ADD COLUMN assessment_id uuid,
    ADD COLUMN owner_confirmation_id uuid UNIQUE,
    ADD COLUMN previous_decision_id uuid
        REFERENCES football.provider_admission_decisions (decision_id),
    ADD COLUMN expected_control_seq bigint CHECK (expected_control_seq >= 0),
    ADD COLUMN control_seq bigint UNIQUE CHECK (control_seq > 0),
    ADD COLUMN effective_before jsonb CHECK (jsonb_typeof(effective_before) = 'object'),
    ADD COLUMN effective_after jsonb CHECK (jsonb_typeof(effective_after) = 'object');

ALTER TABLE football.provider_admission_decisions
    DROP CONSTRAINT provider_admission_decisions_scope_kind_check,
    DROP CONSTRAINT provider_admission_decisions_state_check,
    ADD CONSTRAINT provider_admission_decisions_scope_kind_check CHECK (scope_kind IN (
        'PROVIDER', 'COUNTRY', 'COMPETITION', 'SEASON', 'DATA_TYPE', 'SOURCE_REVISION')),
    ADD CONSTRAINT provider_admission_decisions_state_check CHECK (
        (kind = 'TRUST' AND state IN ('TRUSTED', 'CONDITIONAL', 'RESTRICTED', 'SUSPENDED'))
        OR (kind = 'INTENT' AND state IN ('ENABLED', 'DISABLED'))),
    -- Intent is per channel and provider-wide; trust is per scope and carries levels.
    ADD CONSTRAINT provider_admission_decisions_kind_shape CHECK (
        (kind = 'TRUST' AND channel = 'ALL')
        OR (kind = 'INTENT' AND scope_kind = 'PROVIDER' AND approved_revision IS NULL
            AND canonical_level IS NULL AND model_input_level IS NULL)),
    -- Data types are the six named ones; a revision is pinned only on the provider decision.
    ADD CONSTRAINT provider_admission_decisions_scope_values CHECK (
        (scope_kind <> 'DATA_TYPE' OR scope_value IN (
            'SCHEDULE', 'RESULT', 'IDENTITY', 'STATISTICS', 'LINEUPS', 'EVENTS'))
        AND (scope_kind <> 'COUNTRY' OR scope_value ~ '^[A-Z]{2}$')),
    -- Levels stay within each state's ceiling (Levels and ceilings).
    ADD CONSTRAINT provider_admission_decisions_levels CHECK (
        kind = 'INTENT'
        OR (canonical_level IS NULL AND model_input_level IS NULL)
        OR COALESCE(CASE state
            WHEN 'TRUSTED' THEN canonical_level = 'FULL' AND model_input_level = 'FULL'
            WHEN 'CONDITIONAL' THEN canonical_level = 'FULL'
                AND model_input_level IN ('FULL', 'CONFIRMED_ONLY')
            WHEN 'RESTRICTED' THEN canonical_level IN ('CONFIRMED_ONLY', 'STAGING_ONLY')
                AND model_input_level IS NOT NULL
            WHEN 'SUSPENDED' THEN canonical_level = 'NONE' AND model_input_level IS NOT NULL
        END, false)),
    -- Every decision from here on is versioned and complete. PR #721 rows predate it.
    ADD CONSTRAINT provider_admission_decisions_governed CHECK (
        control_seq IS NOT NULL AND expected_control_seq IS NOT NULL AND cause IS NOT NULL
        AND origin IS NOT NULL AND effective_before IS NOT NULL AND effective_after IS NOT NULL
        AND (kind = 'INTENT' OR (canonical_level IS NOT NULL AND model_input_level IS NOT NULL)))
        NOT VALID;

CREATE INDEX provider_admission_decisions_key
    ON football.provider_admission_decisions
       (provider_code, kind, channel, scope_kind, scope_value, control_seq DESC NULLS LAST,
        decided_at DESC, decision_id DESC);

-- The latest decision per (provider, kind, channel, scope). The first ten columns are
-- the PR #721 view's, so its readers keep working.
CREATE OR REPLACE VIEW football.provider_admission_current AS
SELECT DISTINCT ON (provider_code, kind, channel, scope_kind, scope_value)
       provider_code, scope_kind, scope_value, state, approved_revision, actor, reason,
       evidence, decision_id, decided_at,
       kind, channel, canonical_level, model_input_level, cause, origin, control_seq,
       policy_version, incident_id, assessment_id, owner_confirmation_id, previous_decision_id
FROM football.provider_admission_decisions
ORDER BY provider_code, kind, channel, scope_kind, scope_value,
         control_seq DESC NULLS LAST, decided_at DESC, decision_id DESC;

-- +goose StatementBegin
CREATE FUNCTION football.provider_level_rank(level text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE level WHEN 'FULL' THEN 3 WHEN 'CONFIRMED_ONLY' THEN 2
                      WHEN 'STAGING_ONLY' THEN 1 WHEN 'NONE' THEN 0 END
$$;

CREATE FUNCTION football.provider_state_rank(state text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE state WHEN 'TRUSTED' THEN 3 WHEN 'CONDITIONAL' THEN 2
                      WHEN 'RESTRICTED' THEN 1 WHEN 'SUSPENDED' THEN 0 END
$$;

-- The level one decision allows an operation. A PR #721 row has no levels; it is read
-- at the most restrictive level its state allows, so a missing level never widens.
CREATE FUNCTION football.provider_decision_level(
    kind text, state text, canonical_level text, model_input_level text, operation text)
RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN kind = 'INTENT' THEN
            CASE WHEN operation = 'FETCH' AND state = 'DISABLED' THEN 'NONE' ELSE 'FULL' END
        WHEN operation = 'FETCH' THEN CASE WHEN state = 'SUSPENDED' THEN 'NONE' ELSE 'FULL' END
        WHEN operation = 'CANONICAL' THEN COALESCE(canonical_level, CASE state
            WHEN 'SUSPENDED' THEN 'NONE' WHEN 'RESTRICTED' THEN 'STAGING_ONLY' ELSE 'FULL' END)
        ELSE COALESCE(model_input_level, CASE state
            WHEN 'TRUSTED' THEN 'FULL' WHEN 'CONDITIONAL' THEN 'CONFIRMED_ONLY' ELSE 'NONE' END)
    END
$$;
-- +goose StatementEnd

-- Effective permission (section 1, rules 1 to 5). scope keys name the record's scope
-- dimensions: country, competition_id, season_id, data_types (array) and source_revision.
-- An absent key means the dimension does not apply to the record; a key whose value is
-- null means the record has that dimension but its value is unknown, so every decision
-- of that kind applies (rule 5). A null channel means the channel is unknown, so every
-- intent applies. candidate, when given, is a decision evaluated as if it were the newest
-- row at its key; the ledger trigger uses it for effective_after. This version raises;
-- callers use football.provider_permission(), which turns any error into NONE.
-- +goose StatementBegin
CREATE FUNCTION football.evaluate_provider_permission(
    p_provider text, p_operation text, p_channel text, p_scope jsonb,
    p_candidate jsonb DEFAULT NULL)
RETURNS TABLE (level text, reasons jsonb, control_seq bigint)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, football AS $$
DECLARE
    v_seq bigint;
    v_lowest integer := 3;
    v_reasons jsonb := '[]';
    v_rank integer;
    v_level text;
    v_provider_decision boolean := false;
    v_pinned text;
    v_key text;
    v_rec record;
BEGIN
    IF p_operation IS NULL OR p_operation NOT IN ('FETCH', 'CANONICAL', 'MODEL_INPUT') THEN
        RAISE EXCEPTION 'unknown provider permission operation %', p_operation
            USING ERRCODE = '22023';
    END IF;
    IF p_channel IS NOT NULL AND p_channel NOT IN ('SCHEDULED', 'MANUAL', 'BACKFILL') THEN
        RAISE EXCEPTION 'unknown provider channel %', p_channel USING ERRCODE = '22023';
    END IF;
    IF p_scope IS NULL OR jsonb_typeof(p_scope) <> 'object' OR EXISTS (
        SELECT 1 FROM jsonb_object_keys(p_scope) k
        WHERE k NOT IN ('country', 'competition_id', 'season_id', 'data_types', 'source_revision'))
    THEN
        RAISE EXCEPTION 'invalid provider permission scope %', p_scope USING ERRCODE = '22023';
    END IF;
    SELECT p.control_seq INTO v_seq FROM football.providers p WHERE p.code = p_provider;
    IF NOT FOUND THEN
        RETURN QUERY SELECT 'NONE'::text,
            jsonb_build_array(jsonb_build_object('rule', 'UNKNOWN_PROVIDER')), NULL::bigint;
        RETURN;
    END IF;
    FOR v_rec IN
        WITH ledger AS (
            SELECT d.*, false AS candidate
            FROM football.provider_admission_decisions d WHERE d.provider_code = p_provider
            UNION ALL
            SELECT c.*, true
            FROM jsonb_populate_record(NULL::football.provider_admission_decisions, p_candidate) c
            WHERE p_candidate IS NOT NULL AND p_candidate->>'provider_code' = p_provider
        )
        SELECT DISTINCT ON (l.kind, l.channel, l.scope_kind, l.scope_value) l.*
        FROM ledger l
        ORDER BY l.kind, l.channel, l.scope_kind, l.scope_value, l.candidate DESC,
                 l.control_seq DESC NULLS LAST, l.decided_at DESC, l.decision_id DESC
    LOOP
        IF v_rec.kind = 'INTENT' THEN
            CONTINUE WHEN p_operation <> 'FETCH';
            CONTINUE WHEN NOT (v_rec.channel = 'ALL' OR p_channel IS NULL
                               OR v_rec.channel = p_channel);
        ELSIF v_rec.scope_kind = 'PROVIDER' THEN
            v_provider_decision := true;
            v_pinned := v_rec.approved_revision;
        ELSIF v_rec.scope_kind = 'DATA_TYPE' THEN
            CONTINUE WHEN NOT p_scope ? 'data_types';
            CONTINUE WHEN jsonb_typeof(p_scope->'data_types') = 'array'
                AND NOT (p_scope->'data_types') ? v_rec.scope_value;
        ELSE
            -- COUNTRY, COMPETITION, SEASON and SOURCE_REVISION compare one value.
            v_key := CASE v_rec.scope_kind WHEN 'COUNTRY' THEN 'country'
                WHEN 'COMPETITION' THEN 'competition_id' WHEN 'SEASON' THEN 'season_id'
                ELSE 'source_revision' END;
            CONTINUE WHEN NOT p_scope ? v_key;
            CONTINUE WHEN p_scope->>v_key IS NOT NULL AND p_scope->>v_key <> v_rec.scope_value;
        END IF;
        v_level := football.provider_decision_level(
            v_rec.kind, v_rec.state, v_rec.canonical_level, v_rec.model_input_level, p_operation);
        v_rank := football.provider_level_rank(v_level);
        IF v_rank < 3 THEN
            v_lowest := least(v_lowest, v_rank);
            v_reasons := v_reasons || jsonb_build_object(
                'rule', CASE WHEN v_rec.kind = 'INTENT' THEN 'INTENT' ELSE 'TRUST' END,
                'decision_id', v_rec.decision_id, 'kind', v_rec.kind, 'channel', v_rec.channel,
                'state', v_rec.state, 'cause', v_rec.cause, 'origin', v_rec.origin,
                'scope_kind', v_rec.scope_kind, 'scope_value', v_rec.scope_value,
                'level', v_level);
        END IF;
    END LOOP;
    IF NOT v_provider_decision THEN
        v_lowest := 0;
        v_reasons := v_reasons || jsonb_build_object('rule', 'NO_PROVIDER_DECISION');
    ELSIF v_pinned IS NOT NULL AND p_scope ? 'source_revision'
          AND (p_scope->>'source_revision' IS NULL OR p_scope->>'source_revision' <> v_pinned)
          AND v_lowest > 1 THEN
        v_lowest := 1;
        v_reasons := v_reasons || jsonb_build_object(
            'rule', 'UNAPPROVED_REVISION', 'approved_revision', v_pinned,
            'source_revision', p_scope->>'source_revision', 'level', 'STAGING_ONLY');
    END IF;
    RETURN QUERY SELECT CASE v_lowest WHEN 3 THEN 'FULL' WHEN 2 THEN 'CONFIRMED_ONLY'
                                      WHEN 1 THEN 'STAGING_ONLY' ELSE 'NONE' END,
                        v_reasons, v_seq;
END;
$$;

-- The permission every check uses. Fails closed: any error is NONE with its reason.
CREATE FUNCTION football.provider_permission(
    p_provider text, p_operation text, p_channel text DEFAULT NULL, p_scope jsonb DEFAULT '{}')
RETURNS TABLE (level text, reasons jsonb, control_seq bigint)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, football AS $$
BEGIN
    RETURN QUERY SELECT e.level, e.reasons, e.control_seq
    FROM football.evaluate_provider_permission(p_provider, p_operation, p_channel, p_scope) e;
EXCEPTION WHEN OTHERS THEN
    RETURN QUERY SELECT 'NONE'::text,
        jsonb_build_array(jsonb_build_object('rule', 'ERROR', 'sqlstate', SQLSTATE,
                                             'message', SQLERRM)),
        NULL::bigint;
END;
$$;

-- The provider-wide effective result recorded on each decision (effective_before and
-- effective_after): fetch per channel, canonical and model input with no narrower scope,
-- and the lowest level any narrower decision imposes.
CREATE FUNCTION football.provider_permission_summary(p_provider text, p_candidate jsonb DEFAULT NULL)
RETURNS jsonb LANGUAGE sql STABLE SET search_path = pg_catalog, football AS $$
    SELECT jsonb_build_object(
        'fetch', (SELECT jsonb_object_agg(COALESCE(channel, 'UNKNOWN'), e.level)
                  FROM unnest(ARRAY['SCHEDULED', 'MANUAL', 'BACKFILL', NULL]) channel,
                       LATERAL football.evaluate_provider_permission(
                           p_provider, 'FETCH', channel, '{}', p_candidate) e),
        'canonical', (SELECT e.level FROM football.evaluate_provider_permission(
            p_provider, 'CANONICAL', NULL, '{}', p_candidate) e),
        'model_input', (SELECT e.level FROM football.evaluate_provider_permission(
            p_provider, 'MODEL_INPUT', NULL, '{}', p_candidate) e),
        'canonical_lowest_scope', (SELECT e.level FROM football.evaluate_provider_permission(
            p_provider, 'CANONICAL', NULL, '{"country": null, "competition_id": null,
            "season_id": null, "data_types": null, "source_revision": null}', p_candidate) e),
        'model_input_lowest_scope', (SELECT e.level FROM football.evaluate_provider_permission(
            p_provider, 'MODEL_INPUT', NULL, '{"country": null, "competition_id": null,
            "season_id": null, "data_types": null, "source_revision": null}', p_candidate) e))
$$;

-- The channel of the write in progress, from the run named by matchforge.sync_run_id
-- (Go's CommandSyncRunner sets it for every job). No run counts as MANUAL. A run whose
-- channel cannot be told apart is NULL (unknown), so every channel's intent applies.
CREATE FUNCTION football.provider_write_channel() RETURNS text
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, football AS $$
DECLARE
    v_key text := NULLIF(current_setting('matchforge.sync_run_id', true), '');
    v_run record;
    v_scheduled boolean;
    v_backfill boolean;
    v_manual boolean;
BEGIN
    IF v_key IS NULL THEN
        RETURN 'MANUAL';
    END IF;
    IF v_key !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
        RETURN NULL;
    END IF;
    SELECT r.sync_type, r.parameters INTO v_run
    FROM football.product_sync_runs r WHERE r.run_id = v_key::uuid;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    v_scheduled := COALESCE(v_run.parameters->>'initiator', '') LIKE '%SCHEDULE%'
        OR v_run.parameters ? 'scheduled_history' OR v_run.parameters ? 'storage_schedule_slot';
    v_backfill := v_run.sync_type IN ('HISTORY_BACKFILL', 'OPENFOOTBALL', 'FOOTBALL_DATA_UK',
                                      'RESULT_RECOVERY')
        OR v_run.parameters ? 'full_history';
    v_manual := COALESCE(v_run.parameters->>'initiator', '') IN (
        'LOCAL_ADMIN_BROWSER', 'ADMIN_CLI', 'OWNER', 'ADMIN', 'ADMIN_RETRY');
    RETURN CASE
        WHEN v_scheduled AND NOT v_backfill AND NOT v_manual THEN 'SCHEDULED'
        WHEN v_backfill AND NOT v_scheduled AND NOT v_manual THEN 'BACKFILL'
        WHEN v_manual AND NOT v_scheduled AND NOT v_backfill THEN 'MANUAL'
    END;
END;
$$;
-- +goose StatementEnd

-- Rollout (Baseline at rollout). Appends without the transition trigger, which is
-- created afterwards; every row still carries its version, previous decision and
-- effective result. Dropped at the end of this migration.
-- +goose StatementBegin
CREATE FUNCTION football.provider_rollout_append(p_decision jsonb) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, football AS $$
DECLARE
    v_row football.provider_admission_decisions;
BEGIN
    v_row := jsonb_populate_record(NULL::football.provider_admission_decisions, p_decision);
    SELECT p.control_seq INTO STRICT v_row.expected_control_seq
    FROM football.providers p WHERE p.code = v_row.provider_code FOR NO KEY UPDATE;
    v_row.previous_decision_id := (
        SELECT d.decision_id FROM football.provider_admission_decisions d
        WHERE d.provider_code = v_row.provider_code AND d.kind = v_row.kind
          AND d.channel = v_row.channel AND d.scope_kind = v_row.scope_kind
          AND d.scope_value = v_row.scope_value
        ORDER BY d.control_seq DESC NULLS LAST, d.decided_at DESC, d.decision_id DESC LIMIT 1);
    v_row.decision_id := uuidv7();
    v_row.decided_at := clock_timestamp();
    v_row.control_seq := nextval('football.provider_control_seq');
    v_row.effective_before := football.provider_permission_summary(v_row.provider_code);
    v_row.effective_after := football.provider_permission_summary(v_row.provider_code, to_jsonb(v_row));
    INSERT INTO football.provider_admission_decisions SELECT v_row.*;
    UPDATE football.providers SET control_seq = v_row.control_seq WHERE code = v_row.provider_code;
END;
$$;

DO $rollout$
DECLARE
    v_provider record;
    v_legacy record;
    v_restated text;
    v_actor constant text := 'migration:20261205024733_provider_control_ledger';
BEGIN
    FOR v_provider IN SELECT p.code FROM football.providers p ORDER BY p.code LOOP
        -- OpenFootball first: directive section 2 keeps unverified OpenFootball data out of
        -- canonical data and model input while independently verified rows stay.
        IF v_provider.code = 'openfootball' THEN
            PERFORM football.provider_rollout_append(jsonb_build_object(
                'provider_code', 'openfootball', 'kind', 'TRUST', 'channel', 'ALL',
                'scope_kind', 'PROVIDER', 'scope_value', '*', 'state', 'SUSPENDED',
                'canonical_level', 'NONE', 'model_input_level', 'CONFIRMED_ONLY',
                'cause', 'INTEGRITY', 'origin', 'MIGRATION', 'actor', v_actor,
                'reason', 'Restates the 2 December 2026 OpenFootball suspension with its levels: '
                    'nothing new is admitted, and only independently confirmed rows stay in '
                    'model input.',
                'evidence', jsonb_build_object(
                    'owner_directive',
                    'AUTHORIZE_COMPREHENSIVE_PROVIDER_DATA_INTEGRITY_REMEDIATION_AND_PREVENTION_V1',
                    'directive_sections', jsonb_build_array('2', '20.12'),
                    'design', 'docs/architecture/provider-integrity-center.md#baseline-at-rollout',
                    'restates', (
                        SELECT d.decision_id FROM football.provider_admission_decisions d
                        WHERE d.provider_code = 'openfootball' AND d.scope_kind = 'PROVIDER'
                        ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1))));
        END IF;
        -- Every PR #721 row still current at its key gets explicit levels. A legacy
        -- restriction counts as INTEGRITY, so only reinstatement can lift it.
        FOR v_legacy IN
            SELECT DISTINCT ON (d.scope_kind, d.scope_value)
                   d.decision_id, d.scope_kind, d.scope_value, d.state, d.approved_revision,
                   d.control_seq
            FROM football.provider_admission_decisions d
            WHERE d.provider_code = v_provider.code AND d.kind = 'TRUST'
            ORDER BY d.scope_kind, d.scope_value, d.control_seq DESC NULLS LAST,
                     d.decided_at DESC, d.decision_id DESC
        LOOP
            CONTINUE WHEN v_legacy.control_seq IS NOT NULL;
            v_restated := CASE WHEN v_legacy.state IN ('TRUSTED', 'CONDITIONAL')
                               THEN 'CONDITIONAL' ELSE v_legacy.state END;
            PERFORM football.provider_rollout_append(jsonb_build_object(
                'provider_code', v_provider.code, 'kind', 'TRUST', 'channel', 'ALL',
                'scope_kind', v_legacy.scope_kind, 'scope_value', v_legacy.scope_value,
                'state', v_restated, 'approved_revision',
                CASE WHEN v_legacy.scope_kind = 'PROVIDER' THEN v_legacy.approved_revision END,
                'canonical_level', CASE v_restated WHEN 'CONDITIONAL' THEN 'FULL'
                    WHEN 'RESTRICTED' THEN 'STAGING_ONLY' ELSE 'NONE' END,
                'model_input_level', CASE v_restated WHEN 'CONDITIONAL' THEN 'FULL' ELSE 'NONE' END,
                'cause', CASE v_restated WHEN 'CONDITIONAL' THEN 'BASELINE' ELSE 'INTEGRITY' END,
                'origin', 'MIGRATION', 'actor', v_actor,
                'reason', 'Restates a decision recorded before governed admission with explicit levels.',
                'evidence', jsonb_build_object('restates', v_legacy.decision_id,
                    'basis', 'recorded before governed admission')));
        END LOOP;
        IF NOT EXISTS (
            SELECT 1 FROM football.provider_admission_decisions d
            WHERE d.provider_code = v_provider.code AND d.kind = 'TRUST'
              AND d.scope_kind = 'PROVIDER')
        THEN
            PERFORM football.provider_rollout_append(jsonb_build_object(
                'provider_code', v_provider.code, 'kind', 'TRUST', 'channel', 'ALL',
                'scope_kind', 'PROVIDER', 'scope_value', '*', 'state', 'CONDITIONAL',
                'canonical_level', 'FULL', 'model_input_level', 'FULL',
                'cause', 'BASELINE', 'origin', 'MIGRATION', 'actor', v_actor,
                'reason', 'Baseline at rollout: the provider was admitted before governed '
                    'admission. Not TRUSTED, because no assessment covers it yet.',
                'evidence', jsonb_build_object('basis', 'admitted before governed admission')));
        END IF;
        PERFORM football.provider_rollout_append(jsonb_build_object(
            'provider_code', v_provider.code, 'kind', 'INTENT', 'channel', 'ALL',
            'scope_kind', 'PROVIDER', 'scope_value', '*', 'state', 'ENABLED',
            'cause', 'BASELINE', 'origin', 'MIGRATION', 'actor', v_actor,
            'reason', 'Baseline at rollout: fetching was enabled before governed admission. '
                'Intent never changes trust.',
            'evidence', jsonb_build_object('basis', 'enabled before governed admission')));
    END LOOP;
END
$rollout$;
-- +goose StatementEnd

DROP FUNCTION football.provider_rollout_append(jsonb);

-- Transition rules (section 1, Transitions). They bind every writer, including the
-- bootstrap login and later migrations. Until assessments (PR 5), incidents (PR 13),
-- owner confirmations (PR 9) and reinstatement (PR 22) exist, every transition that
-- needs one of them is refused: a missing piece only causes refusals.
-- +goose StatementBegin
CREATE FUNCTION football.check_provider_decision() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_seq bigint;
    v_current football.provider_admission_decisions;
    v_provider_decision uuid;
    v_hold text;
    v_raise boolean := false;
    v_event text := NEW.evidence->>'official_source_event_id';
BEGIN
    IF NEW.origin IS NULL OR NEW.cause IS NULL OR NEW.expected_control_seq IS NULL THEN
        RAISE EXCEPTION 'a provider decision needs origin, cause and expected_control_seq'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.kind = 'TRUST' AND (NEW.canonical_level IS NULL OR NEW.model_input_level IS NULL) THEN
        RAISE EXCEPTION 'a TRUST decision needs canonical_level and model_input_level'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.policy_version IS NOT NULL OR NEW.incident_id IS NOT NULL
       OR NEW.assessment_id IS NOT NULL OR NEW.owner_confirmation_id IS NOT NULL THEN
        RAISE EXCEPTION 'provider decision references cannot be verified: this database records no integrity policies, assessments, incidents or owner confirmations yet'
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.origin = 'AUTOMATED' THEN
        RAISE EXCEPTION 'an AUTOMATED provider decision needs a policy version and an incident, which this database does not record yet'
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.cause = 'BASELINE' AND NEW.origin <> 'MIGRATION' THEN
        RAISE EXCEPTION 'cause BASELINE is recorded only by the rollout migration'
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.kind = 'INTENT' AND NEW.cause NOT IN ('BASELINE', 'OPERATIONAL', 'LICENSING') THEN
        RAISE EXCEPTION 'an INTENT decision has cause OPERATIONAL or LICENSING; trust holds are TRUST decisions'
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.approved_revision IS NOT NULL AND NEW.scope_kind <> 'PROVIDER' THEN
        RAISE EXCEPTION 'approved_revision is pinned only on the provider decision'
            USING ERRCODE = 'MFP03';
    END IF;

    -- Version check under the provider row lock, held until commit. Writers read the
    -- row FOR SHARE, so each write is ordered wholly before or after this decision.
    SELECT p.control_seq INTO v_seq FROM football.providers p
    WHERE p.code = NEW.provider_code FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown provider %', NEW.provider_code USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF NEW.expected_control_seq <> v_seq THEN
        RAISE EXCEPTION 'stale provider decision for %: expected control_seq %, current %',
            NEW.provider_code, NEW.expected_control_seq, v_seq
            USING ERRCODE = 'MFP09', HINT = 'Read the current decisions and decide again.';
    END IF;

    SELECT d.* INTO v_current FROM football.provider_admission_decisions d
    WHERE d.provider_code = NEW.provider_code AND d.kind = NEW.kind AND d.channel = NEW.channel
      AND d.scope_kind = NEW.scope_kind AND d.scope_value = NEW.scope_value
    ORDER BY d.control_seq DESC NULLS LAST, d.decided_at DESC, d.decision_id DESC LIMIT 1;
    IF NEW.previous_decision_id IS NOT NULL
       AND NEW.previous_decision_id IS DISTINCT FROM v_current.decision_id THEN
        RAISE EXCEPTION 'stale provider decision for %: it replaces %, but the current decision is %',
            NEW.provider_code, NEW.previous_decision_id, v_current.decision_id
            USING ERRCODE = 'MFP09';
    END IF;
    NEW.previous_decision_id := v_current.decision_id;

    SELECT d.decision_id INTO v_provider_decision FROM football.provider_admission_decisions d
    WHERE d.provider_code = NEW.provider_code AND d.kind = 'TRUST' AND d.scope_kind = 'PROVIDER'
    LIMIT 1;
    IF v_provider_decision IS NULL THEN
        -- A provider's first decision is its registration (written by the providers trigger).
        IF NOT (NEW.kind = 'TRUST' AND NEW.scope_kind = 'PROVIDER' AND NEW.state = 'RESTRICTED'
                AND NEW.cause = 'NEW_PROVIDER' AND NEW.canonical_level = 'STAGING_ONLY'
                AND NEW.model_input_level = 'NONE' AND NEW.approved_revision IS NULL) THEN
            RAISE EXCEPTION 'provider % has no decision yet; its first decision records it as a new provider (RESTRICTED, STAGING_ONLY, NONE)',
                NEW.provider_code USING ERRCODE = 'MFP03';
        END IF;
    ELSIF NEW.kind = 'TRUST' THEN
        v_hold := CASE
            WHEN v_current.cause = 'INTEGRITY'
                 OR (v_current.decision_id IS NOT NULL AND v_current.cause IS NULL
                     AND v_current.state IN ('RESTRICTED', 'SUSPENDED')) THEN 'INTEGRITY'
            WHEN v_current.cause = 'NEW_PROVIDER' THEN 'NEW_PROVIDER' END;
        IF NEW.cause = 'NEW_PROVIDER' AND v_hold IS DISTINCT FROM 'NEW_PROVIDER' THEN
            RAISE EXCEPTION 'only a newly registered provider has cause NEW_PROVIDER'
                USING ERRCODE = 'MFP03';
        END IF;
        IF v_current.decision_id IS NOT NULL THEN
            -- A raise lifts the state or either level, or clears or changes the pinned revision.
            v_raise := football.provider_state_rank(NEW.state)
                       > football.provider_state_rank(v_current.state)
                OR football.provider_level_rank(NEW.canonical_level)
                   > football.provider_level_rank(football.provider_decision_level(
                       'TRUST', v_current.state, v_current.canonical_level,
                       v_current.model_input_level, 'CANONICAL'))
                OR football.provider_level_rank(NEW.model_input_level)
                   > football.provider_level_rank(football.provider_decision_level(
                       'TRUST', v_current.state, v_current.canonical_level,
                       v_current.model_input_level, 'MODEL_INPUT'))
                OR (v_current.approved_revision IS NOT NULL
                    AND NEW.approved_revision IS DISTINCT FROM v_current.approved_revision);
        END IF;
        IF v_raise THEN
            IF v_hold = 'INTEGRITY' THEN
                RAISE EXCEPTION 'lifting the INTEGRITY hold on % is a reinstatement, which needs resolved incidents, a TRIAL assessment and an owner confirmation; this database does not accept reinstatement yet',
                    NEW.provider_code USING ERRCODE = 'MFP03';
            END IF;
            IF NEW.state = 'TRUSTED' THEN
                RAISE EXCEPTION 'TRUSTED needs a completed HEALTHY assessment under the current policy, which this database does not record yet'
                    USING ERRCODE = 'MFP03';
            END IF;
            IF v_current.approved_revision IS NOT NULL
               AND NEW.approved_revision IS DISTINCT FROM v_current.approved_revision THEN
                RAISE EXCEPTION 'changing or clearing approved_revision needs a TRIAL assessment of the new revision, which this database does not record yet'
                    USING ERRCODE = 'MFP03';
            END IF;
            IF v_hold = 'NEW_PROVIDER' THEN
                -- The one raise available now: the first owner-approved activation of an
                -- official-source scope admits its official_<publisher> provider.
                IF NOT (NEW.provider_code LIKE 'official\_%' AND NEW.scope_kind = 'PROVIDER'
                        AND NEW.state = 'CONDITIONAL' AND NEW.canonical_level = 'FULL'
                        AND NEW.model_input_level = 'FULL' AND NEW.approved_revision IS NULL
                        AND NEW.cause IN ('OPERATIONAL', 'LICENSING')
                        AND v_event ~ '^[0-9]{1,18}$'
                        AND EXISTS (
                            SELECT 1 FROM football.official_source_events e
                            WHERE e.event_id = v_event::bigint
                              AND left('official_' || e.publisher_code, 63) = NEW.provider_code
                              AND e.scope_code IS NOT NULL AND e.actor = 'OWNER'
                              AND e.to_status IN ('ADMITTED', 'ENABLED'))) THEN
                    RAISE EXCEPTION 'new provider % is admitted only by an owner-approved official-source activation (official_<publisher>, CONDITIONAL with FULL levels, evidence.official_source_event_id) or, once assessments exist, an assessed owner decision',
                        NEW.provider_code USING ERRCODE = 'MFP03';
                END IF;
            END IF;
        ELSIF v_hold = 'INTEGRITY' AND NEW.cause <> 'INTEGRITY' THEN
            RAISE EXCEPTION 'an INTEGRITY hold keeps cause INTEGRITY until reinstatement'
                USING ERRCODE = 'MFP03';
        ELSIF v_hold = 'NEW_PROVIDER' AND NEW.cause NOT IN ('NEW_PROVIDER', 'INTEGRITY') THEN
            RAISE EXCEPTION 'a new provider keeps cause NEW_PROVIDER until it is admitted'
                USING ERRCODE = 'MFP03';
        END IF;
    END IF;

    NEW.decided_at := clock_timestamp();
    NEW.control_seq := nextval('football.provider_control_seq');
    NEW.effective_before := football.provider_permission_summary(NEW.provider_code);
    NEW.effective_after := football.provider_permission_summary(NEW.provider_code, to_jsonb(NEW));
    RETURN NEW;
END;
$$;

-- After a decision: advance the provider's version and stage the committed control
-- event (entity type provider, scope admin:providers) that running work listens to.
CREATE FUNCTION football.publish_provider_decision() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_provider uuid;
BEGIN
    UPDATE football.providers SET control_seq = NEW.control_seq
    WHERE code = NEW.provider_code RETURNING id INTO v_provider;
    PERFORM football.stage_product_events(jsonb_build_array(jsonb_build_object(
        'scope', 'admin:providers', 'entity_type', 'provider', 'entity_id', v_provider,
        'changes', jsonb_build_array('control'), 'invalidates', jsonb_build_array('provider'),
        'payload', jsonb_build_object('provider', NEW.provider_code,
            'control_seq', NEW.control_seq, 'decision_id', NEW.decision_id,
            'kind', NEW.kind))));
    RETURN NULL;
END;
$$;

-- providers.control_seq starts at 0 and changes only to a recorded decision's version.
CREATE FUNCTION football.guard_provider_control_seq() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, football AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        NEW.control_seq := 0;
    ELSIF NEW.control_seq IS DISTINCT FROM OLD.control_seq AND (
        NEW.control_seq < OLD.control_seq OR NOT EXISTS (
            SELECT 1 FROM football.provider_admission_decisions d
            WHERE d.provider_code = NEW.code AND d.control_seq = NEW.control_seq)) THEN
        RAISE EXCEPTION 'providers.control_seq changes only with a recorded provider decision'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

-- Every provider registered from now on, by whichever writer, starts RESTRICTED with
-- cause NEW_PROVIDER: raw bytes and typed observations are kept, nothing canonical.
CREATE FUNCTION football.record_new_provider() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.provider_admission_decisions (
        provider_code, kind, channel, scope_kind, scope_value, state, canonical_level,
        model_input_level, cause, origin, actor, reason, evidence, expected_control_seq)
    VALUES (NEW.code, 'TRUST', 'ALL', 'PROVIDER', '*', 'RESTRICTED', 'STAGING_ONLY', 'NONE',
            'NEW_PROVIDER', 'MIGRATION', 'system:provider-registration',
            'Registered after governed admission: staging only until admitted by an owner-approved decision.',
            jsonb_build_object('basis', 'registered after governed admission',
                               'source_type', NEW.source_type,
                               'design', 'docs/architecture/provider-integrity-center.md#baseline-at-rollout'),
            NEW.control_seq);
    RETURN NULL;
END;
$$;

-- The only runtime writer of the ledger. decision is one JSON object with the ledger's
-- writable fields; origin MIGRATION is refused here. Returns the recorded version and
-- the provider-wide effective result after the decision.
CREATE FUNCTION football.record_provider_decision(decision jsonb)
RETURNS TABLE (decision_id uuid, control_seq bigint, effective_after jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_unknown text;
BEGIN
    IF decision IS NULL OR jsonb_typeof(decision) <> 'object' THEN
        RAISE EXCEPTION 'a provider decision is a JSON object' USING ERRCODE = '22023';
    END IF;
    SELECT string_agg(k, ', ' ORDER BY k) INTO v_unknown FROM jsonb_object_keys(decision) k
    WHERE k NOT IN ('provider_code', 'kind', 'channel', 'scope_kind', 'scope_value', 'state',
        'canonical_level', 'model_input_level', 'approved_revision', 'cause', 'origin', 'actor',
        'reason', 'evidence', 'expected_control_seq', 'previous_decision_id', 'policy_version',
        'incident_id', 'assessment_id', 'owner_confirmation_id');
    IF v_unknown IS NOT NULL THEN
        RAISE EXCEPTION 'unknown provider decision fields: %', v_unknown USING ERRCODE = '22023';
    END IF;
    IF decision->>'origin' IS NULL OR decision->>'origin' NOT IN ('MANUAL', 'AUTOMATED', 'OPERATION') THEN
        RAISE EXCEPTION 'provider decision origin must be MANUAL, AUTOMATED or OPERATION'
            USING ERRCODE = '22023';
    END IF;
    RETURN QUERY
    INSERT INTO football.provider_admission_decisions AS d (
        provider_code, kind, channel, scope_kind, scope_value, state, canonical_level,
        model_input_level, approved_revision, cause, origin, actor, reason, evidence,
        expected_control_seq, previous_decision_id, policy_version, incident_id,
        assessment_id, owner_confirmation_id)
    VALUES (
        decision->>'provider_code', COALESCE(decision->>'kind', 'TRUST'),
        COALESCE(decision->>'channel', 'ALL'), COALESCE(decision->>'scope_kind', 'PROVIDER'),
        COALESCE(decision->>'scope_value', '*'), decision->>'state',
        decision->>'canonical_level', decision->>'model_input_level',
        decision->>'approved_revision', decision->>'cause', decision->>'origin',
        decision->>'actor', decision->>'reason', decision->'evidence',
        (decision->>'expected_control_seq')::bigint,
        (decision->>'previous_decision_id')::uuid, decision->>'policy_version',
        (decision->>'incident_id')::uuid, (decision->>'assessment_id')::uuid,
        (decision->>'owner_confirmation_id')::uuid)
    RETURNING d.decision_id, d.control_seq, d.effective_after;
END;
$$;

-- Scoped write guard (section 2, Scope per write path). source_snapshots need FETCH of at
-- least STAGING_ONLY for the provider, revision and channel; match_provider_mappings
-- (IDENTITY) and product_team_match_history (RESULT and SCHEDULE) need CANONICAL FULL
-- for the provider, competition, season and revision. CONFIRMED_ONLY admission is not
-- checked here yet, so it refuses, erring toward exclusion. The provider row is read FOR
-- SHARE before evaluating, so a concurrent decision is waited for (READ COMMITTED) or
-- raises a serialization failure (REPEATABLE READ).
CREATE FUNCTION football.guard_provider_write() RETURNS trigger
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

REVOKE ALL ON FUNCTION football.record_provider_decision(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.check_provider_decision() FROM PUBLIC;
REVOKE ALL ON FUNCTION football.publish_provider_decision() FROM PUBLIC;
REVOKE ALL ON FUNCTION football.record_new_provider() FROM PUBLIC;
REVOKE ALL ON FUNCTION football.guard_provider_write() FROM PUBLIC;

CREATE TRIGGER provider_admission_decisions_transition BEFORE INSERT
    ON football.provider_admission_decisions FOR EACH ROW
    EXECUTE FUNCTION football.check_provider_decision();
CREATE TRIGGER provider_admission_decisions_publish AFTER INSERT
    ON football.provider_admission_decisions FOR EACH ROW
    EXECUTE FUNCTION football.publish_provider_decision();
CREATE TRIGGER providers_control_seq BEFORE INSERT OR UPDATE OF control_seq
    ON football.providers FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_control_seq();
CREATE TRIGGER providers_new_provider_decision AFTER INSERT
    ON football.providers FOR EACH ROW
    EXECUTE FUNCTION football.record_new_provider();

-- Scoped guards replace the PR #721 suspended-provider triggers in this transaction.
CREATE TRIGGER source_snapshots_provider_permission BEFORE INSERT
    ON football.source_snapshots FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_write();
CREATE TRIGGER match_provider_mappings_provider_permission BEFORE INSERT
    ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_write();
CREATE TRIGGER product_team_match_history_provider_permission
    BEFORE INSERT OR UPDATE OF source_provider_code
    ON football.product_team_match_history FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_write();
DROP TRIGGER product_team_match_history_provider_admission ON football.product_team_match_history;
DROP TRIGGER match_provider_mappings_provider_admission ON football.match_provider_mappings;
DROP TRIGGER source_snapshots_provider_admission ON football.source_snapshots;
DROP FUNCTION football.reject_suspended_provider_write();

-- Committed product events gain the provider entity and the admin:providers scope.
ALTER TABLE football.product_event_streams DROP CONSTRAINT product_event_streams_scope_check,
    ADD CONSTRAINT product_event_streams_scope_check CHECK (scope ~
        '^(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync|admin:providers)$');
ALTER TABLE football.product_events DROP CONSTRAINT product_events_scope_check,
    ADD CONSTRAINT product_events_scope_check CHECK (scope ~
        '^(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync|admin:providers)$'),
    DROP CONSTRAINT product_events_entity_type_check,
    ADD CONSTRAINT product_events_entity_type_check
        CHECK (entity_type IN ('fixture', 'sync_run', 'report', 'prediction', 'provider'));
ALTER TABLE football.product_event_entities DROP CONSTRAINT product_event_entities_entity_type_check,
    ADD CONSTRAINT product_event_entities_entity_type_check
        CHECK (entity_type IN ('fixture', 'sync_run', 'report', 'prediction', 'provider'));

-- +goose Down
-- +goose StatementBegin
DO $down$
BEGIN
    IF EXISTS (SELECT 1 FROM football.provider_admission_decisions WHERE control_seq IS NOT NULL) THEN
        RAISE EXCEPTION 'governed provider decisions are recorded; roll forward';
    END IF;
    IF EXISTS (SELECT 1 FROM football.product_events WHERE entity_type = 'provider')
       OR EXISTS (SELECT 1 FROM football.product_event_entities WHERE entity_type = 'provider') THEN
        RAISE EXCEPTION 'provider control events are recorded; roll forward';
    END IF;
END
$down$;
-- +goose StatementEnd
ALTER TABLE football.product_event_entities DROP CONSTRAINT product_event_entities_entity_type_check,
    ADD CONSTRAINT product_event_entities_entity_type_check
        CHECK (entity_type IN ('fixture', 'sync_run', 'report', 'prediction'));
ALTER TABLE football.product_events DROP CONSTRAINT product_events_entity_type_check,
    ADD CONSTRAINT product_events_entity_type_check
        CHECK (entity_type IN ('fixture', 'sync_run', 'report', 'prediction')),
    DROP CONSTRAINT product_events_scope_check,
    ADD CONSTRAINT product_events_scope_check CHECK (scope ~
        '^(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync)$');
ALTER TABLE football.product_event_streams DROP CONSTRAINT product_event_streams_scope_check,
    ADD CONSTRAINT product_event_streams_scope_check CHECK (scope ~
        '^(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync)$');

-- +goose StatementBegin
CREATE FUNCTION football.reject_suspended_provider_write() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    code text;
BEGIN
    IF TG_ARGV[0] = 'provider_id' THEN
        SELECT p.code INTO code FROM football.providers p WHERE p.id = NEW.provider_id;
    ELSE
        code := NEW.source_provider_code;
    END IF;
    IF EXISTS (SELECT 1 FROM football.provider_admission_current c
               WHERE c.provider_code = code AND c.scope_kind = 'PROVIDER'
                 AND c.state = 'SUSPENDED') THEN
        RAISE EXCEPTION 'provider % is suspended from production admission', code
            USING ERRCODE = 'check_violation',
                  HINT = 'See football.provider_admission_current for the decision and evidence.';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER source_snapshots_provider_admission BEFORE INSERT
    ON football.source_snapshots FOR EACH ROW
    EXECUTE FUNCTION football.reject_suspended_provider_write('provider_id');
CREATE TRIGGER match_provider_mappings_provider_admission BEFORE INSERT
    ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.reject_suspended_provider_write('provider_id');
CREATE TRIGGER product_team_match_history_provider_admission
    BEFORE INSERT OR UPDATE OF source_provider_code
    ON football.product_team_match_history FOR EACH ROW
    EXECUTE FUNCTION football.reject_suspended_provider_write('source_provider_code');
DROP TRIGGER product_team_match_history_provider_permission ON football.product_team_match_history;
DROP TRIGGER match_provider_mappings_provider_permission ON football.match_provider_mappings;
DROP TRIGGER source_snapshots_provider_permission ON football.source_snapshots;
DROP TRIGGER providers_new_provider_decision ON football.providers;
DROP TRIGGER providers_control_seq ON football.providers;
DROP TRIGGER provider_admission_decisions_publish ON football.provider_admission_decisions;
DROP TRIGGER provider_admission_decisions_transition ON football.provider_admission_decisions;
DROP FUNCTION football.guard_provider_write();
DROP FUNCTION football.record_provider_decision(jsonb);
DROP FUNCTION football.record_new_provider();
DROP FUNCTION football.guard_provider_control_seq();
DROP FUNCTION football.publish_provider_decision();
DROP FUNCTION football.check_provider_decision();
DROP FUNCTION football.provider_write_channel();
DROP FUNCTION football.provider_permission_summary(text, jsonb);
DROP FUNCTION football.provider_permission(text, text, text, jsonb);
DROP FUNCTION football.evaluate_provider_permission(text, text, text, jsonb, jsonb);
DROP FUNCTION football.provider_decision_level(text, text, text, text, text);
DROP FUNCTION football.provider_state_rank(text);
DROP FUNCTION football.provider_level_rank(text);
DROP VIEW football.provider_admission_current;
CREATE VIEW football.provider_admission_current AS
SELECT DISTINCT ON (provider_code, scope_kind, scope_value)
       provider_code, scope_kind, scope_value, state, approved_revision, actor, reason,
       evidence, decision_id, decided_at
FROM football.provider_admission_decisions
ORDER BY provider_code, scope_kind, scope_value, decided_at DESC, decision_id DESC;
DROP INDEX football.provider_admission_decisions_key;
ALTER TABLE football.provider_admission_decisions
    DROP CONSTRAINT provider_admission_decisions_governed,
    DROP CONSTRAINT provider_admission_decisions_levels,
    DROP CONSTRAINT provider_admission_decisions_scope_values,
    DROP CONSTRAINT provider_admission_decisions_kind_shape,
    DROP CONSTRAINT provider_admission_decisions_state_check,
    DROP CONSTRAINT provider_admission_decisions_scope_kind_check,
    ADD CONSTRAINT provider_admission_decisions_state_check
        CHECK (state IN ('TRUSTED', 'CONDITIONAL', 'RESTRICTED', 'SUSPENDED')),
    ADD CONSTRAINT provider_admission_decisions_scope_kind_check CHECK (scope_kind IN (
        'PROVIDER', 'COUNTRY', 'COMPETITION', 'SEASON', 'DATA_TYPE'));
ALTER TABLE football.provider_admission_decisions
    DROP COLUMN effective_after, DROP COLUMN effective_before, DROP COLUMN control_seq,
    DROP COLUMN expected_control_seq, DROP COLUMN previous_decision_id,
    DROP COLUMN owner_confirmation_id, DROP COLUMN assessment_id, DROP COLUMN incident_id,
    DROP COLUMN policy_version, DROP COLUMN origin, DROP COLUMN cause,
    DROP COLUMN model_input_level, DROP COLUMN canonical_level, DROP COLUMN channel,
    DROP COLUMN kind;
ALTER TABLE football.providers DROP COLUMN control_seq;
DROP SEQUENCE football.provider_control_seq;
