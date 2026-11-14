-- +goose Up
-- An upsert that changes no alias, or a competition update that changes no
-- matching fact, leaves the trigger with no date range. GREATEST and LEAST ignore
-- NULL, so the clamp below used to widen that empty range to every retained
-- prediction date and re-queue every unmatched prediction on each such statement.
-- Return before clamping instead.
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

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN RAISE EXCEPTION 'restoring the unbounded re-queue is unsupported; roll forward'; END $$;
-- +goose StatementEnd
