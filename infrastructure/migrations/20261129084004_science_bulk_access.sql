-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds two boundary-checked SECURITY DEFINER science routines (a qualified match window and bulk point-in-time history). No table, view or existing function changes; only the evaluation role is granted them."}
-- +goose Up
-- V3 M10: the evaluation role reaches qualified facts only through boundary-checked
-- routines. These two serve evaluation at scale, always refusing data after the
-- latest recorded science access boundary (AUTHORIZE_SCIENTIFIC_ACCESS_M10_PRE_V1).
-- +goose StatementBegin
CREATE FUNCTION football.science_boundary_check(football_cutoff timestamptz, knowledge_cutoff timestamptz)
RETURNS void LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    boundary timestamptz;
BEGIN
    SELECT label_cutoff INTO boundary FROM football.science_access_boundaries
    ORDER BY boundary_id DESC LIMIT 1;
    IF boundary IS NULL THEN
        RAISE EXCEPTION 'no scientific access boundary is authorized (M10_PRE)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF football_cutoff > boundary OR knowledge_cutoff > boundary OR football_cutoff > knowledge_cutoff THEN
        RAISE EXCEPTION 'cutoffs must not follow the scientific access boundary %', boundary
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.science_match_window(window_from timestamptz, window_until timestamptz)
RETURNS TABLE (
    fixture_id uuid, competition_id uuid, kickoff_at timestamptz, known_at timestamptz,
    home_team_id uuid, away_team_id uuid, home_goals smallint, away_goals smallint
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    PERFORM football.science_boundary_check(window_until, window_until);
    RETURN QUERY
    SELECT h.fixture_id, h.competition_id, h.kickoff_at, h.known_at, h.home_team_id,
           h.away_team_id, h.home_goals, h.away_goals
    FROM football.product_eligible_history_at(window_until) h
    WHERE h.kickoff_at >= window_from AND h.kickoff_at < window_until
      AND h.known_at <= window_until
    ORDER BY h.kickoff_at, h.fixture_id;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.science_qualified_history_many(
    request_index int[], home_teams uuid[], away_teams uuid[], football_cutoffs timestamptz[],
    knowledge_cutoff timestamptz
) RETURNS TABLE (
    request int, fixture_id uuid, kickoff_at timestamptz, known_at timestamptz,
    home_team_id uuid, away_team_id uuid, home_goals smallint, away_goals smallint,
    competition_id uuid
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    PERFORM football.science_boundary_check(
        (SELECT max(c) FROM unnest(football_cutoffs) c), knowledge_cutoff);
    RETURN QUERY
    WITH requests AS (
        SELECT * FROM unnest(request_index, home_teams, away_teams, football_cutoffs)
            AS r(i, home, away, football)
    ), history AS MATERIALIZED (
        SELECT * FROM football.product_eligible_history_at(knowledge_cutoff) e
        WHERE e.known_at <= knowledge_cutoff
          AND (e.home_team_id = ANY(home_teams || away_teams)
               OR e.away_team_id = ANY(home_teams || away_teams))
    )
    SELECT r.i, h.fixture_id, h.kickoff_at, h.known_at, h.home_team_id, h.away_team_id,
           h.home_goals, h.away_goals, h.competition_id
    FROM requests r JOIN history h
      ON (h.home_team_id IN (r.home, r.away) OR h.away_team_id IN (r.home, r.away))
     AND ((h.source_kickoff_precision = 'EXACT' AND h.kickoff_at < r.football)
          OR (h.source_kickoff_precision = 'DATE_ONLY' AND h.kickoff_at::date < r.football::date))
    ORDER BY r.i, h.kickoff_at, h.fixture_id;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.science_boundary_check(timestamptz, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.science_match_window(timestamptz, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.science_qualified_history_many(int[], uuid[], uuid[], timestamptz[], timestamptz) FROM PUBLIC;

-- +goose Down
DROP FUNCTION football.science_qualified_history_many(int[], uuid[], uuid[], timestamptz[], timestamptz);
DROP FUNCTION football.science_match_window(timestamptz, timestamptz);
DROP FUNCTION football.science_boundary_check(timestamptz, timestamptz);
