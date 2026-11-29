-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds the append-only typed count-statistics observation table and its owner-defined publication routines (V3 R09_STATS). No existing table, view, trigger or function changes, nothing is backfilled, and the previous build never reads or writes the new objects."}
-- +goose Up
-- V3 R09_STATS: typed full-match count statistics (corners, cards) and the referee,
-- one row per provider, fixture, metric, period and provider definition.
--
-- * Evidence, not a decision: each row keeps the provider's own definition and
--   original fields, and its lineage to the registered source bytes (R04): a
--   source resource (retained archives) or a stored resource observation (live
--   providers). Reconciliation across providers is a separate decision.
-- * fixture_id is the canonical match (football.matches), the identity of
--   qualified history, because most historical matches have no product fixture.
-- * known_at is never supplied by the caller: the routine takes it from the
--   lineage (when MatchForge acquired the bytes), so no availability time is
--   manufactured from a match date.
-- * A missing statistic has no row. Zero is a value; absence is never zero.
-- * capture_state separates a final count from an in-play capture: a provisional
--   count is never compared or accepted as a final one.
-- * Rows are append-only and idempotent by a semantic hash that excludes the
--   carrying revision, so republishing the same facts from the same or a later
--   download writes nothing, and the first availability time is kept.
CREATE TABLE football.fixture_statistic_observations (
    observation_id uuid PRIMARY KEY DEFAULT uuidv7(),
    semantic_sha256 football.sha256_hex NOT NULL UNIQUE,
    fixture_id uuid NOT NULL REFERENCES football.matches (id),
    provider_code text NOT NULL CHECK (provider_code <> ''),
    provider_match_id text NOT NULL CHECK (provider_match_id <> ''),
    metric text NOT NULL CHECK (metric IN (
        'corners', 'yellow_cards', 'red_cards', 'second_yellow_red_cards',
        'straight_red_cards', 'referee')),
    period text NOT NULL CHECK (period IN ('FULL_MATCH', 'REGULATION_90', 'FIRST_HALF')),
    -- FINAL: captured after the provider itself reported the match finished (or a
    -- post-match publication such as an archive); PROVISIONAL: captured in play.
    capture_state text NOT NULL CHECK (capture_state IN ('FINAL', 'PROVISIONAL')),
    definition text NOT NULL CHECK (definition <> ''),
    home_value smallint CHECK (home_value BETWEEN 0 AND 99),
    away_value smallint CHECK (away_value BETWEEN 0 AND 99),
    text_value text CHECK (text_value <> ''),
    original jsonb NOT NULL CHECK (jsonb_typeof(original) = 'object'),
    source_snapshot_id uuid NOT NULL REFERENCES football.source_snapshots (id),
    source_resource_id uuid REFERENCES football.source_resources (id),
    resource_observation_id uuid
        REFERENCES football.product_provider_resource_observations (resource_observation_id),
    known_at timestamptz NOT NULL,
    parser_version text NOT NULL CHECK (parser_version <> ''),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((metric = 'referee') = (text_value IS NOT NULL)),
    CHECK (metric = 'referee' OR (home_value IS NOT NULL AND away_value IS NOT NULL)),
    CHECK (metric <> 'referee' OR (home_value IS NULL AND away_value IS NULL)),
    CHECK ((source_resource_id IS NULL) <> (resource_observation_id IS NULL))
);

CREATE INDEX fixture_statistic_observations_fixture_idx
    ON football.fixture_statistic_observations (fixture_id, metric, known_at);
CREATE INDEX fixture_statistic_observations_provider_idx
    ON football.fixture_statistic_observations (provider_code, metric, known_at);

