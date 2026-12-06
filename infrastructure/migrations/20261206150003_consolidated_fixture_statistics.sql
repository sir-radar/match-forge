-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Statistics consolidation for governed duplicate deletion (#883, AUTHORIZE_AUTOMATED_GOVERNED_DUPLICATE_DELETION_V1). Adds football.consolidated_fixture(id), the fixture a record's identity lives on (following deletion tombstones and active DUPLICATE_RESOLVED successors), and lets decide_fixture_statistics() accept, for a fixture, the FINAL observations of the duplicate copies consolidated into it. Observations and decisions stay append-only; a decision cites the copies' observations by ID, so lineage is exact. 8,233 consolidated copies were kept only because their statistics were not on the survivor. No row changes; the previous build only decides fixtures from their own observations, which the new check still accepts."}
-- +goose Up

-- +goose StatementBegin
-- Where a record's identity lives: a deleted copy's tombstone successor, else the
-- successor of an active duplicate resolution, followed through chains (bounded).
CREATE FUNCTION football.consolidated_fixture(p_fixture uuid) RETURNS uuid
LANGUAGE plpgsql STABLE SET search_path = pg_catalog AS $$
DECLARE
    v_current uuid := p_fixture;
    v_next uuid;
BEGIN
    FOR i IN 1..8 LOOP
        SELECT football.live_fixture_id(d.fixture_id) INTO v_next
        FROM football.deleted_fixtures d WHERE d.fixture_id = v_current;
        IF v_next IS NULL THEN
            SELECT s.successor_fixture_id INTO v_next
            FROM football.product_fixture_successors s
            JOIN football.fixture_identity_resolutions r
              ON r.member_fixture_id = s.member_fixture_id AND r.active
             AND r.resolution_status = 'DUPLICATE_RESOLVED'
             AND r.member_fixture_id <> r.representative_fixture_id
            WHERE s.member_fixture_id = v_current;
        END IF;
        IF v_next IS NULL OR v_next = v_current THEN
            RETURN v_current;
        END IF;
        v_current := v_next;
        v_next := NULL;
    END LOOP;
    RETURN v_current;
END;
$$;
-- +goose StatementEnd
GRANT EXECUTE ON FUNCTION football.consolidated_fixture(uuid) TO PUBLIC;

-- +goose StatementBegin
-- The single decision path. Every cited observation must be a FINAL observation of
-- the same metric and period whose record is this fixture or a duplicate copy
-- consolidated into it; known_at is the latest of them; anything else refuses the
-- whole batch.
CREATE OR REPLACE FUNCTION football.decide_fixture_statistics(p_rows jsonb)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    invalid integer;
    written integer;
BEGIN
    IF jsonb_typeof(p_rows) <> 'array' THEN
        RAISE EXCEPTION 'fixture statistic decisions must be a JSON array';
    END IF;
    SELECT count(*) INTO invalid
    FROM jsonb_to_recordset(p_rows) AS r(fixture_id uuid, metric text, period text,
                                         observation_ids uuid[])
    WHERE cardinality(r.observation_ids) IS DISTINCT FROM (
        SELECT count(*) FROM football.fixture_statistic_observations o
        WHERE o.observation_id = ANY(r.observation_ids)
          AND football.consolidated_fixture(o.fixture_id) = r.fixture_id
          AND o.metric = r.metric AND o.period = r.period AND o.capture_state = 'FINAL');
    IF invalid > 0 THEN
        RAISE EXCEPTION 'fixture statistic decision cites % invalid evidence sets', invalid;
    END IF;
    INSERT INTO football.fixture_statistic_decisions (
        semantic_sha256, fixture_id, metric, period, rule_version, disposition,
        home_value, away_value, provider_families, observation_ids, evidence, reason, known_at)
    SELECT encode(sha256(convert_to(concat_ws('|', r.fixture_id::text, r.metric, r.period,
               r.rule_version, r.disposition, coalesce(r.home_value::text, ''),
               coalesce(r.away_value::text, ''),
               array_to_string(ARRAY(SELECT unnest(r.observation_ids)::text ORDER BY 1), ',')),
               'UTF8')), 'hex'),
           r.fixture_id, r.metric, r.period, r.rule_version, r.disposition,
           r.home_value, r.away_value, r.provider_families, r.observation_ids, r.evidence,
           r.reason,
           (SELECT max(o.known_at) FROM football.fixture_statistic_observations o
            WHERE o.observation_id = ANY(r.observation_ids))
    FROM jsonb_to_recordset(p_rows) AS r(fixture_id uuid, metric text, period text,
        rule_version text, disposition text, home_value smallint, away_value smallint,
        provider_families text[], observation_ids uuid[], evidence jsonb, reason text)
    -- An unchanged effective decision is not repeated.
    WHERE NOT EXISTS (
        SELECT 1 FROM (
            SELECT d.semantic_sha256 FROM football.fixture_statistic_decisions d
            WHERE d.fixture_id = r.fixture_id AND d.metric = r.metric AND d.period = r.period
            ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1) latest
        WHERE latest.semantic_sha256 = encode(sha256(convert_to(concat_ws('|',
              r.fixture_id::text, r.metric, r.period, r.rule_version, r.disposition,
              coalesce(r.home_value::text, ''), coalesce(r.away_value::text, ''),
              array_to_string(ARRAY(SELECT unnest(r.observation_ids)::text ORDER BY 1), ',')),
              'UTF8')), 'hex'))
    ON CONFLICT (semantic_sha256) DO NOTHING;
    GET DIAGNOSTICS written = ROW_COUNT;
    RETURN written;
END;
$$;
-- +goose StatementEnd

-- +goose Down

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.decide_fixture_statistics(p_rows jsonb)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    invalid integer;
    written integer;
BEGIN
    IF jsonb_typeof(p_rows) <> 'array' THEN
        RAISE EXCEPTION 'fixture statistic decisions must be a JSON array';
    END IF;
    SELECT count(*) INTO invalid
    FROM jsonb_to_recordset(p_rows) AS r(fixture_id uuid, metric text, period text,
                                         observation_ids uuid[])
    WHERE cardinality(r.observation_ids) IS DISTINCT FROM (
        SELECT count(*) FROM football.fixture_statistic_observations o
        WHERE o.observation_id = ANY(r.observation_ids) AND o.fixture_id = r.fixture_id
          AND o.metric = r.metric AND o.period = r.period AND o.capture_state = 'FINAL');
    IF invalid > 0 THEN
        RAISE EXCEPTION 'fixture statistic decision cites % invalid evidence sets', invalid;
    END IF;
    INSERT INTO football.fixture_statistic_decisions (
        semantic_sha256, fixture_id, metric, period, rule_version, disposition,
        home_value, away_value, provider_families, observation_ids, evidence, reason, known_at)
    SELECT encode(sha256(convert_to(concat_ws('|', r.fixture_id::text, r.metric, r.period,
               r.rule_version, r.disposition, coalesce(r.home_value::text, ''),
               coalesce(r.away_value::text, ''),
               array_to_string(ARRAY(SELECT unnest(r.observation_ids)::text ORDER BY 1), ',')),
               'UTF8')), 'hex'),
           r.fixture_id, r.metric, r.period, r.rule_version, r.disposition,
           r.home_value, r.away_value, r.provider_families, r.observation_ids, r.evidence,
           r.reason,
           (SELECT max(o.known_at) FROM football.fixture_statistic_observations o
            WHERE o.observation_id = ANY(r.observation_ids))
    FROM jsonb_to_recordset(p_rows) AS r(fixture_id uuid, metric text, period text,
        rule_version text, disposition text, home_value smallint, away_value smallint,
        provider_families text[], observation_ids uuid[], evidence jsonb, reason text)
    -- An unchanged effective decision is not repeated.
    WHERE NOT EXISTS (
        SELECT 1 FROM (
            SELECT d.semantic_sha256 FROM football.fixture_statistic_decisions d
            WHERE d.fixture_id = r.fixture_id AND d.metric = r.metric AND d.period = r.period
            ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1) latest
        WHERE latest.semantic_sha256 = encode(sha256(convert_to(concat_ws('|',
              r.fixture_id::text, r.metric, r.period, r.rule_version, r.disposition,
              coalesce(r.home_value::text, ''), coalesce(r.away_value::text, ''),
              array_to_string(ARRAY(SELECT unnest(r.observation_ids)::text ORDER BY 1), ',')),
              'UTF8')), 'hex'))
    ON CONFLICT (semantic_sha256) DO NOTHING;
    GET DIAGNOSTICS written = ROW_COUNT;
    RETURN written;
END;
$$;
-- +goose StatementEnd

DROP FUNCTION football.consolidated_fixture(uuid);
