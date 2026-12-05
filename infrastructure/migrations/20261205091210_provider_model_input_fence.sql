-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Provider model-input level and read fence (docs/architecture/provider-integrity-center.md, PR 7). record_product_history_decisions() now applies each provider's MODEL_INPUT level for the history row's competition, season, revision and data types: NONE makes the row ineligible, CONFIRMED_ONLY keeps it eligible only when an accepted official result or an independent provider with FULL model input reports the same score for the same fixture, and FULL changes nothing. product_eligible_history_at() fences rows whose provider level at the knowledge time is NONE, or CONFIRMED_ONLY while the row's decision predates that level; knowledge times before this migration are unchanged, so earlier forecasts reproduce. Provider TRUST decisions queue bounded history requalification that the scheduled report worker drains; this migration inserts the fence activation row and queues every provider currently below FULL. No existing row changes."}
-- +goose Up

-- Permission as of a time: the PR 4 evaluation restricted to decisions recorded by p_at
-- (NULL is now). The existing evaluate_provider_permission() becomes a wrapper, so both
-- share one implementation.
-- +goose StatementBegin
CREATE FUNCTION football.evaluate_provider_permission_at(
    p_provider text, p_operation text, p_channel text, p_scope jsonb,
    p_candidate jsonb DEFAULT NULL, p_at timestamptz DEFAULT NULL)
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
              AND (p_at IS NULL OR d.decided_at <= p_at)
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
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.evaluate_provider_permission(
    p_provider text, p_operation text, p_channel text, p_scope jsonb,
    p_candidate jsonb DEFAULT NULL)
RETURNS TABLE (level text, reasons jsonb, control_seq bigint)
LANGUAGE sql STABLE SET search_path = pg_catalog, football AS $$
    SELECT * FROM football.evaluate_provider_permission_at(
        p_provider, p_operation, p_channel, p_scope, p_candidate, NULL)
$$;
-- +goose StatementEnd