CREATE TRIGGER fixture_statistic_observations_append_only
    BEFORE UPDATE OR DELETE ON football.fixture_statistic_observations
    FOR EACH ROW EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER fixture_statistic_observations_no_truncate
    BEFORE TRUNCATE ON football.fixture_statistic_observations
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- +goose StatementBegin
-- Supplied rows joined to their registered lineage; known_at comes from the lineage.
CREATE FUNCTION football.fixture_statistic_lineage(p_rows jsonb)
RETURNS TABLE (
    fixture_id uuid, provider_code text, provider_match_id text, metric text, period text,
    capture_state text, definition text, home_value smallint, away_value smallint, text_value text,
    original jsonb, source_snapshot_id uuid, source_resource_id uuid,
    resource_observation_id uuid, parser_version text, known_at timestamptz
) LANGUAGE sql STABLE SET search_path = pg_catalog, football AS $$
    SELECT r.fixture_id, r.provider_code, r.provider_match_id, r.metric, r.period,
           r.capture_state, r.definition, r.home_value, r.away_value, r.text_value, r.original,
           r.source_snapshot_id, r.source_resource_id, r.resource_observation_id,
           r.parser_version, coalesce(sr.acquired_at, ro.known_at)
    FROM jsonb_to_recordset(p_rows) AS r(
        fixture_id uuid, provider_code text, provider_match_id text, metric text,
        period text, capture_state text, definition text, home_value smallint, away_value smallint,
        text_value text, original jsonb, source_snapshot_id uuid, source_resource_id uuid,
        resource_observation_id uuid, parser_version text)
    JOIN football.source_snapshots s ON s.id = r.source_snapshot_id
    JOIN football.providers p ON p.id = s.provider_id AND p.code = r.provider_code
    LEFT JOIN football.source_resources sr
      ON sr.id = r.source_resource_id AND sr.source_snapshot_id = s.id
    LEFT JOIN football.product_provider_resource_observations ro
      ON ro.resource_observation_id = r.resource_observation_id
     AND ro.source_snapshot_id = s.id AND ro.provider_code = r.provider_code
     AND ro.provider_match_id = r.provider_match_id
    WHERE (r.source_resource_id IS NULL OR sr.id IS NOT NULL)
      AND (r.resource_observation_id IS NULL OR ro.resource_observation_id IS NOT NULL)
      AND coalesce(sr.acquired_at, ro.known_at) IS NOT NULL
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- The single publication path. Rows whose lineage does not belong to the named
-- provider are refused as a whole batch (a caller bug, never partial evidence).
CREATE FUNCTION football.publish_fixture_statistic_observations(p_rows jsonb)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    resolved integer;
    written integer;
BEGIN
    IF jsonb_typeof(p_rows) <> 'array' THEN
        RAISE EXCEPTION 'fixture statistic observations must be a JSON array';
    END IF;
    SELECT count(*) INTO resolved
    FROM football.fixture_statistic_lineage(p_rows);
    IF resolved <> jsonb_array_length(p_rows) THEN
        RAISE EXCEPTION 'fixture statistic lineage does not match its provider (% of % rows)',
            resolved, jsonb_array_length(p_rows);
    END IF;
    INSERT INTO football.fixture_statistic_observations (
        semantic_sha256, fixture_id, provider_code, provider_match_id, metric, period,
        capture_state, definition, home_value, away_value, text_value, original, source_snapshot_id,
        source_resource_id, resource_observation_id, known_at, parser_version)
    SELECT encode(sha256(convert_to(concat_ws('|', b.provider_code, b.fixture_id::text,
               b.metric, b.period, b.capture_state, b.definition, coalesce(b.home_value::text, ''),
               coalesce(b.away_value::text, ''), coalesce(b.text_value, '')), 'UTF8')), 'hex'),
           b.fixture_id, b.provider_code, b.provider_match_id, b.metric, b.period,
           b.capture_state, b.definition, b.home_value, b.away_value, b.text_value, b.original,
           b.source_snapshot_id, b.source_resource_id, b.resource_observation_id,
           b.known_at, b.parser_version
    FROM football.fixture_statistic_lineage(p_rows) b
    ORDER BY b.known_at
    ON CONFLICT (semantic_sha256) DO NOTHING;
    GET DIAGNOSTICS written = ROW_COUNT;
    RETURN written;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.publish_fixture_statistic_observations(jsonb) FROM PUBLIC;

-- +goose Down
DROP FUNCTION football.publish_fixture_statistic_observations(jsonb);
DROP FUNCTION football.fixture_statistic_lineage(jsonb);
DROP TABLE football.fixture_statistic_observations;
