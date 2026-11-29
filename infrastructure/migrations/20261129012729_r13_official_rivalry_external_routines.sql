-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds owner-defined SECURITY DEFINER routines that carry each R13 table's second-runtime writes verbatim. No table, view, trigger or existing function changes; the previous build never calls them and keeps writing directly until scripts/v3_roles.py grants re-derives the table grants."}
-- +goose Up
-- V3 R13: one domain writer per table (ADR 0006). The worker owns the official-source
-- registry and the rivalry registry; the API owns official discovery settings and the
-- external-source lifecycle. The other runtime's writes, and the row locks it takes on
-- those tables, run through these routines with a fixed search_path. Each body is the
-- statement the caller used to run, so Admin and worker behaviour is unchanged.

-- +goose StatementBegin
-- Admin (API) writes to the worker-owned official-source registry.
CREATE FUNCTION football.official_source_admin_lock_scope(p_publisher text, p_scope text)
RETURNS TABLE (scope_status text, scope_revision integer, scope_adapter text, scope_competition text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    RETURN QUERY SELECT s.status, s.revision, s.adapter, s.competition_id::text
    FROM football.official_source_scopes s
    WHERE s.publisher_code = p_publisher AND s.scope_code = p_scope FOR UPDATE;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_source_admin_record_event(
    p_publisher text, p_scope text, p_action text, p_from text, p_to text,
    p_actor text, p_reason text, p_details jsonb
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.official_source_events
        (publisher_code, scope_code, action, from_status, to_status, actor, reason, details)
    VALUES (p_publisher, p_scope, p_action, p_from, p_to, p_actor, p_reason, p_details);
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_source_admin_create_publisher(
    p_code text, p_name text, p_region text, p_country text, p_website text,
    p_domain text, p_ownership_evidence text[], p_terms_url text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.official_source_publishers
        (publisher_code, publisher_name, region, country_code, website, canonical_domain,
         ownership_evidence_urls, terms_url, origin)
    VALUES (p_code, p_name, p_region, p_country, p_website, p_domain,
            p_ownership_evidence, p_terms_url, 'ADMIN');
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_source_admin_add_publisher_evidence(p_code text, p_urls text[])
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.official_source_publishers
    SET ownership_evidence_urls = ARRAY(SELECT DISTINCT unnest(ownership_evidence_urls || p_urls)),
        updated_at = statement_timestamp()
    WHERE publisher_code = p_code;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_source_admin_propose_scope(
    p_publisher text, p_scope text, p_name text, p_url text, p_reason text,
    p_evidence text[], p_competition_type text, p_gender text, p_age_category text,
    p_season_label text, p_score_basis text, p_acquisition_method text,
    p_competition_id text, p_source_competition_code text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.official_source_scopes
        (publisher_code, scope_code, name, url, status, reason_code, reason, evidence_urls,
         competition_type, gender, age_category, season_label, score_basis, acquisition_method,
         competition_id, source_competition_code, origin, revision)
    VALUES (p_publisher, p_scope, p_name, p_url, 'INSPECTION_REQUIRED', 'ADMIN_PROPOSAL', p_reason,
            ARRAY(SELECT DISTINCT unnest(p_evidence)), p_competition_type, p_gender,
            p_age_category, p_season_label, p_score_basis, p_acquisition_method,
            p_competition_id::uuid, p_source_competition_code, 'ADMIN', 1);
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_source_admin_map_scope(
    p_publisher text, p_scope text, p_competition_id text, p_source_competition_code text,
    p_score_basis text, p_season_label text, p_evidence text[], p_status text, p_reason text,
    p_extraction jsonb, p_set_extraction boolean
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.official_source_scopes SET
        competition_id = p_competition_id::uuid, source_competition_code = p_source_competition_code,
        score_basis = p_score_basis, season_label = p_season_label,
        extraction = CASE WHEN p_set_extraction THEN p_extraction ELSE extraction END,
        evidence_urls = ARRAY(SELECT DISTINCT unnest(evidence_urls || p_evidence)),
        status = p_status,
        schedule_interval_hours = CASE WHEN p_status IN ('ENABLED','PAUSED') THEN schedule_interval_hours END,
        reason_code = 'ADMIN_MAPPING', reason = p_reason, revision = revision + 1,
        updated_at = statement_timestamp()
    WHERE publisher_code = p_publisher AND scope_code = p_scope;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_source_admin_schedule_scope(
    p_publisher text, p_scope text, p_status text, p_interval_hours integer,
    p_reason_code text, p_reason text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.official_source_scopes SET status = p_status,
        schedule_interval_hours = p_interval_hours, reason_code = p_reason_code, reason = p_reason,
        revision = revision + 1, updated_at = statement_timestamp()
    WHERE publisher_code = p_publisher AND scope_code = p_scope;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_source_admin_set_timezone(
    p_publisher text, p_scope text, p_timezone text, p_evidence jsonb
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.official_source_scopes SET
        kickoff_timezone = p_timezone,
        kickoff_timezone_evidence = CASE WHEN p_evidence IS NULL THEN NULL
            ELSE p_evidence || jsonb_build_object('recorded_at', statement_timestamp()) END,
        revision = revision + 1, updated_at = statement_timestamp()
    WHERE publisher_code = p_publisher AND scope_code = p_scope;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- Resume keeps the stored interval, so its reason is built from that column.
CREATE FUNCTION football.official_source_admin_set_status(
    p_publisher text, p_scope text, p_status text, p_reason_code text, p_reason text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.official_source_scopes SET status = p_status, reason_code = p_reason_code,
        reason = CASE WHEN p_status = 'ENABLED'
            THEN 'Acquired automatically every ' || schedule_interval_hours || ' hours.' ELSE p_reason END,
        revision = revision + 1, updated_at = statement_timestamp()
    WHERE publisher_code = p_publisher AND scope_code = p_scope;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_source_admin_edit_publisher(
    p_code text, p_name text, p_website text, p_domain text, p_region text,
    p_country text, p_terms_url text, p_ownership_evidence text[]
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.official_source_publishers SET publisher_name = p_name, website = p_website,
        canonical_domain = p_domain, region = p_region, country_code = p_country,
        terms_url = p_terms_url, ownership_evidence_urls = p_ownership_evidence,
        updated_at = statement_timestamp()
    WHERE publisher_code = p_code;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_source_admin_edit_scope(
    p_publisher text, p_scope text, p_name text, p_competition_type text, p_gender text,
    p_age_category text, p_season_label text, p_score_basis text, p_acquisition_method text,
    p_source_competition_code text, p_competition_id text, p_url text, p_resources text[],
    p_evidence text[], p_timezone text, p_timezone_evidence jsonb, p_extraction jsonb,
    p_reset_adapter boolean, p_status text, p_reason_code text, p_reason text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.official_source_scopes SET
        name = p_name, competition_type = p_competition_type, gender = p_gender,
        age_category = p_age_category, season_label = p_season_label, score_basis = p_score_basis,
        acquisition_method = p_acquisition_method, source_competition_code = p_source_competition_code,
        competition_id = p_competition_id::uuid, url = p_url, resources = p_resources,
        evidence_urls = p_evidence, kickoff_timezone = p_timezone,
        kickoff_timezone_evidence = p_timezone_evidence, extraction = p_extraction,
        adapter = CASE WHEN p_reset_adapter THEN NULL ELSE adapter END,
        status = p_status,
        reason_code = CASE WHEN p_reason_code = '' THEN reason_code ELSE p_reason_code END,
        reason = CASE WHEN p_reason = '' THEN reason ELSE p_reason END,
        revision = revision + 1, updated_at = statement_timestamp()
    WHERE publisher_code = p_publisher AND scope_code = p_scope;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- Admin (API) writes to the worker-owned rivalry registry.
CREATE FUNCTION football.rivalry_admin_lock(p_rivalry text)
RETURNS TABLE (rivalry_before jsonb, rivalry_status text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    RETURN QUERY SELECT to_jsonb(d), d.review_status FROM football.rivalry_definitions d
    WHERE d.rivalry_id = p_rivalry FOR UPDATE;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.rivalry_admin_add_references(p_rivalry text, p_references jsonb)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.rivalry_definitions SET source_references = source_references || p_references
    WHERE rivalry_id = p_rivalry;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.rivalry_admin_update_fields(
    p_rivalry text, p_name text, p_kind text, p_types text[], p_scope text[],
    p_valid_from text, p_valid_to text, p_clear_valid_to boolean, p_summary text, p_notes text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.rivalry_definitions SET
        name = COALESCE(p_name, name),
        -- A corrected type sets the badge and scope unless a label is given.
        display_kind = COALESCE(p_kind, CASE WHEN p_types IS NULL THEN display_kind
            WHEN p_types && ARRAY['SAME_CITY','REGIONAL'] THEN 'DERBY' ELSE 'RIVALRY' END),
        geographic_scope = CASE WHEN p_types IS NULL OR geographic_scope = 'INTERNATIONAL' THEN geographic_scope
            WHEN 'SAME_CITY' = ANY(p_types) THEN 'CITY' WHEN 'REGIONAL' = ANY(p_types) THEN 'REGION'
            ELSE 'NATIONAL' END,
        rivalry_types = COALESCE(p_types, rivalry_types),
        competition_scope = COALESCE(p_scope, competition_scope),
        valid_from = COALESCE(p_valid_from::date, valid_from),
        valid_to = CASE WHEN p_clear_valid_to THEN NULL ELSE COALESCE(p_valid_to::date, valid_to) END,
        summary = COALESCE(p_summary, summary), notes = COALESCE(p_notes, notes)
    WHERE rivalry_id = p_rivalry;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.rivalry_admin_review(p_rivalry text, p_status text, p_actor text)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.rivalry_definitions SET
        review_status = COALESCE(NULLIF(p_status, ''), review_status), reviewed_by = p_actor,
        reviewed_at = clock_timestamp(), review_hint = NULL, revision = revision + 1,
        updated_at = clock_timestamp()
    WHERE rivalry_id = p_rivalry;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.rivalry_admin_record_change(
    p_rivalry text, p_action text, p_actor text, p_reason text, p_before jsonb
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.rivalry_events (subject_type, subject_id, action, actor, reason, before, after)
    SELECT 'RIVALRY', p_rivalry, p_action, p_actor, p_reason, p_before, to_jsonb(d)
    FROM football.rivalry_definitions d WHERE d.rivalry_id = p_rivalry;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- One Admin binding decision: the binding change, the cleared suggestions and the event,
-- in the caller's transaction. Returns the rows the binding change affected.
CREATE FUNCTION football.rivalry_admin_decide_binding(
    p_action text, p_club text, p_team text, p_reason text, p_actor text
) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    affected bigint;
BEGIN
    IF p_action IN ('bind', 'reject') THEN
        INSERT INTO football.rivalry_team_bindings (club_key, team_id, status, method, evidence, decided_by)
        VALUES (p_club, p_team::uuid, CASE p_action WHEN 'bind' THEN 'ACTIVE' ELSE 'REJECTED' END,
                'ADMIN', jsonb_build_object('reason', p_reason), p_actor)
        ON CONFLICT (club_key, team_id) DO UPDATE SET status = EXCLUDED.status, method = 'ADMIN',
            evidence = EXCLUDED.evidence, decided_by = EXCLUDED.decided_by, decided_at = clock_timestamp();
    ELSIF p_action = 'release' THEN
        DELETE FROM football.rivalry_team_bindings WHERE club_key = p_club AND team_id = p_team::uuid;
    ELSE
        RAISE EXCEPTION 'action must be bind, reject or release' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected = 0 THEN
        RETURN 0;
    END IF;
    -- A decided team is not suggested again; the next maintenance pass agrees.
    DELETE FROM football.rivalry_link_suggestions WHERE team_id = p_team::uuid;
    INSERT INTO football.rivalry_events (subject_type, subject_id, action, actor, reason, after)
    VALUES ('BINDING', p_club || '|' || p_team, upper(p_action), p_actor, p_reason,
            jsonb_build_object('action', p_action));
    RETURN affected;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- Worker writes to the API-owned official discovery settings and external-source lifecycle.
CREATE FUNCTION football.official_source_record_catalog(p_digest text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.official_source_settings
    SET catalog_sha256 = p_digest, catalog_reconciled_at = statement_timestamp(),
        updated_at = statement_timestamp();
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- The source row lock is the mutex that serialises an external source's operations.
CREATE FUNCTION football.external_source_lock(p_code text, p_skip_locked boolean)
RETURNS TABLE (source_lifecycle text, source_candidate_version integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    IF p_skip_locked THEN
        RETURN QUERY SELECT s.lifecycle, s.candidate_version FROM football.external_source_settings s
        WHERE s.source_code = p_code FOR UPDATE SKIP LOCKED;
    ELSE
        RETURN QUERY SELECT s.lifecycle, s.candidate_version FROM football.external_source_settings s
        WHERE s.source_code = p_code FOR UPDATE;
    END IF;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.external_source_require_custom_adapter(p_code text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    UPDATE football.external_source_settings SET lifecycle = 'CUSTOM_ADAPTER_REQUIRED'
    WHERE source_code = p_code;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.external_source_save_detected(
    p_code text, p_configuration jsonb, p_evidence text
) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.external_source_versions (source_code, version, configuration, origin, evidence)
    VALUES (p_code, 1, p_configuration, 'DETECTED', p_evidence);
    UPDATE football.external_source_settings SET candidate_version = 1, lifecycle = 'CONFIGURING'
    WHERE source_code = p_code;
    RETURN 1;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- Make a changed detected mapping the candidate. The approved revision is kept.
CREATE FUNCTION football.external_source_adopt_detected(
    p_code text, p_configuration jsonb, p_evidence text
) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    adopted integer;
BEGIN
    INSERT INTO football.external_source_versions (source_code, version, configuration, origin, evidence)
    SELECT p_code, coalesce(max(version), 0) + 1, p_configuration, 'DETECTED', p_evidence
    FROM football.external_source_versions WHERE source_code = p_code
    RETURNING version INTO adopted;
    UPDATE football.external_source_settings SET candidate_version = adopted,
        lifecycle = CASE WHEN lifecycle IN ('DRAFT','CUSTOM_ADAPTER_REQUIRED')
                         THEN 'CONFIGURING' ELSE lifecycle END
    WHERE source_code = p_code;
    RETURN adopted;
END;
$$;
-- +goose StatementEnd

REVOKE ALL ON FUNCTION football.official_source_admin_lock_scope(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_record_event(text, text, text, text, text, text, text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_create_publisher(text, text, text, text, text, text, text[], text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_add_publisher_evidence(text, text[]) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_propose_scope(text, text, text, text, text, text[], text, text, text, text, text, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_map_scope(text, text, text, text, text, text, text[], text, text, jsonb, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_schedule_scope(text, text, text, integer, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_set_timezone(text, text, text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_set_status(text, text, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_edit_publisher(text, text, text, text, text, text, text, text[]) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_admin_edit_scope(text, text, text, text, text, text, text, text, text, text, text, text, text[], text[], text, jsonb, jsonb, boolean, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.rivalry_admin_lock(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.rivalry_admin_add_references(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.rivalry_admin_update_fields(text, text, text, text[], text[], text, text, boolean, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.rivalry_admin_review(text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.rivalry_admin_record_change(text, text, text, text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.rivalry_admin_decide_binding(text, text, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.official_source_record_catalog(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.external_source_lock(text, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.external_source_require_custom_adapter(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.external_source_save_detected(text, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.external_source_adopt_detected(text, jsonb, text) FROM PUBLIC;

-- +goose Down
DROP FUNCTION football.external_source_adopt_detected(text, jsonb, text);
DROP FUNCTION football.external_source_save_detected(text, jsonb, text);
DROP FUNCTION football.external_source_require_custom_adapter(text);
DROP FUNCTION football.external_source_lock(text, boolean);
DROP FUNCTION football.official_source_record_catalog(text);
DROP FUNCTION football.rivalry_admin_decide_binding(text, text, text, text, text);
DROP FUNCTION football.rivalry_admin_record_change(text, text, text, text, jsonb);
DROP FUNCTION football.rivalry_admin_review(text, text, text);
DROP FUNCTION football.rivalry_admin_update_fields(text, text, text, text[], text[], text, text, boolean, text, text);
DROP FUNCTION football.rivalry_admin_add_references(text, jsonb);
DROP FUNCTION football.rivalry_admin_lock(text);
DROP FUNCTION football.official_source_admin_edit_scope(text, text, text, text, text, text, text, text, text, text, text, text, text[], text[], text, jsonb, jsonb, boolean, text, text, text);
DROP FUNCTION football.official_source_admin_edit_publisher(text, text, text, text, text, text, text, text[]);
DROP FUNCTION football.official_source_admin_set_status(text, text, text, text, text);
DROP FUNCTION football.official_source_admin_set_timezone(text, text, text, jsonb);
DROP FUNCTION football.official_source_admin_schedule_scope(text, text, text, integer, text, text);
DROP FUNCTION football.official_source_admin_map_scope(text, text, text, text, text, text, text[], text, text, jsonb, boolean);
DROP FUNCTION football.official_source_admin_propose_scope(text, text, text, text, text, text[], text, text, text, text, text, text, text, text);
DROP FUNCTION football.official_source_admin_add_publisher_evidence(text, text[]);
DROP FUNCTION football.official_source_admin_create_publisher(text, text, text, text, text, text, text[], text);
DROP FUNCTION football.official_source_admin_record_event(text, text, text, text, text, text, text, jsonb);
DROP FUNCTION football.official_source_admin_lock_scope(text, text);
