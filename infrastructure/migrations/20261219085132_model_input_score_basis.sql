-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds a read-only predicate and filters the three boundary-checked science history routines by it; signatures, grants and the M10_PRE boundary are unchanged. No table, view, trigger or write path changes, so the running build's writes are unaffected; its science reads simply stop returning extra-time, penalty and unverified cup scores."}
-- +goose Up
-- Model inputs are regulation-90 scores. A history fact is admitted at a knowledge time only
-- from what was known then:
--   * the fixture's score basis at that time: the old value of its first basis change
--     journalled after it in product_fixture_effects, else its current basis (the journal
--     starts 2026-11-28; earlier changes are not recoverable);
--   * provider observations and official decisions recorded by then.
-- Extra time or a shootout reported by anything known excludes the fact. Otherwise a
-- regulation-90 basis admits it; with no basis evidence only a league fact is admitted
-- (leagues have no extra time; their basis policy is still open), so unverified cup scores
-- stay out. Facts with no product fixture follow their competition. Only model readers call
-- this: eligibility for result publishing, standings and identity work is unchanged.
-- +goose StatementBegin
CREATE FUNCTION football.history_regulation_score(
    fixture uuid, competition uuid, knowledge timestamptz
) RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT NOT EXISTS (
               SELECT 1 FROM football.product_provider_fixture_observations o
               WHERE o.canonical_fixture_id = fixture AND o.observed_at <= knowledge
                 AND o.result_score_basis IN ('EXTRA_TIME', 'PENALTY_SHOOTOUT'))
       AND CASE basis.at_knowledge
               WHEN 'REGULATION_90' THEN true
               WHEN 'EXTRA_TIME' THEN false
               WHEN 'PENALTY_SHOOTOUT' THEN false
               ELSE EXISTS (
                        SELECT 1 FROM football.product_provider_fixture_observations o
                        WHERE o.canonical_fixture_id = fixture AND o.observed_at <= knowledge
                          AND o.canonical_status = 'FINISHED'
                          AND o.result_score_basis = 'REGULATION_90'
                          AND o.home_score IS NOT NULL AND o.away_score IS NOT NULL)
                    OR EXISTS (
                        SELECT 1 FROM football.official_result_decisions d
                        WHERE d.fixture_id = fixture AND d.decided_at <= knowledge
                          AND d.score_basis = 'REGULATION_90')
                    OR EXISTS (
                        SELECT 1 FROM football.product_competitions c
                        WHERE c.competition_id = competition AND c.competition_type = 'LEAGUE')
           END
    FROM (SELECT CASE WHEN later.effect_id IS NOT NULL THEN later.old_score_basis
                      ELSE (SELECT f.result_score_basis FROM football.product_fixtures f
                            WHERE f.fixture_id = fixture)
                 END AS at_knowledge
          FROM (SELECT 1) one
          LEFT JOIN LATERAL (
              SELECT e.effect_id, e.old_score_basis FROM football.product_fixture_effects e
              WHERE e.fixture_id = fixture AND e.applied_at > knowledge
                AND e.old_score_basis IS DISTINCT FROM e.new_score_basis
              ORDER BY e.applied_at, e.effect_id LIMIT 1) later ON true) basis
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.science_qualified_history(
    home_team uuid, away_team uuid, football_cutoff timestamptz, knowledge_cutoff timestamptz
) RETURNS TABLE (
    fixture_id uuid, kickoff_at timestamptz, known_at timestamptz, home_team_id uuid,
    away_team_id uuid, home_goals smallint, away_goals smallint
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    boundary timestamptz;
BEGIN
    SELECT label_cutoff INTO boundary FROM football.science_access_boundaries
    ORDER BY boundary_id DESC LIMIT 1;
    IF boundary IS NULL THEN
        RAISE EXCEPTION 'no scientific access boundary is authorized (M10_PRE)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF football_cutoff > boundary OR knowledge_cutoff > boundary
       OR football_cutoff > knowledge_cutoff THEN
        RAISE EXCEPTION 'cutoffs must not follow the scientific access boundary %', boundary
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN QUERY
    SELECT h.fixture_id, h.kickoff_at, h.known_at, h.home_team_id, h.away_team_id,
           h.home_goals, h.away_goals
    FROM football.product_eligible_history_at(knowledge_cutoff) h
    WHERE ((h.source_kickoff_precision = 'EXACT' AND h.kickoff_at < football_cutoff)
           OR (h.source_kickoff_precision = 'DATE_ONLY'
               AND h.kickoff_at::date < football_cutoff::date))
      AND (h.home_team_id IN (home_team, away_team) OR h.away_team_id IN (home_team, away_team))
      AND h.known_at <= knowledge_cutoff
      AND football.history_regulation_score(h.fixture_id, h.competition_id, knowledge_cutoff)
    ORDER BY h.kickoff_at, h.fixture_id;
END;
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.science_match_window(window_from timestamptz, window_until timestamptz)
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
      AND football.history_regulation_score(h.fixture_id, h.competition_id, window_until)
    ORDER BY h.kickoff_at, h.fixture_id;
END;
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.science_qualified_history_many(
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
          AND football.history_regulation_score(e.fixture_id, e.competition_id, knowledge_cutoff)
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

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.science_qualified_history(
    home_team uuid, away_team uuid, football_cutoff timestamptz, knowledge_cutoff timestamptz
) RETURNS TABLE (
    fixture_id uuid, kickoff_at timestamptz, known_at timestamptz, home_team_id uuid,
    away_team_id uuid, home_goals smallint, away_goals smallint
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    boundary timestamptz;
BEGIN
    SELECT label_cutoff INTO boundary FROM football.science_access_boundaries
    ORDER BY boundary_id DESC LIMIT 1;
    IF boundary IS NULL THEN
        RAISE EXCEPTION 'no scientific access boundary is authorized (M10_PRE)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF football_cutoff > boundary OR knowledge_cutoff > boundary
       OR football_cutoff > knowledge_cutoff THEN
        RAISE EXCEPTION 'cutoffs must not follow the scientific access boundary %', boundary
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN QUERY
    SELECT h.fixture_id, h.kickoff_at, h.known_at, h.home_team_id, h.away_team_id,
           h.home_goals, h.away_goals
    FROM football.product_eligible_history_at(knowledge_cutoff) h
    WHERE ((h.source_kickoff_precision = 'EXACT' AND h.kickoff_at < football_cutoff)
           OR (h.source_kickoff_precision = 'DATE_ONLY'
               AND h.kickoff_at::date < football_cutoff::date))
      AND (h.home_team_id IN (home_team, away_team) OR h.away_team_id IN (home_team, away_team))
      AND h.known_at <= knowledge_cutoff
    ORDER BY h.kickoff_at, h.fixture_id;
END;
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.science_qualified_history_many(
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
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.science_match_window(window_from timestamptz, window_until timestamptz)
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
DROP FUNCTION football.history_regulation_score(uuid, uuid, timestamptz);
