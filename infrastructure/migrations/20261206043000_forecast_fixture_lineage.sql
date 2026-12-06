-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds football.product_fixture_successors (trigger-maintained, backfilled here) and football.product_forecast_lineage so forecasts and external predictions follow every governed duplicate resolution to the served fixture; product_prematch_forecasts, product_performance_forecasts and external_fixture_representative read through it. Views and functions keep their columns (one column appended), so the previous build keeps working."}
-- +goose Up

-- One row per fixture hidden by an active DUPLICATE_RESOLVED chain whose end is a
-- served fixture of the same season and competition root. Forecasts and external
-- predictions bound to the member are read as the successor's; the member's own rows
-- never change.
CREATE TABLE football.product_fixture_successors (
    member_fixture_id uuid PRIMARY KEY REFERENCES football.matches(id),
    successor_fixture_id uuid NOT NULL REFERENCES football.matches(id),
    depth smallint NOT NULL CHECK (depth BETWEEN 1 AND 8),
    resolution_versions text[] NOT NULL,
    refreshed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (member_fixture_id <> successor_fixture_id)
);
CREATE INDEX product_fixture_successors_successor
    ON football.product_fixture_successors (successor_fixture_id);

-- The served end of a fixture's active duplicate-resolution chain, or NULL when the
-- fixture is served itself, the chain ends in a quarantine or leaves the season or
-- competition root.
-- +goose StatementBegin
CREATE FUNCTION football.product_fixture_successor_chain(member_fixture uuid)
RETURNS TABLE (successor_fixture_id uuid, depth integer, resolution_versions text[])
LANGUAGE sql STABLE STRICT AS $$
    WITH RECURSIVE chain(fixture_id, depth, path, versions) AS (
        SELECT member_fixture, 0, ARRAY[member_fixture], ARRAY[]::text[]
        UNION ALL
        SELECT r.representative_fixture_id, c.depth + 1, c.path || r.representative_fixture_id,
               c.versions || r.resolution_version
        FROM chain c
        JOIN football.fixture_identity_resolutions r
          ON r.member_fixture_id = c.fixture_id AND r.active
         AND r.resolution_status = 'DUPLICATE_RESOLVED'
         AND r.representative_fixture_id <> c.fixture_id
        WHERE c.depth < 8 AND NOT r.representative_fixture_id = ANY (c.path)
    )
    SELECT c.fixture_id, c.depth, c.versions
    FROM chain c
    JOIN football.matches member_match ON member_match.id = member_fixture
    JOIN football.matches target_match ON target_match.id = c.fixture_id
    JOIN football.product_fixtures member ON member.fixture_id = member_fixture
    JOIN football.product_fixtures target ON target.fixture_id = c.fixture_id
    WHERE c.depth > 0
      AND member_match.season_id = target_match.season_id
      AND football.product_competition_root(member.competition_id)
          = football.product_competition_root(target.competition_id)
      AND NOT EXISTS (
          SELECT 1 FROM football.fixture_identity_resolutions hidden
          WHERE hidden.member_fixture_id = c.fixture_id AND hidden.active
            AND (hidden.resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                              'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
                 OR (hidden.resolution_status = 'DUPLICATE_RESOLVED'
                     AND hidden.representative_fixture_id <> hidden.member_fixture_id)))
    ORDER BY c.depth DESC
    LIMIT 1
$$;
-- +goose StatementEnd

