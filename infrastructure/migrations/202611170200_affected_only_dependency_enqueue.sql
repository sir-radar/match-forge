-- +goose Up
-- P03-02: enqueue only the consumers a fixture change can affect.
--
-- Measured on the operating database (2026-11-15, read-only):
--   * product_report_refresh_work (12k rows) took 12.05M row updates against
--     59k product_fixtures writes; external_prediction_refresh_work (1.7k rows)
--     took 7.3M updates. Each committed fixture insert re-queued every
--     unmatched external prediction within two days of its kickoff (44-127
--     predictions per day), and each fixture write re-queued eight competition
--     performance reports even when the fixture could not appear in them.
--   * About half of public report attempts found unchanged inputs.
--
-- Two changes, both keeping every consumer that can be affected:
--   1. Fixture inserts and identity-relevant updates record their kickoff days
--      in external_context_pending_days. The settlement worker expands each
--      pending day once per run into the same prediction refreshes the trigger
--      used to request, so N inserts on one day cost one expansion.
--   2. Performance and market-reliability reports are queued only when the
--      fixture is, or was, one they read (finished, regulation-time score,
--      verified) and a column they read changed. Comparison reports are queued
--      only when the fixture's kickoff or identity status changed.

CREATE TABLE football.external_context_pending_days (
    kickoff_day date PRIMARY KEY,
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER external_context_pending_publication
    BEFORE INSERT OR UPDATE OR DELETE ON football.external_context_pending_days
    FOR EACH STATEMENT EXECUTE FUNCTION football.check_worker_publication();

-- Exact kickoff days of inserted or identity-changed fixtures, old and new.
-- ON CONFLICT DO NOTHING leaves an already pending day untouched, so repeated
-- writes on one day add no row versions.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_fixtures() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='INSERT' THEN
        INSERT INTO football.external_context_pending_days (kickoff_day)
        SELECT DISTINCT kickoff_at::date FROM inserted ORDER BY 1
        ON CONFLICT (kickoff_day) DO NOTHING;
    ELSE
        INSERT INTO football.external_context_pending_days (kickoff_day)
        SELECT DISTINCT day.kickoff_day
        FROM changed_old o JOIN changed_new n USING (fixture_id)
        CROSS JOIN LATERAL (VALUES (o.kickoff_at::date), (n.kickoff_at::date)) day(kickoff_day)
        WHERE (o.kickoff_at,o.home_team_id,o.away_team_id,o.competition_id,o.identity_status)
            IS DISTINCT FROM (n.kickoff_at,n.home_team_id,n.away_team_id,n.competition_id,n.identity_status)
        ORDER BY 1
        ON CONFLICT (kickoff_day) DO NOTHING;
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

-- Expand up to day_limit pending days into prediction refreshes, each
-- prediction once. A day written after the delete is pending again, so no
-- change is lost; a concurrent expansion skips days another one holds.
-- +goose StatementBegin
CREATE FUNCTION football.expand_external_context_pending_days(day_limit integer)
RETURNS integer LANGUAGE plpgsql AS $$
DECLARE days date[]; prediction uuid; queued integer := 0;
BEGIN
    IF day_limit IS NULL OR day_limit < 1 THEN
        RAISE EXCEPTION 'pending day limit must be positive' USING ERRCODE='22023';
    END IF;
    WITH chosen AS (
        SELECT kickoff_day FROM football.external_context_pending_days
        ORDER BY requested_at, kickoff_day LIMIT day_limit FOR UPDATE SKIP LOCKED
    ), taken AS (
        DELETE FROM football.external_context_pending_days pending
        USING chosen WHERE pending.kickoff_day=chosen.kickoff_day
        RETURNING pending.kickoff_day
    ) SELECT array_agg(kickoff_day ORDER BY kickoff_day) INTO days FROM taken;
    IF days IS NULL THEN
        RETURN 0;
    END IF;
    FOR prediction IN SELECT ep.prediction_id FROM football.external_prediction_effective ep
        LEFT JOIN football.external_prediction_context_current context USING (prediction_id)
        WHERE ep.effective_match_status<>'MATCHED'
          AND (context.basis IS NULL OR context.basis='POLICY')
          AND EXISTS (SELECT 1 FROM unnest(days) day
                      WHERE ep.prediction_date BETWEEN day-2 AND day+2)
        ORDER BY ep.prediction_id
    LOOP
        PERFORM football.enqueue_external_prediction_refresh(prediction);
        queued := queued + 1;
    END LOOP;
    RETURN queued;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_product_reports_for_fixture()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prediction uuid;
    changed boolean;
    old_scored boolean := false;
    new_scored boolean;
BEGIN
    -- product_performance_forecasts reads only these fixtures.
    new_scored := NEW.status='FINISHED' AND NEW.result_score_basis='REGULATION_90'
        AND NEW.identity_status='VERIFIED';
    IF TG_OP='UPDATE' THEN
        old_scored := OLD.status='FINISHED' AND OLD.result_score_basis='REGULATION_90'
            AND OLD.identity_status='VERIFIED';
        -- updated_at stays: it is the outcome_known_at of a scored fixture.
        changed := (OLD.competition_id,OLD.kickoff_at,OLD.status,OLD.home_score,OLD.away_score,
                    OLD.result_score_basis,OLD.identity_status,OLD.updated_at)
            IS DISTINCT FROM
                   (NEW.competition_id,NEW.kickoff_at,NEW.status,NEW.home_score,NEW.away_score,
                    NEW.result_score_basis,NEW.identity_status,NEW.updated_at);
    ELSE
        changed := true;
    END IF;
    IF changed AND new_scored THEN
        PERFORM football.enqueue_product_performance(NEW.competition_id);
    END IF;
    IF changed AND old_scored
       AND (NOT new_scored OR OLD.competition_id IS DISTINCT FROM NEW.competition_id) THEN
        PERFORM football.enqueue_product_performance(OLD.competition_id);
    END IF;
    -- public_comparison_source reads the fixture's identity status and, through
    -- product_prematch_forecasts, its kickoff.
    IF TG_OP='INSERT' OR (OLD.kickoff_at,OLD.identity_status)
                         IS DISTINCT FROM (NEW.kickoff_at,NEW.identity_status) THEN
        FOR prediction IN SELECT prediction_id FROM football.external_predictions
            WHERE fixture_id=NEW.fixture_id ORDER BY prediction_id
        LOOP
            PERFORM football.enqueue_product_report('COMPARISON',prediction,'LATEST');
        END LOOP;
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- +goose Down
-- Restore the direct triggers, then hand every still pending day to them so
-- no requested refresh is lost.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_product_reports_for_fixture()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE prediction uuid;
BEGIN
    PERFORM football.enqueue_product_performance(NEW.competition_id);
    IF TG_OP='UPDATE' AND OLD.competition_id IS DISTINCT FROM NEW.competition_id THEN
        PERFORM football.enqueue_product_performance(OLD.competition_id);
    END IF;
    FOR prediction IN SELECT prediction_id FROM football.external_predictions
        WHERE fixture_id=NEW.fixture_id ORDER BY prediction_id
    LOOP
        PERFORM football.enqueue_product_report('COMPARISON',prediction,'LATEST');
    END LOOP;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_fixtures() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE first_day date; last_day date;
BEGIN
    IF TG_OP='INSERT' THEN
        SELECT min(kickoff_at)::date,max(kickoff_at)::date INTO first_day,last_day FROM inserted;
    ELSE
        SELECT min(least(o.kickoff_at,n.kickoff_at))::date,max(greatest(o.kickoff_at,n.kickoff_at))::date
        INTO first_day,last_day FROM changed_old o JOIN changed_new n USING (fixture_id)
        WHERE (o.kickoff_at,o.home_team_id,o.away_team_id,o.competition_id,o.identity_status)
            IS DISTINCT FROM (n.kickoff_at,n.home_team_id,n.away_team_id,n.competition_id,n.identity_status);
    END IF;
    PERFORM football.enqueue_external_context_dates(first_day,last_day);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

SELECT football.enqueue_external_context_dates(kickoff_day, kickoff_day)
FROM football.external_context_pending_days ORDER BY kickoff_day;
DROP FUNCTION football.expand_external_context_pending_days(integer);
DROP TABLE football.external_context_pending_days;
