-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Replaces football.model_input_fenced_history with the same query and one MATERIALIZED keyword, which fixes the order its steps run in. The rows returned, privileges, writes, constraints and triggers are unchanged."}
-- +goose Up

-- The provider level is the same for every decision in one scope, so it is read
-- once per scope. Without MATERIALIZED the planner moved that read after the join
-- and repeated it for every decision: 284,437 calls for 7 scopes on 12 December
-- 2026, 33 of the 39 seconds each whole-history read took.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.model_input_fenced_history(knowledge_time timestamptz, decision_ids uuid[])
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
    ), levels AS MATERIALIZED (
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

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.model_input_fenced_history(knowledge_time timestamptz, decision_ids uuid[])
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
