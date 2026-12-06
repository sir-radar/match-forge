-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds football.product_duplicate_served_end, product_unresolved_hidden_fixtures, product_visible_fixtures (LEGACY) and fixture_visible_read_model (V2); product_serving_fixtures, fixture_read_model and every internal reader are unchanged. Restores the same-kickoff guard in football.external_fixture_representative that 20261206043000 dropped; its signature and result type are unchanged."}
-- +goose Up

-- The served end of a fixture's active DUPLICATE_RESOLVED chain, in any season or
-- competition, or NULL when the chain is broken: a missing representative, a cycle,
-- or an end that product_serving_fixtures does not serve.
-- +goose StatementBegin
CREATE FUNCTION football.product_duplicate_served_end(member_fixture uuid)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
    WITH RECURSIVE chain(fixture_id, depth, path) AS (
        SELECT member_fixture, 0, ARRAY[member_fixture]
        UNION ALL
        SELECT r.representative_fixture_id, c.depth + 1, c.path || r.representative_fixture_id
        FROM chain c
        JOIN football.fixture_identity_resolutions r
          ON r.member_fixture_id = c.fixture_id AND r.active
         AND r.resolution_status = 'DUPLICATE_RESOLVED'
         AND r.representative_fixture_id <> c.fixture_id
         AND r.created_at <= statement_timestamp()
        WHERE c.depth < 8 AND NOT r.representative_fixture_id = ANY (c.path)
    ), last AS (
        SELECT fixture_id FROM chain WHERE depth > 0 ORDER BY depth DESC LIMIT 1
    )
    SELECT last.fixture_id
    FROM last
    JOIN football.product_serving_fixtures target ON target.fixture_id = last.fixture_id
$$;
-- +goose StatementEnd

-- Fixtures the serving view hides that stay visible, each with its reason: exactly
-- product_effective_fixtures minus product_serving_fixtures, less accepted merges whose
-- chain reaches a served fixture (those are consolidated). Quarantined fixtures are
-- already served. Visibility never makes a fixture eligible for forecasts, settlement
-- or model inputs.
CREATE VIEW football.product_unresolved_hidden_fixtures AS
SELECT f.fixture_id, f.competition_id, f.home_team_id, f.away_team_id, f.kickoff_at,
       f.status, f.home_score, f.away_score, f.venue, f.round_name,
       f.forecast_availability, f.updated_at, f.result_score_basis, f.identity_status,
       CASE WHEN merged.member THEN 'DUPLICATE_UNCONSOLIDATED' ELSE 'PROVISIONAL_UNMAPPED' END
           AS visibility_status
FROM football.product_effective_fixtures f
CROSS JOIN LATERAL (
    SELECT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions r
        WHERE r.member_fixture_id = f.fixture_id AND r.active
          AND r.created_at <= statement_timestamp()
          AND r.resolution_status = 'DUPLICATE_RESOLVED'
          AND r.member_fixture_id <> r.representative_fixture_id) AS member
) merged
WHERE (merged.member
       OR (f.identity_status = 'PROVISIONAL' AND NOT EXISTS (
               SELECT 1 FROM football.match_provider_mappings mapping
               WHERE mapping.match_id = f.fixture_id AND mapping.valid_to IS NULL)))
  AND NOT (merged.member AND football.product_duplicate_served_end(f.fixture_id) IS NOT NULL);

-- The LEGACY public list: served fixtures as before, plus unresolved hidden ones.
CREATE VIEW football.product_visible_fixtures AS
SELECT s.fixture_id, s.competition_id, s.home_team_id, s.away_team_id, s.kickoff_at,
       s.status, s.home_score, s.away_score, s.venue, s.round_name,
       s.forecast_availability, s.updated_at, s.result_score_basis, s.identity_status,
       'SERVED'::text AS visibility_status
FROM football.product_serving_fixtures s
UNION ALL
SELECT * FROM football.product_unresolved_hidden_fixtures;

-- The V2 public list under the same contract. fixture_read_model keeps its parity
-- with product_serving_fixtures; a fixture it already holds is not listed twice.
CREATE VIEW football.fixture_visible_read_model AS
SELECT m.fixture_id, m.competition_id, m.home_team_id, m.away_team_id, m.kickoff_at,
       m.status, m.home_score, m.away_score, m.venue, m.round_name,
       m.forecast_availability, m.updated_at, m.result_score_basis, m.identity_status,
       'SERVED'::text AS visibility_status
FROM football.fixture_read_model m
UNION ALL
SELECT h.* FROM football.product_unresolved_hidden_fixtures h
WHERE NOT EXISTS (SELECT 1 FROM football.fixture_read_model m WHERE m.fixture_id = h.fixture_id);

-- A governed merge into a fixture at another kickoff is not proof of the same occurrence,
-- so it never redirects an accepted external prediction (test_external_contextual_matching
-- test_cross_kickoff_duplicate_cannot_redirect_an_accepted_prediction).
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_fixture_representative(member_fixture uuid)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
    SELECT s.successor_fixture_id
    FROM football.product_fixture_successors s
    JOIN football.product_fixtures member ON member.fixture_id=s.member_fixture_id
    JOIN football.product_fixtures target ON target.fixture_id=s.successor_fixture_id
    WHERE s.member_fixture_id=member_fixture AND target.identity_status='VERIFIED'
      AND target.kickoff_at=member.kickoff_at
$$;
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_fixture_representative(member_fixture uuid)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
    SELECT s.successor_fixture_id
    FROM football.product_fixture_successors s
    JOIN football.product_fixtures target ON target.fixture_id=s.successor_fixture_id
    WHERE s.member_fixture_id=member_fixture AND target.identity_status='VERIFIED'
$$;
-- +goose StatementEnd
DROP VIEW football.fixture_visible_read_model;
DROP VIEW football.product_visible_fixtures;
DROP VIEW football.product_unresolved_hidden_fixtures;
DROP FUNCTION football.product_duplicate_served_end(uuid);