-- Recompute the successor rows of the given fixtures and of every member whose chain
-- runs through them; NULL recomputes all. Returns the number of rows changed.
-- +goose StatementBegin
CREATE FUNCTION football.refresh_fixture_successors(fixture_ids uuid[])
RETURNS integer LANGUAGE plpgsql AS $$
DECLARE scope uuid[]; changed integer := 0; n integer;
BEGIN
    IF fixture_ids IS NULL THEN
        SELECT coalesce(array_agg(DISTINCT x), '{}') INTO scope FROM (
            SELECT member_fixture_id FROM football.fixture_identity_resolutions
            WHERE active AND resolution_status = 'DUPLICATE_RESOLVED'
              AND representative_fixture_id <> member_fixture_id
            UNION SELECT member_fixture_id FROM football.product_fixture_successors
        ) t(x);
    ELSE
        -- Members upstream of a changed fixture: walk the active edges backwards.
        WITH RECURSIVE upstream(fixture_id, depth) AS (
            SELECT DISTINCT x, 0 FROM unnest(fixture_ids) x
            UNION
            SELECT r.member_fixture_id, u.depth + 1
            FROM upstream u
            JOIN football.fixture_identity_resolutions r
              ON r.representative_fixture_id = u.fixture_id AND r.active
             AND r.resolution_status = 'DUPLICATE_RESOLVED'
             AND r.member_fixture_id <> r.representative_fixture_id
            WHERE u.depth < 8
        )
        SELECT coalesce(array_agg(DISTINCT x), '{}') INTO scope FROM (
            SELECT fixture_id FROM upstream WHERE fixture_id IS NOT NULL
            UNION SELECT member_fixture_id FROM football.product_fixture_successors
                  WHERE successor_fixture_id = ANY (fixture_ids)
        ) t(x);
    END IF;

    WITH wanted AS MATERIALIZED (
        SELECT m.fixture_id, c.successor_fixture_id, c.depth, c.resolution_versions
        FROM unnest(scope) m(fixture_id)
        LEFT JOIN LATERAL football.product_fixture_successor_chain(m.fixture_id) c ON true
    ), removed AS (
        DELETE FROM football.product_fixture_successors s
        USING wanted w
        WHERE s.member_fixture_id = w.fixture_id AND w.successor_fixture_id IS NULL
        RETURNING 1
    ), upserted AS (
        INSERT INTO football.product_fixture_successors
            (member_fixture_id, successor_fixture_id, depth, resolution_versions)
        SELECT fixture_id, successor_fixture_id, depth, resolution_versions
        FROM wanted WHERE successor_fixture_id IS NOT NULL
        ON CONFLICT (member_fixture_id) DO UPDATE
            SET successor_fixture_id = EXCLUDED.successor_fixture_id,
                depth = EXCLUDED.depth,
                resolution_versions = EXCLUDED.resolution_versions,
                refreshed_at = clock_timestamp()
            WHERE (football.product_fixture_successors.successor_fixture_id,
                   football.product_fixture_successors.resolution_versions)
                  IS DISTINCT FROM (EXCLUDED.successor_fixture_id, EXCLUDED.resolution_versions)
        RETURNING 1
    )
    SELECT (SELECT count(*) FROM removed) + (SELECT count(*) FROM upserted) INTO n;
    changed := changed + n;
    RETURN changed;
END
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.refresh_fixture_successors_on_resolution() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE touched uuid[];
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT array_agg(DISTINCT x) INTO touched FROM (
            SELECT member_fixture_id FROM new_rows UNION SELECT representative_fixture_id FROM new_rows
        ) t(x);
    ELSIF TG_OP = 'DELETE' THEN
        SELECT array_agg(DISTINCT x) INTO touched FROM (
            SELECT member_fixture_id FROM old_rows UNION SELECT representative_fixture_id FROM old_rows
        ) t(x);
    ELSE
        SELECT array_agg(DISTINCT x) INTO touched FROM (
            SELECT member_fixture_id FROM new_rows UNION SELECT representative_fixture_id FROM new_rows
            UNION SELECT member_fixture_id FROM old_rows
            UNION SELECT representative_fixture_id FROM old_rows
        ) t(x);
    END IF;
    IF touched IS NOT NULL THEN
        PERFORM football.refresh_fixture_successors(touched);
    END IF;
    RETURN NULL;
END
$$;
-- +goose StatementEnd

CREATE TRIGGER refresh_fixture_successors_insert
    AFTER INSERT ON football.fixture_identity_resolutions
    REFERENCING NEW TABLE AS new_rows
    FOR EACH STATEMENT EXECUTE FUNCTION football.refresh_fixture_successors_on_resolution();
CREATE TRIGGER refresh_fixture_successors_update
    AFTER UPDATE ON football.fixture_identity_resolutions
    REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows
    FOR EACH STATEMENT EXECUTE FUNCTION football.refresh_fixture_successors_on_resolution();
CREATE TRIGGER refresh_fixture_successors_delete
    AFTER DELETE ON football.fixture_identity_resolutions
    REFERENCING OLD TABLE AS old_rows
    FOR EACH STATEMENT EXECUTE FUNCTION football.refresh_fixture_successors_on_resolution();

SELECT football.refresh_fixture_successors(NULL);

-- Every forecast with the fixture it is served under. Each branch filters on an
-- indexed column, so a lookup by fixture stays an index scan.
CREATE VIEW football.product_forecast_lineage AS
SELECT f.forecast_id, f.fixture_id AS origin_fixture_id, f.fixture_id
FROM football.product_forecasts f
WHERE NOT EXISTS (SELECT 1 FROM football.product_fixture_successors s
                  WHERE s.member_fixture_id = f.fixture_id)
UNION ALL
SELECT f.forecast_id, f.fixture_id, s.successor_fixture_id
FROM football.product_fixture_successors s
JOIN football.product_forecasts f ON f.fixture_id = s.member_fixture_id;

