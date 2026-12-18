-- Stage 22: Evidence-driven provider reinstatement enforcement in check_provider_decision().
-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Enables evidence-driven reinstatement in check_provider_decision() when incidents are resolved, a clean TRIAL assessment exists, and an unused REINSTATEMENT owner confirmation is cited; existing decisions remain compatible."}

-- +goose Up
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
    IF NEW.policy_version IS NOT NULL AND NOT (
        NEW.policy_version ~ '^[0-9]+$'
        AND EXISTS (
            SELECT 1 FROM football.provider_integrity_policies p
            WHERE p.version = NEW.policy_version::integer
        )
    ) THEN
        RAISE EXCEPTION 'unknown provider integrity policy version %', NEW.policy_version
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.incident_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM football.provider_integrity_incidents i
        WHERE i.incident_id = NEW.incident_id AND i.provider_code = NEW.provider_code
    ) THEN
        RAISE EXCEPTION 'unknown provider integrity incident % for provider %',
            NEW.incident_id, NEW.provider_code
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.origin = 'AUTOMATED' AND (
        NEW.kind <> 'TRUST' OR NEW.cause <> 'INTEGRITY'
        OR NEW.policy_version IS NULL OR NEW.incident_id IS NULL
    ) THEN
        RAISE EXCEPTION 'an AUTOMATED provider decision must be a TRUST INTEGRITY decision with policy_version and incident_id'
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
        IF NOT (NEW.kind = 'TRUST' AND NEW.scope_kind = 'PROVIDER' AND NEW.state = 'RESTRICTED'
                AND NEW.cause = 'NEW_PROVIDER' AND NEW.canonical_level = 'STAGING_ONLY'
                AND NEW.model_input_level = 'NONE' AND NEW.approved_revision IS NULL) THEN
            RAISE EXCEPTION 'provider % has no decision yet; its first decision records it as a new provider (RESTRICTED, STAGING_ONLY, NONE)',
                NEW.provider_code USING ERRCODE = 'MFP03';
        END IF;
    ELSIF NEW.kind = 'TRUST' THEN
        IF NEW.cause = 'INTEGRITY' AND NEW.incident_id IS NULL THEN
            RAISE EXCEPTION 'an INTEGRITY trust decision requires an incident_id'
                USING ERRCODE = 'MFP03';
        END IF;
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
            IF NEW.origin = 'AUTOMATED' THEN
                RAISE EXCEPTION 'an AUTOMATED provider decision cannot raise state or levels'
                    USING ERRCODE = 'MFP03';
            END IF;
            IF v_hold = 'INTEGRITY' THEN
                IF EXISTS (
                    SELECT 1 FROM football.provider_integrity_incidents i
                    WHERE i.provider_code = NEW.provider_code
                      AND i.current_state <> 'RESOLVED'
                ) THEN
                    RAISE EXCEPTION 'reinstating % requires all provider integrity incidents to be RESOLVED',
                        NEW.provider_code USING ERRCODE = 'MFP03';
                END IF;
                IF NEW.assessment_id IS NULL OR NOT EXISTS (
                    SELECT 1 FROM football.provider_integrity_assessments a
                    WHERE a.assessment_id = NEW.assessment_id
                      AND a.provider_code = NEW.provider_code
                      AND a.kind = 'TRIAL'
                      AND a.status = 'COMPLETED'
                      AND NOT EXISTS (
                          SELECT 1 FROM football.provider_integrity_findings f
                          WHERE f.assessment_id = a.assessment_id
                            AND f.status = 'CONFIRMED'
                      )
                ) THEN
                    RAISE EXCEPTION 'reinstating % requires a clean completed TRIAL assessment',
                        NEW.provider_code USING ERRCODE = 'MFP03';
                END IF;
                IF NEW.owner_confirmation_id IS NULL
                   OR NOT EXISTS (
                       SELECT 1 FROM football.owner_confirmations c
                       WHERE c.confirmation_id = NEW.owner_confirmation_id
                         AND c.subject_kind = 'REINSTATEMENT'
                         AND c.provider_code = NEW.provider_code
                         AND c.control_seq = NEW.expected_control_seq
                   )
                   OR EXISTS (
                       SELECT 1 FROM football.provider_admission_decisions d
                       WHERE d.owner_confirmation_id = NEW.owner_confirmation_id
                   ) THEN
                    RAISE EXCEPTION 'reinstating % requires an unused REINSTATEMENT owner confirmation for control_seq %',
                        NEW.provider_code, NEW.expected_control_seq USING ERRCODE = 'MFP03';
                END IF;
            END IF;
            IF NEW.state = 'TRUSTED' THEN
                RAISE EXCEPTION 'TRUSTED needs a completed HEALTHY assessment under the current policy, which this database does not record yet'
                    USING ERRCODE = 'MFP03';
            END IF;
            IF v_current.approved_revision IS NOT NULL
               AND NEW.approved_revision IS DISTINCT FROM v_current.approved_revision
               AND v_hold IS DISTINCT FROM 'INTEGRITY' THEN
                RAISE EXCEPTION 'changing or clearing approved_revision needs a TRIAL assessment of the new revision, which this database does not record yet'
                    USING ERRCODE = 'MFP03';
            END IF;
            IF v_hold = 'NEW_PROVIDER' THEN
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

    IF NEW.assessment_id IS NOT NULL AND NOT (v_raise AND v_hold IN ('NEW_PROVIDER', 'INTEGRITY')) THEN
        RAISE EXCEPTION 'assessment_id is cited only by the decision that admits a new provider or reinstates an integrity hold'
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.owner_confirmation_id IS NOT NULL AND NOT (v_raise AND v_hold = 'INTEGRITY') THEN
        RAISE EXCEPTION 'owner_confirmation_id is cited only by a reinstatement decision'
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
    IF NEW.owner_confirmation_id IS NOT NULL THEN
        RAISE EXCEPTION 'owner_confirmation_id cannot be verified until reinstatement is enabled'
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.policy_version IS NOT NULL AND NOT (
        NEW.policy_version ~ '^[0-9]+$'
        AND EXISTS (
            SELECT 1 FROM football.provider_integrity_policies p
            WHERE p.version = NEW.policy_version::integer
        )
    ) THEN
        RAISE EXCEPTION 'unknown provider integrity policy version %', NEW.policy_version
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.incident_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM football.provider_integrity_incidents i
        WHERE i.incident_id = NEW.incident_id AND i.provider_code = NEW.provider_code
    ) THEN
        RAISE EXCEPTION 'unknown provider integrity incident % for provider %',
            NEW.incident_id, NEW.provider_code
            USING ERRCODE = 'MFP03';
    END IF;
    IF NEW.origin = 'AUTOMATED' AND (
        NEW.kind <> 'TRUST' OR NEW.cause <> 'INTEGRITY'
        OR NEW.policy_version IS NULL OR NEW.incident_id IS NULL
    ) THEN
        RAISE EXCEPTION 'an AUTOMATED provider decision must be a TRUST INTEGRITY decision with policy_version and incident_id'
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
        IF NOT (NEW.kind = 'TRUST' AND NEW.scope_kind = 'PROVIDER' AND NEW.state = 'RESTRICTED'
                AND NEW.cause = 'NEW_PROVIDER' AND NEW.canonical_level = 'STAGING_ONLY'
                AND NEW.model_input_level = 'NONE' AND NEW.approved_revision IS NULL) THEN
            RAISE EXCEPTION 'provider % has no decision yet; its first decision records it as a new provider (RESTRICTED, STAGING_ONLY, NONE)',
                NEW.provider_code USING ERRCODE = 'MFP03';
        END IF;
    ELSIF NEW.kind = 'TRUST' THEN
        IF NEW.cause = 'INTEGRITY' AND NEW.incident_id IS NULL THEN
            RAISE EXCEPTION 'an INTEGRITY trust decision requires an incident_id'
                USING ERRCODE = 'MFP03';
        END IF;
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
            IF NEW.origin = 'AUTOMATED' THEN
                RAISE EXCEPTION 'an AUTOMATED provider decision cannot raise state or levels'
                    USING ERRCODE = 'MFP03';
            END IF;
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
