-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "enqueue_external_fixture_change ran once per changed product_fixtures row and queried the external_prediction_effective view each time (about 12.5 ms per row): 26,000 rows cost 327 s, which kept the API stopped during the Football-Data kickoff repair, and every routine sync update paid it too. It becomes a statement-level trigger that finds the affected predictions with one set-based query over the transition tables, for the same watched columns, and enqueues each prediction once in prediction order. The queued work and its readers are unchanged."}
-- +goose Up
DROP TRIGGER enqueue_external_fixture_change ON football.product_fixtures;

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_external_fixture_changes() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE prediction uuid;
BEGIN
    FOR prediction IN
        SELECT DISTINCT ep.prediction_id
        FROM changed_new n
        JOIN changed_old o USING (fixture_id)
        JOIN football.external_prediction_effective ep ON ep.effective_fixture_id = n.fixture_id
        WHERE (o.status, o.home_score, o.away_score, o.result_score_basis, o.identity_status,
               o.kickoff_at, o.updated_at)
              IS DISTINCT FROM
              (n.status, n.home_score, n.away_score, n.result_score_basis, n.identity_status,
               n.kickoff_at, n.updated_at)
        ORDER BY ep.prediction_id
    LOOP
        PERFORM football.enqueue_external_prediction_refresh(prediction);
    END LOOP;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER enqueue_external_fixture_changes
    AFTER UPDATE ON football.product_fixtures
    REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new
    FOR EACH STATEMENT EXECUTE FUNCTION football.enqueue_external_fixture_changes();

-- +goose Down
DROP TRIGGER enqueue_external_fixture_changes ON football.product_fixtures;
DROP FUNCTION football.enqueue_external_fixture_changes();
CREATE TRIGGER enqueue_external_fixture_change AFTER UPDATE OF status, home_score, away_score,
    result_score_basis, identity_status, kickoff_at, updated_at ON football.product_fixtures
    FOR EACH ROW WHEN ((old.status IS DISTINCT FROM new.status)
        OR (old.home_score IS DISTINCT FROM new.home_score)
        OR (old.away_score IS DISTINCT FROM new.away_score)
        OR (old.result_score_basis IS DISTINCT FROM new.result_score_basis)
        OR (old.identity_status IS DISTINCT FROM new.identity_status)
        OR (old.kickoff_at IS DISTINCT FROM new.kickoff_at)
        OR (old.updated_at IS DISTINCT FROM new.updated_at))
    EXECUTE FUNCTION football.enqueue_external_fixture_change();
