-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds an empty append-only science_access_boundaries table and the boundary-checked football.science_qualified_history() routine. No existing table, view or function changes; no runtime calls the routine, so every build keeps working."}
-- +goose Up
-- V3 M15: scientific pre-access isolation. The evaluation role reads no outcome table or
-- view; qualified history reaches it only through this routine, which refuses any cutoff
-- after the latest recorded access boundary. No boundary exists until the separate M10_PRE
-- scientific authorization records one, so until then every call is refused.
CREATE TABLE football.science_access_boundaries (
    boundary_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    label_cutoff timestamptz NOT NULL,
    authorization_reference text NOT NULL CHECK (btrim(authorization_reference) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TRIGGER science_access_boundaries_immutable
BEFORE UPDATE OR DELETE ON football.science_access_boundaries
FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER science_access_boundaries_no_truncate
BEFORE TRUNCATE ON football.science_access_boundaries
FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- +goose StatementBegin
CREATE FUNCTION football.science_qualified_history(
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
REVOKE ALL ON FUNCTION football.science_qualified_history(uuid, uuid, timestamptz, timestamptz)
    FROM PUBLIC;

-- +goose Down
DROP FUNCTION football.science_qualified_history(uuid, uuid, timestamptz, timestamptz);
DROP TABLE football.science_access_boundaries;
