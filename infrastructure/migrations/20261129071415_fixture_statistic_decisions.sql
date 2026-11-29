-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds the append-only cross-provider count-statistics decision table, its owner-defined decision routine and a point-in-time reader (V3 R09_STATS). No existing table, view, trigger or function changes, nothing is backfilled, and the previous build never reads or writes the new objects."}
-- +goose Up
-- V3 R09_STATS: one reconciliation decision per fixture, metric and period over
-- typed FINAL observations (football.fixture_statistic_observations).
--
-- * ACCEPTED: at least two independent provider families report the same value
--   under comparable definitions.
-- * SINGLE_SOURCE: one family only; the value stands but is not corroborated.
-- * DISPUTED: independent families disagree; no value is chosen, nothing is
--   averaged, and the facts are excluded from affected scientific datasets.
-- * NOT_COMPARABLE: the observations cover different scopes (extra time played,
--   so full-match and regulation counts cannot be told apart); no value.
-- Each decision cites every FINAL observation it considered (superseded captures
-- flagged in evidence) with the provider originals, and a known_at that is the
-- latest availability of that evidence. Decisions are
-- append-only; the latest decision for a key is effective. Re-deciding the same
-- evidence writes nothing.
CREATE TABLE football.fixture_statistic_decisions (
    decision_id uuid PRIMARY KEY DEFAULT uuidv7(),
    semantic_sha256 football.sha256_hex NOT NULL UNIQUE,
    fixture_id uuid NOT NULL REFERENCES football.matches (id),
    metric text NOT NULL CHECK (metric IN (
        'corners', 'yellow_cards', 'red_cards', 'second_yellow_red_cards',
        'straight_red_cards')),
    period text NOT NULL CHECK (period IN ('FULL_MATCH', 'REGULATION_90', 'FIRST_HALF')),
    rule_version text NOT NULL CHECK (rule_version <> ''),
    disposition text NOT NULL CHECK (disposition IN (
        'ACCEPTED', 'SINGLE_SOURCE', 'DISPUTED', 'NOT_COMPARABLE')),
    home_value smallint CHECK (home_value BETWEEN 0 AND 99),
    away_value smallint CHECK (away_value BETWEEN 0 AND 99),
    provider_families text[] NOT NULL CHECK (cardinality(provider_families) > 0),
    observation_ids uuid[] NOT NULL CHECK (cardinality(observation_ids) > 0),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'array'),
    reason text NOT NULL CHECK (reason <> ''),
    known_at timestamptz NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((disposition IN ('ACCEPTED', 'SINGLE_SOURCE'))
           = (home_value IS NOT NULL AND away_value IS NOT NULL)),
    CHECK (home_value IS NULL = (away_value IS NULL)),
    CHECK (disposition <> 'ACCEPTED' OR cardinality(provider_families) >= 2),
    CHECK (disposition <> 'SINGLE_SOURCE' OR cardinality(provider_families) = 1)
);

CREATE INDEX fixture_statistic_decisions_key_idx
    ON football.fixture_statistic_decisions (fixture_id, metric, period, decided_at DESC, decision_id DESC);
CREATE INDEX fixture_statistic_decisions_disposition_idx
    ON football.fixture_statistic_decisions (metric, disposition, decided_at);

-- Projection skips resource observations that are already typed.
CREATE INDEX fixture_statistic_observations_resource_idx
    ON football.fixture_statistic_observations (resource_observation_id)
    WHERE resource_observation_id IS NOT NULL;

CREATE TRIGGER fixture_statistic_decisions_append_only
    BEFORE UPDATE OR DELETE ON football.fixture_statistic_decisions
    FOR EACH ROW EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER fixture_statistic_decisions_no_truncate
    BEFORE TRUNCATE ON football.fixture_statistic_decisions
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- +goose StatementBegin
-- The single decision path. Every cited observation must be a FINAL observation
-- of the same fixture, metric and period, and known_at is the latest of them;
-- anything else refuses the whole batch.
CREATE FUNCTION football.decide_fixture_statistics(p_rows jsonb)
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
REVOKE ALL ON FUNCTION football.decide_fixture_statistics(jsonb) FROM PUBLIC;

-- +goose StatementBegin
-- Point-in-time reader: the effective decision per fixture, metric and period as it
-- was known at knowledge_time (decided and its evidence available by then).
CREATE FUNCTION football.fixture_statistic_facts_at(knowledge_time timestamptz)
RETURNS TABLE (
    fixture_id uuid, metric text, period text, disposition text, home_value smallint,
    away_value smallint, provider_families text[], rule_version text, known_at timestamptz,
    decided_at timestamptz
) LANGUAGE sql STABLE SET search_path = pg_catalog, football AS $$
    SELECT DISTINCT ON (d.fixture_id, d.metric, d.period)
           d.fixture_id, d.metric, d.period, d.disposition, d.home_value, d.away_value,
           d.provider_families, d.rule_version, d.known_at, d.decided_at
    FROM football.fixture_statistic_decisions d
    WHERE d.decided_at <= knowledge_time AND d.known_at <= knowledge_time
    ORDER BY d.fixture_id, d.metric, d.period, d.decided_at DESC, d.decision_id DESC
$$;
-- +goose StatementEnd

-- +goose Down
DROP INDEX football.fixture_statistic_observations_resource_idx;
DROP FUNCTION football.fixture_statistic_facts_at(timestamptz);
DROP FUNCTION football.decide_fixture_statistics(jsonb);
DROP TABLE football.fixture_statistic_decisions;