-- Pre-match is judged against the served fixture's kickoff: a forecast issued on a
-- copy with a stale kickoff after the real kickoff is not a pre-match forecast.
CREATE OR REPLACE VIEW football.product_prematch_forecasts AS
SELECT forecast.forecast_id, forecast.semantic_sha256, lineage.fixture_id,
       forecast.model_label, forecast.model_algorithm_version, forecast.model_artifact_sha256,
       forecast.created_at, forecast.football_cutoff, forecast.knowledge_cutoff,
       forecast.knowledge_mode, forecast.expected_home_goals, forecast.expected_away_goals,
       forecast.probabilities, forecast.score_matrix, forecast.payload_sha256,
       forecast.publication_mode, forecast.forecast_horizon, forecast.supersedes_forecast_id,
       forecast.predictive_input_snapshot_sha256, forecast.context_snapshot_sha256,
       forecast.revision_reason_codes, forecast.new_information_ids,
       forecast.score_matrix_version, lineage.origin_fixture_id
FROM football.product_forecast_lineage lineage
JOIN football.product_forecasts forecast ON forecast.forecast_id = lineage.forecast_id
JOIN football.product_fixtures fixture ON fixture.fixture_id = lineage.fixture_id
WHERE forecast.created_at < fixture.kickoff_at
  AND forecast.football_cutoff <= forecast.created_at
  AND forecast.knowledge_cutoff <= forecast.created_at;

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_performance_forecasts(
    competition_keys uuid[], horizon_seconds integer DEFAULT 0)
RETURNS TABLE(competition_id uuid, fixture_id uuid, kickoff_at timestamp with time zone,
              home_score smallint, away_score smallint,
              outcome_known_at timestamp with time zone, forecast_id uuid,
              issued_at timestamp with time zone, knowledge_cutoff timestamp with time zone,
              probabilities jsonb, score_matrix jsonb, score_matrix_version text,
              model_algorithm_version text)
LANGUAGE sql STABLE AS $$
    SELECT fixture.competition_id,fixture.fixture_id,fixture.kickoff_at,
           fixture.home_score,fixture.away_score,
           CASE WHEN fixture.updated_at > fixture.kickoff_at THEN fixture.updated_at END,
           forecast.forecast_id,forecast.created_at,forecast.knowledge_cutoff,
           forecast.probabilities,forecast.score_matrix,
           COALESCE(forecast.score_matrix_version,'legacy-compact-index-v1'),
           forecast.model_algorithm_version
    FROM football.product_fixtures fixture
    JOIN LATERAL (
        SELECT f.* FROM football.product_forecast_lineage lineage
        JOIN football.product_forecasts f ON f.forecast_id=lineage.forecast_id
        WHERE lineage.fixture_id=fixture.fixture_id AND f.model_label='MVP_FORECAST'
          AND f.created_at < fixture.kickoff_at
          AND f.created_at <= fixture.kickoff_at - make_interval(secs=>horizon_seconds)
          AND f.football_cutoff <= f.created_at AND f.knowledge_cutoff <= f.created_at
          AND f.football_cutoff < fixture.kickoff_at AND f.knowledge_cutoff < fixture.kickoff_at
        ORDER BY f.created_at DESC,f.forecast_id DESC LIMIT 1
    ) forecast ON true
    WHERE fixture.competition_id=ANY(competition_keys)
      AND horizon_seconds >= 0
      AND fixture.status='FINISHED' AND fixture.result_score_basis='REGULATION_90'
      AND fixture.identity_status='VERIFIED'
      -- Served fixtures only: a representative keeps its own (self) resolution row.
      AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions resolution
                      WHERE resolution.member_fixture_id=fixture.fixture_id AND resolution.active
                        AND (resolution.resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                                              'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
                             OR (resolution.resolution_status='DUPLICATE_RESOLVED'
                                 AND resolution.representative_fixture_id
                                     <>resolution.member_fixture_id)))
$$;
-- +goose StatementEnd

-- External predictions follow the same governed chain to a verified served fixture,
-- whatever kickoff the absorbed copy carried (reschedules included).
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_fixture_representative(member_fixture uuid)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
    SELECT s.successor_fixture_id
    FROM football.product_fixture_successors s
    JOIN football.product_fixtures target ON target.fixture_id=s.successor_fixture_id
    WHERE s.member_fixture_id=member_fixture AND target.identity_status='VERIFIED'
