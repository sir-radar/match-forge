-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Two row triggers on product_match_history_decisions ran a query per inserted decision: enqueue_product_forecast_for_history scanned upcoming fixtures (about 2.4 ms per row) and enqueue_external_history_decision scanned external predictions (about 0.8 ms per row), so 28,000 decisions took over two minutes with the API stopped and every bulk history import paid the same. Both become statement-level triggers over the inserted rows: each new decision is still compared with its previous decision for the fixture, the same upcoming fixtures and predictions are enqueued, each target once per statement. The refresh queues and their consumers are unchanged."}
-- +goose Up
DROP TRIGGER enqueue_product_forecast_for_history ON football.product_match_history_decisions;
DROP TRIGGER enqueue_external_history_decision ON football.product_match_history_decisions;

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_product_forecasts_for_history() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    WITH changed AS (
        SELECT n.home_team_id, n.away_team_id, n.kickoff_at, n.source_kickoff_precision,
               n.eligible
        FROM new_decisions n
        UNION ALL
        SELECT previous.*
        FROM new_decisions n
        CROSS JOIN LATERAL (
            SELECT d.home_team_id, d.away_team_id, d.kickoff_at, d.source_kickoff_precision,
                   d.eligible
            FROM football.product_match_history_decisions d
            WHERE d.fixture_id = n.fixture_id AND d.decision_id <> n.decision_id
            ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1) previous
    ), sides AS (
        SELECT team, kickoff_at, source_kickoff_precision FROM changed,
               LATERAL (VALUES (home_team_id), (away_team_id)) AS s(team)
        WHERE eligible
    )
    INSERT INTO football.product_forecast_refresh_work (fixture_id)
    SELECT DISTINCT target.fixture_id
    FROM football.product_fixtures target
    WHERE target.status = 'SCHEDULED' AND target.identity_status = 'VERIFIED'
      AND target.kickoff_at > clock_timestamp()
      AND EXISTS (
          SELECT 1 FROM sides
          WHERE sides.team IN (target.home_team_id, target.away_team_id)
            AND ((sides.source_kickoff_precision = 'EXACT'
                  AND sides.kickoff_at < target.kickoff_at)
                 OR (sides.source_kickoff_precision = 'DATE_ONLY'
                     AND sides.kickoff_at::date < target.kickoff_at::date)))
    ORDER BY target.fixture_id
    ON CONFLICT (fixture_id) DO UPDATE
    SET generation = football.product_forecast_refresh_work.generation + 1,
        requested_at = CASE WHEN football.product_forecast_refresh_work.generation >
                                 football.product_forecast_refresh_work.completed_generation
                            THEN football.product_forecast_refresh_work.requested_at
                            ELSE clock_timestamp() END,
        completed_at = NULL;
    RETURN NULL;
END;
$$;

CREATE FUNCTION football.enqueue_external_history_decisions() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE prediction uuid;
BEGIN
    FOR prediction IN
        SELECT DISTINCT ep.prediction_id
        FROM (SELECT DISTINCT fixture_id FROM new_decisions) changed
        JOIN football.external_predictions ep ON ep.fixture_id = changed.fixture_id
        UNION
        SELECT b.prediction_id FROM football.external_prediction_bindings b
        WHERE b.fixture_id IN (SELECT fixture_id FROM new_decisions)
        UNION
        SELECT m.prediction_id FROM football.external_prediction_context_matches m
        WHERE m.fixture_id IN (SELECT fixture_id FROM new_decisions)
        ORDER BY 1
    LOOP
        PERFORM football.enqueue_external_prediction_refresh(prediction);
    END LOOP;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER enqueue_product_forecasts_for_history
    AFTER INSERT ON football.product_match_history_decisions
    REFERENCING NEW TABLE AS new_decisions
    FOR EACH STATEMENT EXECUTE FUNCTION football.enqueue_product_forecasts_for_history();
CREATE TRIGGER enqueue_external_history_decisions
    AFTER INSERT ON football.product_match_history_decisions
    REFERENCING NEW TABLE AS new_decisions
    FOR EACH STATEMENT EXECUTE FUNCTION football.enqueue_external_history_decisions();

-- +goose Down
DROP TRIGGER enqueue_external_history_decisions ON football.product_match_history_decisions;
DROP TRIGGER enqueue_product_forecasts_for_history ON football.product_match_history_decisions;
DROP FUNCTION football.enqueue_external_history_decisions();
DROP FUNCTION football.enqueue_product_forecasts_for_history();
CREATE TRIGGER enqueue_product_forecast_for_history AFTER INSERT
    ON football.product_match_history_decisions
    FOR EACH ROW EXECUTE FUNCTION football.enqueue_product_forecast_for_history();
CREATE TRIGGER enqueue_external_history_decision AFTER INSERT
    ON football.product_match_history_decisions
    FOR EACH ROW EXECUTE FUNCTION football.enqueue_external_settlement_evidence_change();