-- Scope dimensions some TRUST decision of the provider in force at p_at uses: only those
-- are resolved, so a provider with provider-wide decisions is evaluated once.
-- +goose StatementBegin
CREATE FUNCTION football.provider_model_input_dimensions(p_provider text, p_at timestamptz)
RETURNS TABLE (competition boolean, season boolean, revision boolean, country boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    SELECT COALESCE(bool_or(c.scope_kind = 'COMPETITION'), false),
           COALESCE(bool_or(c.scope_kind = 'SEASON'), false),
           COALESCE(bool_or(c.scope_kind = 'SOURCE_REVISION'
                            OR (c.scope_kind = 'PROVIDER' AND c.approved_revision IS NOT NULL)), false),
           COALESCE(bool_or(c.scope_kind = 'COUNTRY'), false)
    FROM (SELECT DISTINCT ON (d.kind, d.channel, d.scope_kind, d.scope_value) d.*
          FROM football.provider_admission_decisions d
          WHERE d.provider_code = p_provider AND (p_at IS NULL OR d.decided_at <= p_at)
          ORDER BY d.kind, d.channel, d.scope_kind, d.scope_value,
                   d.control_seq DESC NULLS LAST, d.decided_at DESC, d.decision_id DESC) c
    WHERE c.kind = 'TRUST'
$$;
-- +goose StatementEnd

-- The MODEL_INPUT level of a history row's scope at p_at (NULL is now). A history row
-- carries RESULT and SCHEDULE, so it is admitted at the lower of the two. limited_since
-- and limiting_seq name the newest decision that limited the level. Fails closed.
-- +goose StatementBegin
CREATE FUNCTION football.provider_model_input_at(
    p_provider text, p_competition uuid, p_season uuid, p_revision text, p_at timestamptz)
RETURNS TABLE (level text, limited_since timestamptz, limiting_seq bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_dims record;
    v_scope jsonb := '{"data_types": ["RESULT", "SCHEDULE"]}';
    v_permission record;
BEGIN
    SELECT * INTO v_dims FROM football.provider_model_input_dimensions(p_provider, p_at);
    IF v_dims.competition OR v_dims.season THEN
        v_scope := v_scope || jsonb_build_object(
            'competition_id', p_competition, 'season_id', p_season);
    END IF;
    IF v_dims.revision THEN
        v_scope := v_scope || jsonb_build_object('source_revision', p_revision);
    END IF;
    IF v_dims.country THEN
        v_scope := v_scope || '{"country": null}';
    END IF;
    SELECT * INTO v_permission FROM football.evaluate_provider_permission_at(
        p_provider, 'MODEL_INPUT', NULL, v_scope, NULL, p_at);
    level := CASE WHEN v_permission.level IN ('FULL', 'CONFIRMED_ONLY')
                  THEN v_permission.level ELSE 'NONE' END;
    SELECT max(d.decided_at), max(d.control_seq) INTO limited_since, limiting_seq
    FROM jsonb_array_elements(v_permission.reasons) r
    JOIN football.provider_admission_decisions d
      ON d.decision_id::text = r->>'decision_id';
    RETURN NEXT;
EXCEPTION WHEN OTHERS THEN
    level := 'NONE';
    limited_since := NULL;
    limiting_seq := NULL;
    RETURN NEXT;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.provider_model_input_full(p_provider text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    SELECT COALESCE((SELECT p.level = 'FULL'
                     FROM football.provider_permission(p_provider, 'MODEL_INPUT') p), false)
$$;
-- +goose StatementEnd

-- CONFIRMED_ONLY (Levels and ceilings): an accepted official result, or an independent
-- provider whose model input is FULL, reports the same score for the same MatchForge
-- fixture, including members the accepted resolution represents by this fixture.
-- +goose StatementBegin
CREATE FUNCTION football.history_result_confirmed(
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

-- The verdict record_product_history_decisions() appends to an eligible row's reason:
-- NULL at FULL (no change), otherwise 'confirmed: ...', 'unconfirmed: ...' or
-- 'excluded: ...' naming the limiting decision, so a new limiting decision always
-- produces a new decision row on requalification.
-- +goose StatementBegin
CREATE FUNCTION football.history_model_input_gate(
    p_provider text, p_fixture uuid, p_competition uuid, p_snapshot uuid,
    p_home smallint, p_away smallint)
RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    v_season uuid;
    v_revision text;
    v_level record;
    v_label text;
BEGIN
    IF EXISTS (SELECT 1 FROM football.provider_admission_current c
               WHERE c.provider_code = p_provider AND c.kind = 'TRUST'
                 AND c.scope_kind = 'PROVIDER')
       AND NOT EXISTS (SELECT 1 FROM football.provider_admission_current c
                       WHERE c.provider_code = p_provider AND c.kind = 'TRUST'
                         AND (COALESCE(c.model_input_level, 'NONE') <> 'FULL'
                              OR c.approved_revision IS NOT NULL)) THEN
        RETURN NULL;  -- FULL in every scope.
    END IF;
    SELECT m.season_id INTO v_season FROM football.matches m WHERE m.id = p_fixture;
    SELECT s.source_revision INTO v_revision
    FROM football.source_snapshots s WHERE s.id = p_snapshot;
    SELECT * INTO v_level FROM football.provider_model_input_at(
        p_provider, p_competition, v_season, v_revision, NULL);
    IF v_level.level = 'FULL' THEN
        RETURN NULL;
    END IF;
    v_label := 'provider model input ' || v_level.level || ' (control_seq '
        || COALESCE(v_level.limiting_seq::text, 'none') || ')';
    IF v_level.level <> 'CONFIRMED_ONLY' THEN
        RETURN 'excluded: ' || v_label;
    ELSIF football.history_result_confirmed(p_provider, p_fixture, p_home, p_away) THEN
        RETURN 'confirmed: ' || v_label;
    END IF;
    RETURN 'unconfirmed: ' || v_label;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.record_product_history_decisions(fixture_keys uuid[])
 RETURNS void
 LANGUAGE plpgsql
AS $function$
BEGIN
    PERFORM football.lock_history_qualification(fixture_keys);
    INSERT INTO football.product_match_history_decisions (
        fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
        home_goals, away_goals, home_xg, away_xg, source_provider_code,
        source_snapshot_id, source_kickoff_precision, eligible, reason, source_known_at)
    SELECT proposed.* FROM (
    SELECT base.fixture_id, base.competition_id, base.home_team_id, base.away_team_id,
           base.kickoff_at, base.home_goals, base.away_goals, base.home_xg, base.away_xg,
           base.source_provider_code, base.source_snapshot_id, base.source_kickoff_precision,
           base.eligible AND (gate.verdict IS NULL OR gate.verdict LIKE 'confirmed:%') AS eligible,
           CASE WHEN gate.verdict IS NULL THEN base.reason
                ELSE base.reason || '; ' || gate.verdict END AS reason,
           base.source_known_at
    FROM (
    SELECT h.fixture_id, h.competition_id,
           football.product_team_merge_at(COALESCE(hm.identity, h.home_team_id), clock_timestamp())
               AS home_team_id,
           football.product_team_merge_at(COALESCE(am.identity, h.away_team_id), clock_timestamp())
               AS away_team_id, h.kickoff_at,
           h.home_goals, h.away_goals, h.home_xg, h.away_xg, h.source_provider_code,
           h.source_snapshot_id, h.source_kickoff_precision,
           s.status = 'validated' AND COALESCE(f.identity_status, 'VERIFIED') = 'VERIFIED'
           AND COALESCE(f.status NOT IN ('AWARDED', 'ABANDONED', 'CANCELLED'), true)
           AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
               WHERE r.member_fixture_id = h.fixture_id AND r.active
                 AND (r.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                      OR r.representative_fixture_id <> h.fixture_id))
           AND (football.official_history_identity_verified(
                    h.fixture_id,h.source_snapshot_id,h.kickoff_at,h.home_goals,h.away_goals)
                OR (EXISTS (SELECT 1 FROM football.competition_provider_mappings m
                     WHERE m.competition_id = h.competition_id AND m.provider_id = s.provider_id
                       AND m.valid_to IS NULL AND m.mapping_confidence = 1
                       AND football.product_mapping_trusted('competition', m.id, m.competition_id))
                    AND COALESCE(hm.trusted, false)
                    AND COALESCE(am.trusted, false)))
           AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id = h.fixture_id AND q.released_at IS NULL) AS eligible,
           CASE WHEN EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id = h.fixture_id AND q.released_at IS NULL)
                THEN 'result quarantine'
                WHEN f.status IN ('AWARDED', 'ABANDONED', 'CANCELLED')
                THEN 'non-played terminal status' ELSE 'ProductIdentityTrustV1' END AS reason, s.acquired_at AS source_known_at
    FROM football.product_team_match_history h
    JOIN football.source_snapshots s ON s.id = h.source_snapshot_id
    LEFT JOIN football.product_fixtures f ON f.fixture_id = h.fixture_id
    LEFT JOIN LATERAL (
        SELECT CASE WHEN count(DISTINCT effective.identity) = 1
                    THEN min(effective.identity::text)::uuid END AS identity,
               count(DISTINCT effective.identity) = 1 AND bool_and(
                   football.product_mapping_trusted('team', mapping.id, effective.identity)) AS trusted
        FROM football.team_provider_mappings mapping
        CROSS JOIN LATERAL (SELECT COALESCE(
            football.product_team_identity_at(mapping.id, clock_timestamp()),
            mapping.team_id) AS identity) effective
        WHERE mapping.team_id = h.home_team_id AND mapping.provider_id = s.provider_id
          AND (mapping.valid_to IS NULL OR EXISTS (
              SELECT 1 FROM football.product_identity_admissions admission
              WHERE admission.entity_type='team' AND admission.mapping_id=mapping.id
                AND admission.corrects_decision_id IS NOT NULL
                AND admission.disposition='CROSSWALK'
                AND admission.reason='REPLACED_NATIVE_MAPPING_CORRECTED'
                AND admission.canonical_id=effective.identity
                AND NOT EXISTS(SELECT 1 FROM football.product_identity_admissions later
                  WHERE later.entity_type='team' AND later.mapping_id=mapping.id
                    AND (later.decided_at,later.decision_id)>
                        (admission.decided_at,admission.decision_id))))
    ) hm ON true
    LEFT JOIN LATERAL (
        SELECT CASE WHEN count(DISTINCT effective.identity) = 1
                    THEN min(effective.identity::text)::uuid END AS identity,
               count(DISTINCT effective.identity) = 1 AND bool_and(
                   football.product_mapping_trusted('team', mapping.id, effective.identity)) AS trusted
        FROM football.team_provider_mappings mapping
        CROSS JOIN LATERAL (SELECT COALESCE(
            football.product_team_identity_at(mapping.id, clock_timestamp()),
            mapping.team_id) AS identity) effective
        WHERE mapping.team_id = h.away_team_id AND mapping.provider_id = s.provider_id
          AND (mapping.valid_to IS NULL OR EXISTS (
              SELECT 1 FROM football.product_identity_admissions admission
              WHERE admission.entity_type='team' AND admission.mapping_id=mapping.id
                AND admission.corrects_decision_id IS NOT NULL
                AND admission.disposition='CROSSWALK'
                AND admission.reason='REPLACED_NATIVE_MAPPING_CORRECTED'
                AND admission.canonical_id=effective.identity
                AND NOT EXISTS(SELECT 1 FROM football.product_identity_admissions later
                  WHERE later.entity_type='team' AND later.mapping_id=mapping.id
                    AND (later.decided_at,later.decision_id)>
                        (admission.decided_at,admission.decision_id))))
    ) am ON true
    WHERE h.fixture_id = ANY(fixture_keys)) base
    -- Model input (PIC PR 7): the provider's MODEL_INPUT level for the row's scope.
    CROSS JOIN LATERAL (SELECT CASE WHEN base.eligible THEN football.history_model_input_gate(
        base.source_provider_code, base.fixture_id, base.competition_id, base.source_snapshot_id,
        base.home_goals, base.away_goals) END AS verdict) gate) proposed
    WHERE NOT EXISTS (
        SELECT 1 FROM (SELECT * FROM football.product_match_history_decisions
                      WHERE fixture_id = proposed.fixture_id
                      ORDER BY decided_at DESC, decision_id DESC LIMIT 1) previous
        WHERE (to_jsonb(previous) - 'decision_id' - 'decided_at') = to_jsonb(proposed)
    ) ORDER BY proposed.fixture_id;
END;
$function$;
-- +goose StatementEnd

-- Read fence (section 2). It applies from this migration on: earlier knowledge times
-- return exactly what they returned before, so recorded forecasts reproduce.
CREATE TABLE football.provider_model_input_fence (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    activated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
INSERT INTO football.provider_model_input_fence DEFAULT VALUES;

-- +goose StatementBegin
CREATE FUNCTION football.provider_model_input_fence_active(knowledge_time timestamptz)
RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, football AS $$
    SELECT COALESCE((SELECT knowledge_time >= f.activated_at
                     FROM football.provider_model_input_fence f), false)
$$;
-- +goose StatementEnd

-- The rows among decision_ids whose provider level at knowledge_time admits them: FULL,
-- or CONFIRMED_ONLY when the row was decided under that level. Levels are evaluated once
-- per provider and the scope dimensions its decisions use.
-- +goose StatementBegin
CREATE FUNCTION football.model_input_fenced_history(knowledge_time timestamptz, decision_ids uuid[])
RETURNS TABLE (
    fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid,
    kickoff_at timestamptz, home_goals smallint, away_goals smallint,
    home_xg double precision, away_xg double precision, source_provider_code text,
    source_snapshot_id uuid, source_kickoff_precision text, known_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
#variable_conflict use_column
BEGIN
    RETURN QUERY
    WITH candidates AS (
        SELECT d.* FROM football.product_match_history_decisions d
        WHERE d.decision_id = ANY(decision_ids)
    ), dimensions AS (
        SELECT p.code, x.competition, x.season, x.revision
        FROM (SELECT DISTINCT c.source_provider_code AS code FROM candidates c) p
        CROSS JOIN LATERAL football.provider_model_input_dimensions(p.code, knowledge_time) x
    ), scoped AS (
        SELECT c.*,
               CASE WHEN x.competition OR x.season THEN c.competition_id END AS scope_competition,
               CASE WHEN x.competition OR x.season THEN
                   (SELECT m.season_id FROM football.matches m WHERE m.id = c.fixture_id) END
                   AS scope_season,
               CASE WHEN x.revision THEN
                   (SELECT s.source_revision FROM football.source_snapshots s
                    WHERE s.id = c.source_snapshot_id) END AS scope_revision
        FROM candidates c JOIN dimensions x ON x.code = c.source_provider_code
    ), levels AS (
        SELECT g.*, l.level, l.limited_since
        FROM (SELECT DISTINCT s.source_provider_code, s.scope_competition, s.scope_season,
                     s.scope_revision FROM scoped s) g
        CROSS JOIN LATERAL football.provider_model_input_at(
            g.source_provider_code, g.scope_competition, g.scope_season, g.scope_revision,
            knowledge_time) l
    )
    SELECT s.fixture_id, s.competition_id, s.home_team_id, s.away_team_id, s.kickoff_at,
           s.home_goals, s.away_goals, s.home_xg, s.away_xg, s.source_provider_code,
           s.source_snapshot_id, s.source_kickoff_precision,
           GREATEST(s.source_known_at, s.decided_at)
    FROM scoped s
    JOIN levels l ON l.source_provider_code = s.source_provider_code
        AND l.scope_competition IS NOT DISTINCT FROM s.scope_competition
        AND l.scope_season IS NOT DISTINCT FROM s.scope_season
        AND l.scope_revision IS NOT DISTINCT FROM s.scope_revision
    WHERE l.level = 'FULL'
       OR (l.level = 'CONFIRMED_ONLY' AND s.decided_at >= l.limited_since);
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_eligible_history_at(knowledge_time timestamptz)
RETURNS TABLE (
    fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid,
    kickoff_at timestamptz, home_goals smallint, away_goals smallint,
    home_xg double precision, away_xg double precision, source_provider_code text,
    source_snapshot_id uuid, source_kickoff_precision text, known_at timestamptz)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
BEGIN
    IF football.provider_model_input_fence_active(knowledge_time) THEN
        RETURN QUERY SELECT * FROM football.model_input_fenced_history(knowledge_time, ARRAY(
            SELECT e.decision_id
            FROM (SELECT DISTINCT ON (d.fixture_id) d.*
                  FROM football.product_match_history_decisions d
                  WHERE d.decided_at <= knowledge_time
                  ORDER BY d.fixture_id, d.decided_at DESC, d.decision_id DESC) e
            WHERE e.eligible AND e.source_known_at <= knowledge_time));
        RETURN;
    END IF;
    RETURN QUERY
    SELECT e.fixture_id, e.competition_id, e.home_team_id, e.away_team_id, e.kickoff_at,
           e.home_goals, e.away_goals, e.home_xg, e.away_xg, e.source_provider_code,
           e.source_snapshot_id, e.source_kickoff_precision,
           GREATEST(e.source_known_at, e.decided_at)
    FROM (SELECT DISTINCT ON (d.fixture_id) d.*
          FROM football.product_match_history_decisions d WHERE d.decided_at <= knowledge_time
          ORDER BY d.fixture_id, d.decided_at DESC, d.decision_id DESC) e
    WHERE e.eligible AND e.source_known_at <= knowledge_time;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_eligible_team_history_at(knowledge_time timestamptz, team_keys uuid[])
RETURNS TABLE (
    fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid,
    kickoff_at timestamptz, home_goals smallint, away_goals smallint,
    home_xg double precision, away_xg double precision, source_provider_code text,
    source_snapshot_id uuid, source_kickoff_precision text, known_at timestamptz)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
BEGIN
    IF football.provider_model_input_fence_active(knowledge_time) THEN
        RETURN QUERY SELECT * FROM football.model_input_fenced_history(knowledge_time, ARRAY(
            SELECT latest.decision_id
    FROM (SELECT DISTINCT d.fixture_id FROM football.product_match_history_decisions d
          WHERE d.decided_at<=knowledge_time
            AND (d.home_team_id=ANY(team_keys) OR d.away_team_id=ANY(team_keys))) candidates
    JOIN LATERAL (
        SELECT d.* FROM football.product_match_history_decisions d
        WHERE d.fixture_id=candidates.fixture_id AND d.decided_at<=knowledge_time
        ORDER BY d.decided_at DESC,d.decision_id DESC LIMIT 1
    ) latest ON true
    WHERE latest.eligible AND latest.source_known_at<=knowledge_time
      AND (latest.home_team_id=ANY(team_keys) OR latest.away_team_id=ANY(team_keys))));
        RETURN;
    END IF;
    RETURN QUERY
    SELECT latest.fixture_id,latest.competition_id,latest.home_team_id,latest.away_team_id,
           latest.kickoff_at,latest.home_goals,latest.away_goals,latest.home_xg,latest.away_xg,
           latest.source_provider_code,latest.source_snapshot_id,latest.source_kickoff_precision,
           GREATEST(latest.source_known_at,latest.decided_at)
    FROM (SELECT DISTINCT d.fixture_id FROM football.product_match_history_decisions d
          WHERE d.decided_at<=knowledge_time
            AND (d.home_team_id=ANY(team_keys) OR d.away_team_id=ANY(team_keys))) candidates
    JOIN LATERAL (
        SELECT d.* FROM football.product_match_history_decisions d
        WHERE d.fixture_id=candidates.fixture_id AND d.decided_at<=knowledge_time
        ORDER BY d.decided_at DESC,d.decision_id DESC LIMIT 1
    ) latest ON true
    WHERE latest.eligible AND latest.source_known_at<=knowledge_time
      AND (latest.home_team_id=ANY(team_keys) OR latest.away_team_id=ANY(team_keys));
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_eligible_fixture_history_at(knowledge_time timestamptz, fixture_keys uuid[])
RETURNS TABLE (
    fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid,
    kickoff_at timestamptz, home_goals smallint, away_goals smallint,
    home_xg double precision, away_xg double precision, source_provider_code text,
    source_snapshot_id uuid, source_kickoff_precision text, known_at timestamptz)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
BEGIN
    IF football.provider_model_input_fence_active(knowledge_time) THEN
        RETURN QUERY SELECT * FROM football.model_input_fenced_history(knowledge_time, ARRAY(
            SELECT latest.decision_id
    FROM (SELECT DISTINCT unnest(fixture_keys) AS fixture_id) candidate
    JOIN LATERAL (
        SELECT d.* FROM football.product_match_history_decisions d
        WHERE d.fixture_id=candidate.fixture_id AND d.decided_at<=knowledge_time
        ORDER BY d.decided_at DESC,d.decision_id DESC LIMIT 1
    ) latest ON true
    WHERE latest.eligible AND latest.source_known_at<=knowledge_time));
        RETURN;
    END IF;
    RETURN QUERY
    SELECT latest.fixture_id,latest.competition_id,latest.home_team_id,latest.away_team_id,
           latest.kickoff_at,latest.home_goals,latest.away_goals,latest.home_xg,latest.away_xg,
           latest.source_provider_code,latest.source_snapshot_id,latest.source_kickoff_precision,
           GREATEST(latest.source_known_at,latest.decided_at)
    FROM (SELECT DISTINCT unnest(fixture_keys) AS fixture_id) candidate
    JOIN LATERAL (
        SELECT d.* FROM football.product_match_history_decisions d
        WHERE d.fixture_id=candidate.fixture_id AND d.decided_at<=knowledge_time
        ORDER BY d.decided_at DESC,d.decision_id DESC LIMIT 1
    ) latest ON true
    WHERE latest.eligible AND latest.source_known_at<=knowledge_time;
END;
$$;
-- +goose StatementEnd

-- Requalification work (section 2, Read fence): each TRUST decision queues its provider's
-- history for re-decision in bounded batches. One open item per provider; a newer
-- decision restarts it.
CREATE TABLE football.provider_history_requalification (
    work_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider_code text NOT NULL CHECK (provider_code <> ''),
    control_seq bigint,
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    cursor_fixture_id uuid,
    processed bigint NOT NULL DEFAULT 0 CHECK (processed >= 0),
    completed_at timestamptz
);
CREATE UNIQUE INDEX provider_history_requalification_open
    ON football.provider_history_requalification (provider_code) WHERE completed_at IS NULL;

-- +goose StatementBegin
CREATE FUNCTION football.queue_provider_history_requalification() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.provider_history_requalification (provider_code, control_seq)
    VALUES (NEW.provider_code, NEW.control_seq)
    ON CONFLICT (provider_code) WHERE completed_at IS NULL
    DO UPDATE SET control_seq = EXCLUDED.control_seq, cursor_fixture_id = NULL,
                  requested_at = clock_timestamp();
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.queue_provider_history_requalification() FROM PUBLIC;
CREATE TRIGGER provider_admission_decisions_requalify_history AFTER INSERT
    ON football.provider_admission_decisions FOR EACH ROW WHEN (NEW.kind = 'TRUST')
    EXECUTE FUNCTION football.queue_provider_history_requalification();

-- Providers below FULL today: their eligible history is fenced until requalified.
INSERT INTO football.provider_history_requalification (provider_code, control_seq)
SELECT p.code, p.control_seq FROM football.providers p
WHERE EXISTS (SELECT 1 FROM football.provider_admission_current c
              WHERE c.provider_code = p.code AND c.kind = 'TRUST'
                AND (COALESCE(c.model_input_level, 'NONE') <> 'FULL'
                     OR c.approved_revision IS NOT NULL))
  AND EXISTS (SELECT 1 FROM football.product_team_match_history h
              WHERE h.source_provider_code = p.code);

REVOKE ALL ON FUNCTION football.provider_model_input_dimensions(text, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.provider_model_input_at(text, uuid, uuid, text, timestamptz)
    FROM PUBLIC;
REVOKE ALL ON FUNCTION football.provider_model_input_full(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.history_result_confirmed(text, uuid, smallint, smallint)
    FROM PUBLIC;
REVOKE ALL ON FUNCTION football.history_model_input_gate(text, uuid, uuid, uuid, smallint, smallint)
    FROM PUBLIC;
REVOKE ALL ON FUNCTION football.model_input_fenced_history(timestamptz, uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION football.model_input_fenced_history(timestamptz, uuid[]),
    football.provider_model_input_dimensions(text, timestamptz),
    football.provider_model_input_at(text, uuid, uuid, text, timestamptz),
    football.history_model_input_gate(text, uuid, uuid, uuid, smallint, smallint)
    TO PUBLIC;

-- +goose Down
DROP TRIGGER provider_admission_decisions_requalify_history
    ON football.provider_admission_decisions;
DROP FUNCTION football.queue_provider_history_requalification();
DROP TABLE football.provider_history_requalification;
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_eligible_history_at(knowledge_time timestamp with time zone)
 RETURNS TABLE(fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid, kickoff_at timestamp with time zone, home_goals smallint, away_goals smallint, home_xg double precision, away_xg double precision, source_provider_code text, source_snapshot_id uuid, source_kickoff_precision text, known_at timestamp with time zone)
 LANGUAGE sql
 STABLE
AS $function$
    SELECT e.fixture_id, e.competition_id, e.home_team_id, e.away_team_id, e.kickoff_at,
           e.home_goals, e.away_goals, e.home_xg, e.away_xg, e.source_provider_code,
           e.source_snapshot_id, e.source_kickoff_precision,
           GREATEST(e.source_known_at, e.decided_at)
    FROM (SELECT DISTINCT ON (d.fixture_id) d.*
          FROM football.product_match_history_decisions d WHERE d.decided_at <= knowledge_time
          ORDER BY d.fixture_id, d.decided_at DESC, d.decision_id DESC) e
    WHERE e.eligible AND e.source_known_at <= knowledge_time
$function$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_eligible_team_history_at(knowledge_time timestamp with time zone, team_keys uuid[])
 RETURNS TABLE(fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid, kickoff_at timestamptz, home_goals smallint, away_goals smallint, home_xg double precision, away_xg double precision, source_provider_code text, source_snapshot_id uuid, source_kickoff_precision text, known_at timestamptz)
 LANGUAGE sql
 STABLE
AS $function$
    SELECT latest.fixture_id,latest.competition_id,latest.home_team_id,latest.away_team_id,
           latest.kickoff_at,latest.home_goals,latest.away_goals,latest.home_xg,latest.away_xg,
           latest.source_provider_code,latest.source_snapshot_id,latest.source_kickoff_precision,
           GREATEST(latest.source_known_at,latest.decided_at)
    FROM (SELECT DISTINCT d.fixture_id FROM football.product_match_history_decisions d
          WHERE d.decided_at<=knowledge_time
            AND (d.home_team_id=ANY(team_keys) OR d.away_team_id=ANY(team_keys))) candidates
    JOIN LATERAL (
        SELECT d.* FROM football.product_match_history_decisions d
        WHERE d.fixture_id=candidates.fixture_id AND d.decided_at<=knowledge_time
        ORDER BY d.decided_at DESC,d.decision_id DESC LIMIT 1
    ) latest ON true
    WHERE latest.eligible AND latest.source_known_at<=knowledge_time
      AND (latest.home_team_id=ANY(team_keys) OR latest.away_team_id=ANY(team_keys))
$function$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_eligible_fixture_history_at(knowledge_time timestamp with time zone, fixture_keys uuid[])
 RETURNS TABLE(fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid, kickoff_at timestamptz, home_goals smallint, away_goals smallint, home_xg double precision, away_xg double precision, source_provider_code text, source_snapshot_id uuid, source_kickoff_precision text, known_at timestamptz)
 LANGUAGE sql
 STABLE
AS $function$
    SELECT latest.fixture_id,latest.competition_id,latest.home_team_id,latest.away_team_id,
           latest.kickoff_at,latest.home_goals,latest.away_goals,latest.home_xg,latest.away_xg,
           latest.source_provider_code,latest.source_snapshot_id,latest.source_kickoff_precision,
           GREATEST(latest.source_known_at,latest.decided_at)
    FROM (SELECT DISTINCT unnest(fixture_keys) AS fixture_id) candidate
    JOIN LATERAL (
        SELECT d.* FROM football.product_match_history_decisions d
        WHERE d.fixture_id=candidate.fixture_id AND d.decided_at<=knowledge_time
        ORDER BY d.decided_at DESC,d.decision_id DESC LIMIT 1
    ) latest ON true
    WHERE latest.eligible AND latest.source_known_at<=knowledge_time
$function$;
-- +goose StatementEnd
DROP FUNCTION football.model_input_fenced_history(timestamptz, uuid[]);
DROP FUNCTION football.provider_model_input_fence_active(timestamptz);
DROP TABLE football.provider_model_input_fence;
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.record_product_history_decisions(fixture_keys uuid[])
 RETURNS void
 LANGUAGE plpgsql
AS $function$
BEGIN
    PERFORM football.lock_history_qualification(fixture_keys);
    INSERT INTO football.product_match_history_decisions (
        fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
        home_goals, away_goals, home_xg, away_xg, source_provider_code,
        source_snapshot_id, source_kickoff_precision, eligible, reason, source_known_at)
    SELECT proposed.* FROM (
    SELECT h.fixture_id, h.competition_id,
           football.product_team_merge_at(COALESCE(hm.identity, h.home_team_id), clock_timestamp())
               AS home_team_id,
           football.product_team_merge_at(COALESCE(am.identity, h.away_team_id), clock_timestamp())
               AS away_team_id, h.kickoff_at,
           h.home_goals, h.away_goals, h.home_xg, h.away_xg, h.source_provider_code,
           h.source_snapshot_id, h.source_kickoff_precision,
           s.status = 'validated' AND COALESCE(f.identity_status, 'VERIFIED') = 'VERIFIED'
           AND COALESCE(f.status NOT IN ('AWARDED', 'ABANDONED', 'CANCELLED'), true)
           AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
               WHERE r.member_fixture_id = h.fixture_id AND r.active
                 AND (r.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                      OR r.representative_fixture_id <> h.fixture_id))
           AND (football.official_history_identity_verified(
                    h.fixture_id,h.source_snapshot_id,h.kickoff_at,h.home_goals,h.away_goals)
                OR (EXISTS (SELECT 1 FROM football.competition_provider_mappings m
                     WHERE m.competition_id = h.competition_id AND m.provider_id = s.provider_id
                       AND m.valid_to IS NULL AND m.mapping_confidence = 1
                       AND football.product_mapping_trusted('competition', m.id, m.competition_id))
                    AND COALESCE(hm.trusted, false)
                    AND COALESCE(am.trusted, false)))
           AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id = h.fixture_id AND q.released_at IS NULL) AS eligible,
           CASE WHEN EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id = h.fixture_id AND q.released_at IS NULL)
                THEN 'result quarantine'
                WHEN f.status IN ('AWARDED', 'ABANDONED', 'CANCELLED')
                THEN 'non-played terminal status' ELSE 'ProductIdentityTrustV1' END AS reason, s.acquired_at AS source_known_at
    FROM football.product_team_match_history h
    JOIN football.source_snapshots s ON s.id = h.source_snapshot_id
    LEFT JOIN football.product_fixtures f ON f.fixture_id = h.fixture_id
    LEFT JOIN LATERAL (
        SELECT CASE WHEN count(DISTINCT effective.identity) = 1
                    THEN min(effective.identity::text)::uuid END AS identity,
               count(DISTINCT effective.identity) = 1 AND bool_and(
                   football.product_mapping_trusted('team', mapping.id, effective.identity)) AS trusted
        FROM football.team_provider_mappings mapping
        CROSS JOIN LATERAL (SELECT COALESCE(
            football.product_team_identity_at(mapping.id, clock_timestamp()),
            mapping.team_id) AS identity) effective
        WHERE mapping.team_id = h.home_team_id AND mapping.provider_id = s.provider_id
          AND (mapping.valid_to IS NULL OR EXISTS (
              SELECT 1 FROM football.product_identity_admissions admission
              WHERE admission.entity_type='team' AND admission.mapping_id=mapping.id
                AND admission.corrects_decision_id IS NOT NULL
                AND admission.disposition='CROSSWALK'
                AND admission.reason='REPLACED_NATIVE_MAPPING_CORRECTED'
                AND admission.canonical_id=effective.identity
                AND NOT EXISTS(SELECT 1 FROM football.product_identity_admissions later
                  WHERE later.entity_type='team' AND later.mapping_id=mapping.id
                    AND (later.decided_at,later.decision_id)>
                        (admission.decided_at,admission.decision_id))))
    ) hm ON true
    LEFT JOIN LATERAL (
        SELECT CASE WHEN count(DISTINCT effective.identity) = 1
                    THEN min(effective.identity::text)::uuid END AS identity,
               count(DISTINCT effective.identity) = 1 AND bool_and(
                   football.product_mapping_trusted('team', mapping.id, effective.identity)) AS trusted
        FROM football.team_provider_mappings mapping
        CROSS JOIN LATERAL (SELECT COALESCE(
            football.product_team_identity_at(mapping.id, clock_timestamp()),
            mapping.team_id) AS identity) effective
        WHERE mapping.team_id = h.away_team_id AND mapping.provider_id = s.provider_id
          AND (mapping.valid_to IS NULL OR EXISTS (
              SELECT 1 FROM football.product_identity_admissions admission
              WHERE admission.entity_type='team' AND admission.mapping_id=mapping.id
                AND admission.corrects_decision_id IS NOT NULL
                AND admission.disposition='CROSSWALK'
                AND admission.reason='REPLACED_NATIVE_MAPPING_CORRECTED'
                AND admission.canonical_id=effective.identity
                AND NOT EXISTS(SELECT 1 FROM football.product_identity_admissions later
                  WHERE later.entity_type='team' AND later.mapping_id=mapping.id
                    AND (later.decided_at,later.decision_id)>
                        (admission.decided_at,admission.decision_id))))
    ) am ON true
    WHERE h.fixture_id = ANY(fixture_keys)) proposed
    WHERE NOT EXISTS (
        SELECT 1 FROM (SELECT * FROM football.product_match_history_decisions
                      WHERE fixture_id = proposed.fixture_id
                      ORDER BY decided_at DESC, decision_id DESC LIMIT 1) previous
        WHERE (to_jsonb(previous) - 'decision_id' - 'decided_at') = to_jsonb(proposed)
    ) ORDER BY proposed.fixture_id;
END;
$function$;
-- +goose StatementEnd
DROP FUNCTION football.history_model_input_gate(text, uuid, uuid, uuid, smallint, smallint);
DROP FUNCTION football.history_result_confirmed(text, uuid, smallint, smallint);
DROP FUNCTION football.provider_model_input_full(text);
DROP FUNCTION football.provider_model_input_at(text, uuid, uuid, text, timestamptz);
DROP FUNCTION football.provider_model_input_dimensions(text, timestamptz);
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.evaluate_provider_permission(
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
-- +goose StatementEnd
DROP FUNCTION football.evaluate_provider_permission_at(text, text, text, jsonb, jsonb, timestamptz);
