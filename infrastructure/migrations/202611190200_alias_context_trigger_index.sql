-- +goose Up
-- Team-alias upserts run football.enqueue_external_context_names() once per statement.
-- Its alias branch looked up fixtures with an OR across home_team_id and away_team_id,
-- which PostgreSQL answered with a full scan of product_fixtures on every upsert, even
-- when no alias was inserted. Same result, now through the two team indexes.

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

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_names() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE first_day date; last_day date;
BEGIN
    IF TG_TABLE_NAME='product_team_aliases' THEN
        SELECT min(f.kickoff_at)::date,max(f.kickoff_at)::date INTO first_day,last_day
        FROM football.product_fixtures f WHERE f.home_team_id IN (SELECT team_id FROM inserted)
            OR f.away_team_id IN (SELECT team_id FROM inserted);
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
