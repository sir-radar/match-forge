-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Queues every product fixture with an active competition rehoming move for same-event reassessment. The resolver compared each member's permanent anchor season, and a rehomed fixture's anchor keeps the redirected copy's season, so same-competition, same-kickoff duplicate clusters were held as SEASON_CONFLICT and stayed served. The new build compares seasons within one anchor competition; the scheduled fixture reconciliation drains the queue in bounded batches. Only the existing queue table gains rows; the previous build claims none."}
-- +goose Up
INSERT INTO football.fixture_same_event_pending (fixture_id)
SELECT DISTINCT mv.fixture_id FROM football.competition_fixture_moves mv
JOIN football.product_fixtures f ON f.fixture_id = mv.fixture_id
    AND f.competition_id = mv.to_competition_id
WHERE mv.relation = 'product_fixtures' AND mv.reversed_at IS NULL
ON CONFLICT (fixture_id) DO NOTHING;

-- +goose Down
-- Queued rows are reassessed and claimed; reassessment is idempotent, so nothing is undone.
SELECT 1;
