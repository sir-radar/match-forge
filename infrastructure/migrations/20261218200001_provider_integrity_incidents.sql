-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds append-only provider_integrity_incidents and provider_integrity_incident_events tables, the provider_integrity_resolution_cases view, and the PROVIDER_INTEGRITY_HOLD quarantine reason with optional incident_id. Updates check_provider_decision() to verify policy_version and incident_id and allow AUTOMATED integrity lowerings, and updates history_result_confirmed() to accept VERIFIED findings from completed VERIFICATION assessments. The previous build never writes incidents, AUTOMATED decisions, or PROVIDER_INTEGRITY_HOLD quarantines, so its writes are unaffected."}
-- +goose Up

-- Provider Integrity Center, section 4 (docs/architecture/provider-integrity-center.md).
-- Incidents, append-only event chains, committed provider alert events,
-- PROVIDER_INTEGRITY_HOLD quarantines, and AUTOMATED integrity restrictions.

CREATE TABLE football.provider_integrity_incidents (
    incident_id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL REFERENCES football.providers (code),
    root_cause_key text NOT NULL CHECK (root_cause_key ~ '^[A-Z][A-Z0-9_]{0,127}$'),
    scope_kind text NOT NULL CHECK (
        scope_kind IN ('PROVIDER', 'COUNTRY', 'COMPETITION', 'SEASON', 'DATA_TYPE', 'SOURCE_REVISION')),
    scope_value text NOT NULL DEFAULT '*',
    dedup_key text NOT NULL CHECK (length(dedup_key) BETWEEN 1 AND 512),
    severity text NOT NULL CHECK (severity IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    policy_version integer NOT NULL REFERENCES football.provider_integrity_policies (version),
    current_state text NOT NULL DEFAULT 'DETECTED' CHECK (
        current_state IN ('DETECTED', 'INVESTIGATING', 'CONTAINED', 'REMEDIATING', 'VERIFYING', 'RESOLVED', 'REOPENED')),
    acknowledged_at timestamptz,
    opened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE UNIQUE INDEX provider_integrity_incidents_open_dedup
    ON football.provider_integrity_incidents (provider_code, root_cause_key, scope_kind, scope_value)
    WHERE current_state <> 'RESOLVED';

CREATE INDEX provider_integrity_incidents_provider_state
    ON football.provider_integrity_incidents (provider_code, current_state, opened_at DESC);

CREATE TABLE football.provider_integrity_incident_events (
    event_id uuid PRIMARY KEY DEFAULT uuidv7(),
    incident_id uuid NOT NULL REFERENCES football.provider_integrity_incidents (incident_id),
    previous_event_id uuid REFERENCES football.provider_integrity_incident_events (event_id),
    kind text NOT NULL CHECK (kind IN (
        'DETECTED', 'INVESTIGATING', 'CONTAINED', 'REMEDIATING', 'VERIFYING',
        'RESOLVED', 'REOPENED', 'ACKNOWLEDGED', 'ESCALATED', 'SEVERITY_RAISED',
        'FINDINGS_ADDED', 'NOTE', 'HOLD_LINKED', 'AUTO_RESTRICTED',
        'REMEDIATION_PLANNED', 'REMEDIATION_STARTED', 'REMEDIATION_EXECUTED',
        'RECURRENCE_DETECTED')),
    actor text NOT NULL CHECK (length(actor) BETWEEN 1 AND 128),
    reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 2000),
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(evidence) = 'object'),
    evidence_sha256 football.sha256_hex NOT NULL,
    decision_id uuid REFERENCES football.provider_admission_decisions (decision_id),
    assessment_id uuid REFERENCES football.provider_integrity_assessments (assessment_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX provider_integrity_incident_events_incident
    ON football.provider_integrity_incident_events (incident_id, created_at, event_id);

CREATE UNIQUE INDEX provider_integrity_incident_events_first
    ON football.provider_integrity_incident_events (incident_id)
    WHERE previous_event_id IS NULL;

CREATE UNIQUE INDEX provider_integrity_incident_events_prev
    ON football.provider_integrity_incident_events (incident_id, previous_event_id)
    WHERE previous_event_id IS NOT NULL;

-- +goose StatementBegin
CREATE FUNCTION football.guard_provider_integrity_incident() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'provider integrity incidents cannot be deleted'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    IF (NEW.incident_id, NEW.provider_code, NEW.root_cause_key, NEW.scope_kind,
        NEW.scope_value, NEW.dedup_key, NEW.policy_version, NEW.opened_at)
       IS DISTINCT FROM
       (OLD.incident_id, OLD.provider_code, OLD.root_cause_key, OLD.scope_kind,
        OLD.scope_value, OLD.dedup_key, OLD.policy_version, OLD.opened_at) THEN
        RAISE EXCEPTION 'provider integrity incident identity is immutable'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    IF current_setting('matchforge.incident_event_active', true) IS DISTINCT FROM 'on' THEN
        RAISE EXCEPTION 'provider integrity incident state changes only through incident events'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER provider_integrity_incidents_guard BEFORE UPDATE OR DELETE
    ON football.provider_integrity_incidents FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_integrity_incident();
CREATE TRIGGER provider_integrity_incidents_no_truncate BEFORE TRUNCATE
    ON football.provider_integrity_incidents FOR EACH STATEMENT
    EXECUTE FUNCTION football.guard_multi_model_immutable();

-- +goose StatementBegin
CREATE FUNCTION football.guard_provider_integrity_incident_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_incident football.provider_integrity_incidents;
    v_last_event_id uuid;
    v_last_receipt_at timestamptz;
    v_new_severity text;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'provider integrity incident events are append-only'
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;

    SELECT * INTO v_incident
    FROM football.provider_integrity_incidents
    WHERE incident_id = NEW.incident_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown provider integrity incident %', NEW.incident_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;

    SELECT e.event_id INTO v_last_event_id
    FROM football.provider_integrity_incident_events e
    WHERE e.incident_id = NEW.incident_id
    ORDER BY e.created_at DESC, e.event_id DESC
    LIMIT 1;

    IF v_last_event_id IS NULL THEN
        IF NEW.kind <> 'DETECTED' OR NEW.previous_event_id IS NOT NULL THEN
            RAISE EXCEPTION 'first event for incident % must be DETECTED with null previous_event_id', NEW.incident_id
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    ELSE
        IF NEW.kind = 'DETECTED' THEN
            RAISE EXCEPTION 'incident % already has a DETECTED event', NEW.incident_id
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
        IF NEW.previous_event_id IS DISTINCT FROM v_last_event_id THEN
            RAISE EXCEPTION 'incident event chain mismatch for %: expected previous_event_id %',
                NEW.incident_id, v_last_event_id
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    END IF;

    IF NEW.kind IN ('HOLD_LINKED', 'AUTO_RESTRICTED') AND NEW.decision_id IS NULL THEN
        RAISE EXCEPTION '% event requires decision_id', NEW.kind
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.kind = 'SEVERITY_RAISED' THEN
        v_new_severity := NEW.evidence->>'new_severity';
        IF v_new_severity IS NULL OR v_new_severity NOT IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL') THEN
            RAISE EXCEPTION 'SEVERITY_RAISED requires evidence.new_severity'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    IF NEW.kind = 'INVESTIGATING' AND v_incident.current_state NOT IN ('DETECTED', 'REOPENED') THEN
        RAISE EXCEPTION 'cannot transition incident % from % to INVESTIGATING',
            NEW.incident_id, v_incident.current_state
            USING ERRCODE = 'object_not_in_prerequisite_state';
    ELSIF NEW.kind = 'CONTAINED' AND v_incident.current_state NOT IN ('DETECTED', 'INVESTIGATING', 'REOPENED') THEN
        RAISE EXCEPTION 'cannot transition incident % from % to CONTAINED',
            NEW.incident_id, v_incident.current_state
            USING ERRCODE = 'object_not_in_prerequisite_state';
    ELSIF NEW.kind = 'REMEDIATING' AND v_incident.current_state NOT IN ('DETECTED', 'INVESTIGATING', 'CONTAINED', 'REOPENED') THEN
        RAISE EXCEPTION 'cannot transition incident % from % to REMEDIATING',
            NEW.incident_id, v_incident.current_state
            USING ERRCODE = 'object_not_in_prerequisite_state';
    ELSIF NEW.kind = 'VERIFYING' THEN
        IF v_incident.current_state NOT IN ('CONTAINED', 'REMEDIATING') THEN
            RAISE EXCEPTION 'cannot transition incident % from % to VERIFYING',
                NEW.incident_id, v_incident.current_state
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM football.provider_integrity_incident_events e
            WHERE e.incident_id = NEW.incident_id AND e.kind = 'REMEDIATION_EXECUTED'
        ) THEN
            RAISE EXCEPTION 'VERIFYING requires at least one REMEDIATION_EXECUTED receipt for incident %',
                NEW.incident_id
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    ELSIF NEW.kind = 'RESOLVED' THEN
        IF v_incident.current_state NOT IN ('CONTAINED', 'REMEDIATING', 'VERIFYING') THEN
            RAISE EXCEPTION 'cannot resolve incident % from state %',
                NEW.incident_id, v_incident.current_state
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
        IF NEW.assessment_id IS NULL THEN
            RAISE EXCEPTION 'RESOLVED requires a completed VERIFICATION assessment_id'
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
        SELECT max(e.created_at) INTO v_last_receipt_at
        FROM football.provider_integrity_incident_events e
        WHERE e.incident_id = NEW.incident_id AND e.kind = 'REMEDIATION_EXECUTED';

        IF NOT EXISTS (
            SELECT 1 FROM football.provider_integrity_assessments a
            WHERE a.assessment_id = NEW.assessment_id
              AND a.provider_code = v_incident.provider_code
              AND a.kind = 'VERIFICATION'
              AND a.status = 'COMPLETED'
              AND (v_last_receipt_at IS NULL OR a.started_at > v_last_receipt_at)
              AND NOT EXISTS (
                  SELECT 1 FROM football.provider_integrity_findings f
                  WHERE f.assessment_id = a.assessment_id
                    AND f.status = 'CONFIRMED'
                    AND (v_incident.scope_kind = 'PROVIDER'
                         OR f.scope_key = v_incident.scope_value
                         OR f.scope_key = 'competition:' || v_incident.scope_value)
              )
        ) THEN
            RAISE EXCEPTION 'RESOLVED requires a clean VERIFICATION assessment for % started after the last remediation receipt',
                NEW.incident_id
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    ELSIF NEW.kind = 'REOPENED' AND v_incident.current_state <> 'RESOLVED' THEN
        RAISE EXCEPTION 'only a RESOLVED incident can be REOPENED (current: %)', v_incident.current_state
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;

    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.apply_provider_integrity_incident_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_provider_uuid uuid;
    v_provider_code text;
BEGIN
    PERFORM set_config('matchforge.incident_event_active', 'on', true);

    UPDATE football.provider_integrity_incidents
       SET current_state = CASE
               WHEN NEW.kind IN ('DETECTED', 'INVESTIGATING', 'CONTAINED', 'REMEDIATING', 'VERIFYING', 'RESOLVED', 'REOPENED')
               THEN NEW.kind
               WHEN NEW.kind = 'RECURRENCE_DETECTED' AND current_state = 'RESOLVED'
               THEN 'REOPENED'
               ELSE current_state
           END,
           acknowledged_at = CASE
               WHEN NEW.kind = 'ACKNOWLEDGED' THEN COALESCE(acknowledged_at, NEW.created_at)
               ELSE acknowledged_at
           END,
           severity = CASE
               WHEN NEW.kind = 'SEVERITY_RAISED' THEN NEW.evidence->>'new_severity'
               ELSE severity
           END,
           updated_at = NEW.created_at
     WHERE incident_id = NEW.incident_id
     RETURNING provider_code INTO v_provider_code;

    PERFORM set_config('matchforge.incident_event_active', 'off', true);

    IF NEW.kind IN ('DETECTED', 'SEVERITY_RAISED', 'RECURRENCE_DETECTED', 'AUTO_RESTRICTED', 'ESCALATED') THEN
        SELECT id INTO v_provider_uuid FROM football.providers WHERE code = v_provider_code;
        IF v_provider_uuid IS NOT NULL THEN
            PERFORM football.stage_product_events(jsonb_build_array(jsonb_build_object(
                'scope', 'admin:providers',
                'entity_type', 'provider',
                'entity_id', v_provider_uuid,
                'changes', jsonb_build_array('incident', NEW.kind),
                'invalidates', jsonb_build_array('provider', 'provider_incidents'),
                'payload', jsonb_build_object(
                    'provider', v_provider_code,
                    'incident_id', NEW.incident_id,
                    'event_id', NEW.event_id,
                    'kind', NEW.kind
                )
            )));
        END IF;
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER provider_integrity_incident_events_guard BEFORE INSERT OR UPDATE OR DELETE
    ON football.provider_integrity_incident_events FOR EACH ROW
    EXECUTE FUNCTION football.guard_provider_integrity_incident_event();
CREATE TRIGGER provider_integrity_incident_events_apply AFTER INSERT
    ON football.provider_integrity_incident_events FOR EACH ROW
    EXECUTE FUNCTION football.apply_provider_integrity_incident_event();
CREATE TRIGGER provider_integrity_incident_events_no_truncate BEFORE TRUNCATE
    ON football.provider_integrity_incident_events FOR EACH STATEMENT
    EXECUTE FUNCTION football.guard_multi_model_immutable();

-- Extend product_result_quarantines with PROVIDER_INTEGRITY_HOLD and optional incident_id.
ALTER TABLE football.product_result_quarantines
    ADD COLUMN incident_id uuid REFERENCES football.provider_integrity_incidents (incident_id);
ALTER TABLE football.product_result_quarantines
    DROP CONSTRAINT product_result_quarantines_reason_check;
ALTER TABLE football.product_result_quarantines
    ADD CONSTRAINT product_result_quarantines_reason_check
        CHECK (reason IN ('PROVIDER_FINAL_DISAGREEMENT', 'OPERATOR_HOLD', 'PROVIDER_INTEGRITY_HOLD'));
ALTER TABLE football.product_result_quarantines
    ADD CONSTRAINT product_result_quarantines_integrity_incident
        CHECK (reason <> 'PROVIDER_INTEGRITY_HOLD' OR incident_id IS NOT NULL);

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.forbid_result_quarantine_rewrite() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_event_id text;
BEGIN
    IF TG_OP = 'DELETE' OR OLD.released_at IS NOT NULL
       OR (OLD.quarantine_id, OLD.fixture_id, OLD.reason, OLD.evidence, OLD.opened_at, OLD.incident_id)
          IS DISTINCT FROM (NEW.quarantine_id, NEW.fixture_id, NEW.reason, NEW.evidence, NEW.opened_at, NEW.incident_id) THEN
        RAISE EXCEPTION 'result quarantines are append-only; only an open row may be released'
            USING ERRCODE = '55000';
    END IF;
    IF OLD.reason = 'PROVIDER_INTEGRITY_HOLD' AND NEW.released_at IS NOT NULL THEN
        IF NEW.release_reason IS NULL OR NEW.release_reason NOT LIKE 'incident_event:%' THEN
            RAISE EXCEPTION 'PROVIDER_INTEGRITY_HOLD quarantine % can only be released by citing incident_event:<uuid>',
                OLD.quarantine_id
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
        v_event_id := substring(NEW.release_reason FROM '^incident_event:([0-9a-fA-F-]{36})');
        IF v_event_id IS NULL OR NOT EXISTS (
            SELECT 1 FROM football.provider_integrity_incident_events e
            WHERE e.event_id = v_event_id::uuid AND e.incident_id = OLD.incident_id
        ) THEN
            RAISE EXCEPTION 'PROVIDER_INTEGRITY_HOLD release % does not reference a valid event for incident %',
                NEW.release_reason, OLD.incident_id
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- Update check_provider_decision() to verify policy_version & incident_id and allow AUTOMATED lowerings.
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

-- Verified findings from a completed VERIFICATION assessment also confirm a record under CONFIRMED_ONLY.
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
                     AND football.provider_model_input_full(pr.code))
        OR EXISTS (SELECT 1 FROM football.provider_integrity_findings f
                   JOIN football.provider_integrity_assessments a ON a.assessment_id = f.assessment_id
                   JOIN fixtures fx ON fx.fixture_id = f.fixture_id
                   WHERE a.provider_code = p_provider
                     AND a.kind = 'VERIFICATION'
                     AND a.status = 'COMPLETED'
                     AND f.outcome = 'VERIFIED'))
