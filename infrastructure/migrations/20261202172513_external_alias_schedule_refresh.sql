-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Existing alias INSERT and UPDATE statements retain their columns and constraints and additionally enqueue earlier observed kickoff dates for verified fixtures with accepted native identity. Applying the migration does not change retained data."}
-- +goose Up
-- +goose StatementBegin
CREATE FUNCTION football.external_context_prior_team_dates(teams uuid[])
RETURNS TABLE(day date) LANGUAGE sql STABLE AS $$
    WITH members AS MATERIALIZED (
        SELECT team_id FROM unnest(teams) AS aliases(team_id)
        UNION
        SELECT member.team_id
        FROM unnest(teams) AS aliases(team_id)
        CROSS JOIN LATERAL unnest(football.product_team_merge_members_at(
            football.product_team_merge_at(aliases.team_id,statement_timestamp()),
            statement_timestamp()
        )) AS member(team_id)
    ),
    fixtures AS MATERIALIZED (
        SELECT f.fixture_id,f.kickoff_at FROM members m
        JOIN football.product_fixtures f ON f.home_team_id=m.team_id
        WHERE f.identity_status='VERIFIED'
        UNION
        SELECT f.fixture_id,f.kickoff_at FROM members m
        JOIN football.product_fixtures f ON f.away_team_id=m.team_id
        WHERE f.identity_status='VERIFIED'
    ),
    days AS (
        SELECT DISTINCT (prior.kickoff_at AT TIME ZONE 'UTC')::date AS day
        FROM fixtures f
        JOIN football.product_provider_fixture_observations prior
          ON prior.canonical_fixture_id=f.fixture_id AND prior.kickoff_at<>f.kickoff_at
        JOIN football.native_identity_states native
          ON native.provider_code=prior.provider_code AND native.provider_match_id=prior.provider_match_id
          AND native.candidate_fixture_id=f.fixture_id AND native.state='ACCEPTED'
        WHERE (prior.kickoff_at AT TIME ZONE 'UTC')::date
            <> (f.kickoff_at AT TIME ZONE 'UTC')::date
    )
    SELECT days.day FROM days
    WHERE EXISTS (
        SELECT 1 FROM football.external_predictions ep
        WHERE ep.prediction_date BETWEEN days.day-2 AND days.day+2
    )
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_names() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE first_day date; last_day date;
BEGIN
    IF TG_TABLE_NAME='product_team_aliases' THEN
        INSERT INTO football.external_context_pending_days (kickoff_day)
        SELECT day FROM football.external_context_prior_team_dates(ARRAY(
            SELECT i.team_id FROM inserted i
            UNION
            SELECT effective.team_id FROM inserted i
            JOIN football.product_effective_team_aliases effective USING (provider_code,provider_team_id)
        ))
        ORDER BY 1 ON CONFLICT DO NOTHING;
        -- One indexed probe per side: an OR across both team columns scanned every fixture
        -- (about 0.3 s) on each alias upsert, including upserts that inserted nothing.
        SELECT min(x.kickoff_at)::date,max(x.kickoff_at)::date INTO first_day,last_day
        FROM (
            SELECT f.kickoff_at FROM inserted i
            JOIN football.product_fixtures f ON f.home_team_id = i.team_id
            UNION ALL
            SELECT f.kickoff_at FROM inserted i
            JOIN football.product_fixtures f ON f.away_team_id = i.team_id
        ) x;
    ELSE
        SELECT min(f.kickoff_at)::date,max(f.kickoff_at)::date INTO first_day,last_day
        FROM football.product_fixtures f JOIN changed_new n USING (competition_id)
        JOIN changed_old o USING (competition_id)
        WHERE (o.name,o.country,o.competition_type,o.division)
            IS DISTINCT FROM (n.name,n.country,n.competition_type,n.division);
    END IF;
    IF first_day IS NULL THEN RETURN NULL; END IF;
    -- Only dates that hold retained predictions are scanned.
    SELECT greatest(first_day,min(prediction_date)-2),least(last_day,max(prediction_date)+2)
        INTO first_day,last_day FROM football.external_predictions;
    IF first_day<=last_day THEN
        PERFORM football.enqueue_external_context_dates(first_day,last_day);
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_changed_evidence() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='product_team_aliases' THEN
        WITH changed AS MATERIALIZED (
            SELECT n.provider_code,n.provider_team_id,o.team_id AS prior_team_id,n.team_id
            FROM changed_new n JOIN changed_old o USING (provider_code,provider_team_id)
            WHERE (o.team_id,o.normalized_name,o.country)
                IS DISTINCT FROM (n.team_id,n.normalized_name,n.country)
        ), teams AS MATERIALIZED (
            SELECT prior_team_id AS team_id FROM changed
            UNION SELECT team_id FROM changed
            UNION
            SELECT effective.team_id FROM changed
            JOIN football.product_effective_team_aliases effective USING (provider_code,provider_team_id)
        ), bounds AS (
            SELECT min(prediction_date)-2 AS first_day,max(prediction_date)+3 AS end_day
            FROM football.external_predictions
        )
        INSERT INTO football.external_context_pending_days (kickoff_day)
        SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
        FROM teams t JOIN football.product_fixtures f ON f.home_team_id=t.team_id
        CROSS JOIN bounds b
        WHERE f.kickoff_at>=b.first_day::timestamp AT TIME ZONE 'UTC'
          AND f.kickoff_at<b.end_day::timestamp AT TIME ZONE 'UTC'
        UNION
        SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
        FROM teams t JOIN football.product_fixtures f ON f.away_team_id=t.team_id
        CROSS JOIN bounds b
        WHERE f.kickoff_at>=b.first_day::timestamp AT TIME ZONE 'UTC'
          AND f.kickoff_at<b.end_day::timestamp AT TIME ZONE 'UTC'
        UNION
        SELECT day FROM football.external_context_prior_team_dates(ARRAY(SELECT team_id FROM teams))
        ORDER BY 1 ON CONFLICT DO NOTHING;
    ELSE
        INSERT INTO football.external_context_pending_days (kickoff_day)
        SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
        FROM changed_new n JOIN changed_old o USING (id)
        JOIN football.matches m ON m.season_id=n.id
        JOIN football.product_fixtures f ON f.fixture_id=m.id
        WHERE (o.start_date,o.end_date) IS DISTINCT FROM (n.start_date,n.end_date)
          AND EXISTS (
              SELECT 1 FROM football.external_predictions p
              WHERE p.prediction_date BETWEEN (f.kickoff_at AT TIME ZONE 'UTC')::date-2
                                          AND (f.kickoff_at AT TIME ZONE 'UTC')::date+2
          )
        ORDER BY 1 ON CONFLICT DO NOTHING;
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_names() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE first_day date; last_day date;
BEGIN
    IF TG_TABLE_NAME='product_team_aliases' THEN
        -- One indexed probe per side: an OR across both team columns scanned every fixture
        -- (about 0.3 s) on each alias upsert, including upserts that inserted nothing.
        SELECT min(x.kickoff_at)::date,max(x.kickoff_at)::date INTO first_day,last_day
        FROM (
            SELECT f.kickoff_at FROM inserted i
            JOIN football.product_fixtures f ON f.home_team_id = i.team_id
            UNION ALL
            SELECT f.kickoff_at FROM inserted i
            JOIN football.product_fixtures f ON f.away_team_id = i.team_id
        ) x;
    ELSE
        SELECT min(f.kickoff_at)::date,max(f.kickoff_at)::date INTO first_day,last_day
        FROM football.product_fixtures f JOIN changed_new n USING (competition_id)
        JOIN changed_old o USING (competition_id)
        WHERE (o.name,o.country,o.competition_type,o.division)
            IS DISTINCT FROM (n.name,n.country,n.competition_type,n.division);
    END IF;
    IF first_day IS NULL THEN RETURN NULL; END IF;
    -- Only dates that hold retained predictions are scanned.
    SELECT greatest(first_day,min(prediction_date)-2),least(last_day,max(prediction_date)+2)
        INTO first_day,last_day FROM football.external_predictions;
    IF first_day<=last_day THEN
        PERFORM football.enqueue_external_context_dates(first_day,last_day);
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_changed_evidence() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='product_team_aliases' THEN
        WITH teams AS MATERIALIZED (
            SELECT DISTINCT x.team_id
            FROM changed_new n JOIN changed_old o USING (provider_code,provider_team_id)
            CROSS JOIN LATERAL (VALUES (o.team_id),(n.team_id)) x(team_id)
            WHERE (o.team_id,o.normalized_name,o.country)
                IS DISTINCT FROM (n.team_id,n.normalized_name,n.country)
        ), bounds AS (
            SELECT min(prediction_date)-2 AS first_day,max(prediction_date)+3 AS end_day
            FROM football.external_predictions
        )
        INSERT INTO football.external_context_pending_days (kickoff_day)
        SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
        FROM teams t JOIN football.product_fixtures f ON f.home_team_id=t.team_id
        CROSS JOIN bounds b
        WHERE f.kickoff_at>=b.first_day::timestamp AT TIME ZONE 'UTC'
          AND f.kickoff_at<b.end_day::timestamp AT TIME ZONE 'UTC'
        UNION
        SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
        FROM teams t JOIN football.product_fixtures f ON f.away_team_id=t.team_id
        CROSS JOIN bounds b
        WHERE f.kickoff_at>=b.first_day::timestamp AT TIME ZONE 'UTC'
          AND f.kickoff_at<b.end_day::timestamp AT TIME ZONE 'UTC'
        ORDER BY 1 ON CONFLICT DO NOTHING;
    ELSE
        INSERT INTO football.external_context_pending_days (kickoff_day)
        SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
        FROM changed_new n JOIN changed_old o USING (id)
        JOIN football.matches m ON m.season_id=n.id
        JOIN football.product_fixtures f ON f.fixture_id=m.id
        WHERE (o.start_date,o.end_date) IS DISTINCT FROM (n.start_date,n.end_date)
          AND EXISTS (
              SELECT 1 FROM football.external_predictions p
              WHERE p.prediction_date BETWEEN (f.kickoff_at AT TIME ZONE 'UTC')::date-2
                                          AND (f.kickoff_at AT TIME ZONE 'UTC')::date+2
          )
        ORDER BY 1 ON CONFLICT DO NOTHING;
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

DROP FUNCTION football.external_context_prior_team_dates(uuid[]);
