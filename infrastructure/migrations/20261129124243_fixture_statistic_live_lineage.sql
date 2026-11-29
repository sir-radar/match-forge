-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Replaces the body of football.publish_fixture_statistic_observations so an observation projected from a stored resource observation is identified by that resource observation as well as its values. Archive-lineage hashes are unchanged; no table, data or signature changes."}
-- +goose Up
-- V3 R09_STATS fix: a live provider repeats identical captures. Hashed by values
-- alone, a repeated capture conflicted with the first and was never typed, so the
-- projection (which skips resource observations already typed) selected the same
-- oldest captures every run and never advanced. Each stored resource observation
-- is now its own typed observation; archive rows keep their revision-free identity.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.publish_fixture_statistic_observations(p_rows jsonb)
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
               coalesce(b.away_value::text, ''), coalesce(b.text_value, ''),
               -- NULL for archive lineage, which concat_ws skips: those hashes are unchanged.
               b.resource_observation_id::text), 'UTF8')), 'hex'),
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

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.publish_fixture_statistic_observations(p_rows jsonb)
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