$$;
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_fixture_representative(member_fixture uuid)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
    SELECT r.representative_fixture_id
    FROM football.fixture_identity_resolutions r
    JOIN football.product_effective_fixtures member ON member.fixture_id=r.member_fixture_id
    JOIN football.product_effective_fixtures target ON target.fixture_id=r.representative_fixture_id
    JOIN football.matches member_match ON member_match.id=member.fixture_id
    JOIN football.matches target_match ON target_match.id=target.fixture_id
    WHERE r.member_fixture_id=member_fixture AND r.active
      AND r.resolution_status='DUPLICATE_RESOLVED'
      AND r.created_at<=statement_timestamp()
      AND target.identity_status='VERIFIED'
      AND member.kickoff_at=target.kickoff_at
      AND member_match.season_id=target_match.season_id
      AND football.product_competition_root(member.competition_id)
          =football.product_competition_root(target.competition_id)
      AND ((member.home_team_id,member.away_team_id)=(target.home_team_id,target.away_team_id)
           OR r.resolution_version IN ('ProductFixtureSameEventV1',
                                       'ProductFixtureSameEventV2','ProductFixtureSameEventV3'))
      AND NOT EXISTS (
          SELECT 1 FROM football.fixture_identity_resolutions other
          WHERE other.member_fixture_id=target.fixture_id AND other.active
            AND (other.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                 OR other.representative_fixture_id<>other.member_fixture_id)
      )
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_performance_forecasts(
    competition_keys uuid[], horizon_seconds integer DEFAULT 0)
RETURNS TABLE(competition_id uuid, fixture_id uuid, kickoff_at timestamp with time zone,
              home_score smallint, away_score smallint,
              outcome_known_at timestamp with time zone, forecast_id uuid,
              issued_at timestamp with time zone, knowledge_cutoff timestamp with time zone,
              probabilities jsonb, score_matrix jsonb, score_matrix_version text,
              model_algorithm_version text)
LANGUAGE sql STABLE AS $$
    SELECT fixture.competition_id,fixture.fixture_id,fixture.kickoff_at,
           fixture.home_score,fixture.away_score,
           CASE WHEN fixture.updated_at > fixture.kickoff_at THEN fixture.updated_at END,
           forecast.forecast_id,forecast.created_at,forecast.knowledge_cutoff,
           forecast.probabilities,forecast.score_matrix,
           COALESCE(forecast.score_matrix_version,'legacy-compact-index-v1'),
           forecast.model_algorithm_version
    FROM football.product_fixtures fixture
    JOIN LATERAL (
        SELECT f.* FROM football.product_forecasts f
        WHERE f.fixture_id=fixture.fixture_id AND f.model_label='MVP_FORECAST'
          AND f.created_at < fixture.kickoff_at
          AND f.created_at <= fixture.kickoff_at - make_interval(secs=>horizon_seconds)
          AND f.football_cutoff <= f.created_at AND f.knowledge_cutoff <= f.created_at
          AND f.football_cutoff < fixture.kickoff_at AND f.knowledge_cutoff < fixture.kickoff_at
        ORDER BY f.created_at DESC,f.forecast_id DESC LIMIT 1
    ) forecast ON true
    WHERE fixture.competition_id=ANY(competition_keys)
      AND horizon_seconds >= 0
      AND fixture.status='FINISHED' AND fixture.result_score_basis='REGULATION_90'
      AND fixture.identity_status='VERIFIED'
      AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions resolution
                      WHERE resolution.member_fixture_id=fixture.fixture_id AND resolution.active)
$$;
-- +goose StatementEnd
DROP VIEW football.product_prematch_forecasts;
CREATE VIEW football.product_prematch_forecasts AS
SELECT forecast.forecast_id, forecast.semantic_sha256, forecast.fixture_id,
       forecast.model_label, forecast.model_algorithm_version, forecast.model_artifact_sha256,
       forecast.created_at, forecast.football_cutoff, forecast.knowledge_cutoff,
       forecast.knowledge_mode, forecast.expected_home_goals, forecast.expected_away_goals,
       forecast.probabilities, forecast.score_matrix, forecast.payload_sha256,
       forecast.publication_mode, forecast.forecast_horizon, forecast.supersedes_forecast_id,
       forecast.predictive_input_snapshot_sha256, forecast.context_snapshot_sha256,
       forecast.revision_reason_codes, forecast.new_information_ids,
       forecast.score_matrix_version
FROM football.product_forecasts forecast
JOIN football.product_fixtures fixture ON fixture.fixture_id = forecast.fixture_id
WHERE forecast.created_at < fixture.kickoff_at
  AND forecast.football_cutoff <= forecast.created_at
  AND forecast.knowledge_cutoff <= forecast.created_at;
DROP VIEW football.product_forecast_lineage;
DROP TRIGGER refresh_fixture_successors_delete ON football.fixture_identity_resolutions;
DROP TRIGGER refresh_fixture_successors_update ON football.fixture_identity_resolutions;
DROP TRIGGER refresh_fixture_successors_insert ON football.fixture_identity_resolutions;
DROP FUNCTION football.refresh_fixture_successors_on_resolution();
DROP FUNCTION football.refresh_fixture_successors(uuid[]);
DROP FUNCTION football.product_fixture_successor_chain(uuid);
DROP TABLE football.product_fixture_successors;