$$;
-- +goose StatementEnd

-- Resolution Center view for provider integrity incidents.
CREATE VIEW football.provider_integrity_resolution_cases AS
SELECT
    'provider_incident:' || i.incident_id::text AS case_key,
    i.incident_id,
    i.provider_code,
    i.root_cause_key,
    i.scope_kind,
    i.scope_value,
    i.dedup_key,
    i.severity,
    i.policy_version,
    i.current_state,
    i.acknowledged_at,
    i.opened_at,
    i.updated_at,
    (SELECT count(*) FROM football.provider_integrity_incident_events e WHERE e.incident_id = i.incident_id) AS event_count
FROM football.provider_integrity_incidents i;

-- +goose Down
DROP VIEW IF EXISTS football.provider_integrity_resolution_cases;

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

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.forbid_result_quarantine_rewrite() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR OLD.released_at IS NOT NULL
       OR (OLD.quarantine_id, OLD.fixture_id, OLD.reason, OLD.evidence, OLD.opened_at)
          IS DISTINCT FROM (NEW.quarantine_id, NEW.fixture_id, NEW.reason, NEW.evidence, NEW.opened_at) THEN
        RAISE EXCEPTION 'result quarantines are append-only; only an open row may be released'
            USING ERRCODE = '55000';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

DELETE FROM football.product_result_quarantines WHERE reason = 'PROVIDER_INTEGRITY_HOLD';
ALTER TABLE football.product_result_quarantines DROP CONSTRAINT IF EXISTS product_result_quarantines_integrity_incident;
ALTER TABLE football.product_result_quarantines DROP CONSTRAINT IF EXISTS product_result_quarantines_reason_check;
ALTER TABLE football.product_result_quarantines ADD CONSTRAINT product_result_quarantines_reason_check
    CHECK (reason IN ('PROVIDER_FINAL_DISAGREEMENT', 'OPERATOR_HOLD'));
ALTER TABLE football.product_result_quarantines DROP COLUMN IF EXISTS incident_id;

DROP TRIGGER IF EXISTS provider_integrity_incident_events_no_truncate ON football.provider_integrity_incident_events;
DROP TRIGGER IF EXISTS provider_integrity_incident_events_apply ON football.provider_integrity_incident_events;
DROP TRIGGER IF EXISTS provider_integrity_incident_events_guard ON football.provider_integrity_incident_events;
DROP FUNCTION IF EXISTS football.apply_provider_integrity_incident_event();
DROP FUNCTION IF EXISTS football.guard_provider_integrity_incident_event();

DROP TRIGGER IF EXISTS provider_integrity_incidents_no_truncate ON football.provider_integrity_incidents;
DROP TRIGGER IF EXISTS provider_integrity_incidents_guard ON football.provider_integrity_incidents;
DROP FUNCTION IF EXISTS football.guard_provider_integrity_incident();

DROP TABLE IF EXISTS football.provider_integrity_incident_events;
DROP TABLE IF EXISTS football.provider_integrity_incidents;
