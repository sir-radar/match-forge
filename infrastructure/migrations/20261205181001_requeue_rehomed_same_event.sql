-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Queues for same-event reassessment every product fixture with an active competition rehoming move and every unabsorbed fixture sharing a competition, kickoff and team with another fixture (about 26,000 in the operating database). The resolver held such clusters as SEASON_CONFLICT whenever members carried different season rows: a rehomed fixture's anchor keeps the redirected copy's season, and each provider records its own season row. The new build compares seasons within one anchor competition and only rejects a dated row that excludes the kickoff; the scheduled fixture reconciliation drains the queue 500 fixtures at a time. Only the existing queue table gains rows; the previous build claims none."}
-- +goose Up
INSERT INTO football.fixture_same_event_pending (fixture_id)
SELECT mv.fixture_id FROM football.competition_fixture_moves mv
JOIN football.product_fixtures f ON f.fixture_id = mv.fixture_id
    AND f.competition_id = mv.to_competition_id
WHERE mv.relation = 'product_fixtures' AND mv.reversed_at IS NULL
UNION
SELECT f.fixture_id FROM football.product_fixtures f
JOIN football.product_fixtures other ON other.competition_id = f.competition_id
    AND other.kickoff_at = f.kickoff_at AND other.fixture_id <> f.fixture_id
    AND (other.home_team_id = f.home_team_id OR other.away_team_id = f.away_team_id)
WHERE NOT EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions r
    WHERE r.member_fixture_id = f.fixture_id AND r.active
      AND r.resolution_status = 'DUPLICATE_RESOLVED'
      AND r.representative_fixture_id <> f.fixture_id)
ON CONFLICT (fixture_id) DO NOTHING;

-- +goose Down
-- Queued rows are reassessed and claimed; reassessment is idempotent, so nothing is undone.
SELECT 1;
