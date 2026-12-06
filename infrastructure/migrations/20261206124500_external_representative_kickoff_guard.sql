-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Restores the same-kickoff guard in football.external_fixture_representative that 20261206043000 dropped: an accepted external prediction follows a successor only at its own kickoff. Signature and result type are unchanged."}
-- +goose Up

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
