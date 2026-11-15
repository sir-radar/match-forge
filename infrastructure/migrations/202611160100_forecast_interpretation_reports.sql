-- +goose Up

-- Forecast interpretations are derived read reports: one immutable record per
-- published forecast, computed by the Python public-report worker from the
-- forecast's own stored probabilities and the history it was built from.
-- Forecast rows, model artifacts and evaluation evidence are not changed.

ALTER TABLE football.product_read_reports
    DROP CONSTRAINT product_read_reports_report_kind_check,
    ADD CONSTRAINT product_read_reports_report_kind_check
        CHECK (report_kind IN ('PERFORMANCE','CONTEXT','COMPARISON','INTERPRETATION'));
ALTER TABLE football.product_report_refresh_work
    DROP CONSTRAINT product_report_refresh_work_report_kind_check,
    ADD CONSTRAINT product_report_refresh_work_report_kind_check
        CHECK (report_kind IN ('PERFORMANCE','COMPARISON','INTERPRETATION'));

-- The forecast as published plus the eligible history visible at its knowledge
-- cutoff. The interpretation re-derives the forecast's predictive-input hash
-- from this history; any later correction makes the hash differ and the input
-- explanation is withheld. Twenty matches per team cover the ten-match window.
-- +goose StatementBegin
CREATE FUNCTION football.public_interpretation_source(forecast_key uuid)
RETURNS jsonb LANGUAGE sql STABLE SET timezone='UTC' AS $$
    WITH forecast AS (
        SELECT f.*,fixture.kickoff_at,fixture.competition_id,
            football.product_fixture_team_at(f.fixture_id,fixture.home_team_id,f.knowledge_cutoff)
                AS home_team_id,
            football.product_fixture_team_at(f.fixture_id,fixture.away_team_id,f.knowledge_cutoff)
                AS away_team_id
        FROM football.product_forecasts f
        JOIN football.product_fixtures fixture USING (fixture_id)
        WHERE f.forecast_id=forecast_key
    ), eligible AS (
        SELECT h.fixture_id,h.kickoff_at,h.home_team_id,h.away_team_id,
            h.home_goals,h.away_goals,h.home_xg,h.away_xg
        FROM forecast t
        -- Same rows as product_eligible_history_at(cutoff) restricted to the two
        -- teams, as the publisher read them, without scanning every decision.
        CROSS JOIN LATERAL football.product_eligible_team_history_at(
            t.knowledge_cutoff,ARRAY[t.home_team_id,t.away_team_id]) h
        WHERE h.fixture_id<>t.fixture_id AND h.known_at<=t.knowledge_cutoff
          AND ((h.source_kickoff_precision='EXACT' AND h.kickoff_at<t.kickoff_at)
            OR (h.source_kickoff_precision='DATE_ONLY' AND h.kickoff_at::date<t.kickoff_at::date))
    ), recent AS (
        SELECT DISTINCT e.* FROM forecast t
        CROSS JOIN LATERAL unnest(ARRAY[t.home_team_id,t.away_team_id]) team(team_id)
        CROSS JOIN LATERAL (
            SELECT * FROM eligible e WHERE team.team_id IN (e.home_team_id,e.away_team_id)
            ORDER BY e.kickoff_at DESC,e.fixture_id DESC LIMIT 20
        ) e
    )
    SELECT jsonb_build_object(
        'forecast',jsonb_build_object(
            'forecast_id',t.forecast_id,'fixture_id',t.fixture_id,
            'model_algorithm_version',t.model_algorithm_version,
            'model_artifact_sha256',t.model_artifact_sha256,'payload_sha256',t.payload_sha256,
            'created_at',t.created_at,'football_cutoff',t.football_cutoff,
            'knowledge_cutoff',t.knowledge_cutoff,'publication_mode',t.publication_mode,
            'expected_home_goals',t.expected_home_goals,'expected_away_goals',t.expected_away_goals,
            'probabilities',t.probabilities,'score_matrix',t.score_matrix,
            'score_matrix_version',COALESCE(t.score_matrix_version,'legacy-compact-index-v1'),
            'predictive_input_snapshot_sha256',t.predictive_input_snapshot_sha256),
        'fixture',jsonb_build_object('kickoff_at',t.kickoff_at,'competition_id',t.competition_id,
            'home_team_id',t.home_team_id,'away_team_id',t.away_team_id),
        'history',(SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.kickoff_at,r.fixture_id),'[]')
            FROM recent r)
    ) FROM forecast t
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_forecast_interpretation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.enqueue_product_report('INTERPRETATION',NEW.forecast_id,'LATEST');
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER enqueue_forecast_interpretation AFTER INSERT ON football.product_forecasts
    FOR EACH ROW EXECUTE FUNCTION football.enqueue_forecast_interpretation();

-- Backfill the current forecast of every fixture. Older revisions stay
-- reproducible on request; they are not needed for the current product view.
SELECT football.enqueue_product_report('INTERPRETATION',forecast_id,'LATEST') FROM (
    SELECT DISTINCT ON (fixture_id) forecast_id FROM football.product_forecasts
    ORDER BY fixture_id,created_at DESC,forecast_id DESC
) latest;

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.product_read_reports WHERE report_kind='INTERPRETATION') THEN
        RAISE EXCEPTION 'registered interpretation reports are immutable; roll forward';
    END IF;
END $$;
-- +goose StatementEnd
DROP TRIGGER enqueue_forecast_interpretation ON football.product_forecasts;
DROP FUNCTION football.enqueue_forecast_interpretation();
DROP FUNCTION football.public_interpretation_source(uuid);
DELETE FROM football.product_report_refresh_work WHERE report_kind='INTERPRETATION';
ALTER TABLE football.product_report_refresh_work
    DROP CONSTRAINT product_report_refresh_work_report_kind_check,
    ADD CONSTRAINT product_report_refresh_work_report_kind_check
        CHECK (report_kind IN ('PERFORMANCE','COMPARISON'));
ALTER TABLE football.product_read_reports
    DROP CONSTRAINT product_read_reports_report_kind_check,
    ADD CONSTRAINT product_read_reports_report_kind_check
        CHECK (report_kind IN ('PERFORMANCE','CONTEXT','COMPARISON'));
