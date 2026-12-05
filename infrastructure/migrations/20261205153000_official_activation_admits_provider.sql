-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds the owner routine official_source_admin_admit_provider() (SECURITY DEFINER, fixed search_path) that the first owner-approved official-source activation calls in its own transaction to register official_<publisher> and record its CONDITIONAL, FULL/FULL TRUST decision (docs/architecture/provider-integrity-center.md, PR 8). No table or row changes at migration time; previous builds never call it."}
-- +goose Up
-- +goose StatementBegin
-- The first owner-approved activation (ADMITTED or ENABLED) of an official-source
-- scope admits its official_<publisher> provider. The provider is registered here if
-- no import has registered it yet; the registration trigger records it RESTRICTED
-- with cause NEW_PROVIDER. Only a provider still at NEW_PROVIDER is raised, citing
-- the activation event, so a later activation never raises a lowered provider and
-- an INTEGRITY hold still needs reinstatement. Returns the decision's control_seq,
-- or NULL when no decision was needed.
CREATE FUNCTION football.official_source_admin_admit_provider(
    p_publisher text, p_scope text, p_to_status text, p_provider_id uuid
) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_code text := left('official_' || p_publisher, 63);
    v_cause text;
    v_seq bigint;
    v_event bigint;
    v_decision record;
BEGIN
    IF p_to_status NOT IN ('ADMITTED', 'ENABLED') THEN
        RAISE EXCEPTION 'official provider admission follows an ADMITTED or ENABLED activation, not %',
            p_to_status USING ERRCODE = '22023';
    END IF;
    SELECT max(e.event_id) INTO v_event FROM football.official_source_events e
    WHERE e.publisher_code = p_publisher AND e.scope_code = p_scope
      AND e.actor = 'OWNER' AND e.to_status = p_to_status;
    IF v_event IS NULL THEN
        RAISE EXCEPTION 'no owner-approved % event for official source %/%', p_to_status, p_publisher, p_scope
            USING ERRCODE = 'MFP03';
    END IF;
    INSERT INTO football.providers (id, code, name, source_type)
    SELECT p_provider_id, v_code, p.publisher_name, 'http_api'
    FROM football.official_source_publishers p WHERE p.publisher_code = p_publisher
    ON CONFLICT (code) DO NOTHING;
    SELECT p.control_seq INTO v_seq FROM football.providers p WHERE p.code = v_code FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown official publisher %', p_publisher USING ERRCODE = '22023';
    END IF;
    SELECT d.cause INTO v_cause FROM football.provider_admission_decisions d
    WHERE d.provider_code = v_code AND d.kind = 'TRUST' AND d.scope_kind = 'PROVIDER'
    ORDER BY d.control_seq DESC NULLS LAST, d.decided_at DESC LIMIT 1;
    IF v_cause IS DISTINCT FROM 'NEW_PROVIDER' THEN
        RETURN NULL;
    END IF;
    SELECT * INTO v_decision FROM football.record_provider_decision(jsonb_build_object(
        'provider_code', v_code, 'kind', 'TRUST', 'state', 'CONDITIONAL',
        'canonical_level', 'FULL', 'model_input_level', 'FULL', 'cause', 'OPERATIONAL',
        'origin', 'MANUAL', 'actor', 'owner:official-source-activation',
        'reason', format('Owner-approved activation of official-source scope %s/%s (%s).',
                         p_publisher, p_scope, p_to_status),
        'evidence', jsonb_build_object('official_source_event_id', v_event::text),
        'expected_control_seq', v_seq));
    RETURN v_decision.control_seq;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.official_source_admin_admit_provider(text, text, text, uuid) FROM PUBLIC;

-- +goose Down
DROP FUNCTION football.official_source_admin_admit_provider(text, text, text, uuid);
