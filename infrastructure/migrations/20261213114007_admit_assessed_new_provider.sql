-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "check_provider_decision() accepts one more transition: an owner-approved admission of a NEW_PROVIDER hold that cites a completed, clean assessment. Every decision the running build writes is accepted or refused as before, since it never sets assessment_id. history_result_confirmed() stops counting SoccerVital and API-Football, or Soccerway and Flashscore, as independent of each other; its signature is unchanged."}
-- +goose Up

-- Providers that republish one upstream feed are one source, never corroboration.
-- The Python twin is football.product.live_resources.FEEDS.
-- +goose StatementBegin
CREATE FUNCTION football.same_provider_feed(p_first text, p_second text)
RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
    SELECT p_first = p_second
        OR (p_first IN ('soccerway', 'flashscore') AND p_second IN ('soccerway', 'flashscore'))
        OR (p_first IN ('api_football', 'soccervital')
            AND p_second IN ('api_football', 'soccervital'))
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.history_result_confirmed(
    p_provider text, p_fixture uuid, p_home smallint, p_away smallint)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    WITH fixtures AS (
        SELECT p_fixture AS fixture_id
        UNION
        SELECT r.member_fixture_id FROM football.fixture_identity_resolutions r
        WHERE r.active AND r.representative_fixture_id = p_fixture
          AND r.resolution_status IN ('UNIQUE', 'DUPLICATE_RESOLVED'))
    SELECT p_home IS NOT NULL AND p_away IS NOT NULL AND (
        EXISTS (SELECT 1 FROM football.official_result_applications a
                JOIN fixtures f ON f.fixture_id = a.fixture_id
                WHERE a.home_score = p_home AND a.away_score = p_away)
        OR EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                   JOIN fixtures f ON f.fixture_id = o.canonical_fixture_id
                   WHERE NOT football.same_provider_feed(o.provider_code, p_provider) AND o.canonical_status = 'FINISHED'
                     AND o.home_score = p_home AND o.away_score = p_away
                     AND football.provider_model_input_full(o.provider_code))
        OR EXISTS (SELECT 1 FROM football.match_observations m
                   JOIN fixtures f ON f.fixture_id = m.match_id
                   JOIN football.providers pr ON pr.id = m.provider_id
                   WHERE NOT football.same_provider_feed(pr.code, p_provider) AND m.lifecycle = 'completed'
                     AND m.home_score = p_home AND m.away_score = p_away
                     AND football.provider_model_input_full(pr.code)))
$$;
-- +goose StatementEnd

-- The evidence that admits a provider registered after rollout (provider-integrity-center.md,
-- Transitions): the owner's recorded approval and a completed FULL assessment of its staged
-- data, finished within the policy's seven-day freshness window, with at least 100 records
-- verified against an independent provider and no open finding.
-- +goose StatementBegin
CREATE FUNCTION football.new_provider_assessed(p_decision football.provider_admission_decisions)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    SELECT p_decision.assessment_id IS NOT NULL
        AND p_decision.kind = 'TRUST' AND p_decision.scope_kind = 'PROVIDER'
        AND p_decision.state = 'CONDITIONAL' AND p_decision.canonical_level = 'FULL'
        AND p_decision.model_input_level IN ('FULL', 'CONFIRMED_ONLY')
        AND p_decision.approved_revision IS NULL AND p_decision.cause = 'OPERATIONAL'
        AND length(btrim(COALESCE(p_decision.evidence->>'owner_decision', ''))) > 0
        AND EXISTS (
            SELECT 1 FROM football.provider_integrity_assessments a
            WHERE a.assessment_id = p_decision.assessment_id
              AND a.provider_code = p_decision.provider_code
              AND a.kind = 'FULL' AND a.status = 'COMPLETED'
              AND a.policy_version = (SELECT max(version) FROM football.provider_integrity_policies)
              AND a.finished_at > clock_timestamp() - interval '7 days'
              AND COALESCE((a.summary->>'verified')::int, 0) >= 100
              AND NOT EXISTS (
                  SELECT 1 FROM football.provider_integrity_findings f
                  WHERE f.assessment_id = a.assessment_id
                    AND f.status IN ('CONFIRMED', 'SUSPECTED', 'DISPUTED')))
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.new_provider_assessed(football.provider_admission_decisions) FROM PUBLIC;

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.check_provider_decision() RETURNS trigger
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
       OR NEW.owner_confirmation_id IS NOT NULL THEN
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
                IF NOT football.new_provider_assessed(NEW) AND NOT (NEW.provider_code LIKE 'official\_%' AND NEW.scope_kind = 'PROVIDER'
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

    IF NEW.assessment_id IS NOT NULL AND NOT (v_raise AND v_hold = 'NEW_PROVIDER') THEN
        RAISE EXCEPTION 'assessment_id is cited only by the decision that admits a new provider'
            USING ERRCODE = 'MFP03';
    END IF;

    NEW.decided_at := clock_timestamp();
    NEW.control_seq := nextval('football.provider_control_seq');
    NEW.effective_before := football.provider_permission_summary(NEW.provider_code);
    NEW.effective_after := football.provider_permission_summary(NEW.provider_code, to_jsonb(NEW));
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- +goose Down
-- A provider admitted through an assessment keeps its recorded decisions; only new
-- assessed admissions are refused again.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.check_provider_decision() RETURNS trigger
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
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.history_result_confirmed(
    p_provider text, p_fixture uuid, p_home smallint, p_away smallint)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    WITH fixtures AS (
        SELECT p_fixture AS fixture_id
        UNION
        SELECT r.member_fixture_id FROM football.fixture_identity_resolutions r
        WHERE r.active AND r.representative_fixture_id = p_fixture
          AND r.resolution_status IN ('UNIQUE', 'DUPLICATE_RESOLVED'))
    SELECT p_home IS NOT NULL AND p_away IS NOT NULL AND (
        EXISTS (SELECT 1 FROM football.official_result_applications a
                JOIN fixtures f ON f.fixture_id = a.fixture_id
                WHERE a.home_score = p_home AND a.away_score = p_away)
        OR EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                   JOIN fixtures f ON f.fixture_id = o.canonical_fixture_id
                   WHERE o.provider_code <> p_provider AND o.canonical_status = 'FINISHED'
                     AND o.home_score = p_home AND o.away_score = p_away
                     AND football.provider_model_input_full(o.provider_code))
        OR EXISTS (SELECT 1 FROM football.match_observations m
                   JOIN fixtures f ON f.fixture_id = m.match_id
                   JOIN football.providers pr ON pr.id = m.provider_id
                   WHERE pr.code <> p_provider AND m.lifecycle = 'completed'
                     AND m.home_score = p_home AND m.away_score = p_away
                     AND football.provider_model_input_full(pr.code)))
$$;
-- +goose StatementEnd
DROP FUNCTION football.new_provider_assessed(football.provider_admission_decisions);
DROP FUNCTION football.same_provider_feed(text, text);
