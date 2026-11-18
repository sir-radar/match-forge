-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Function and trigger definitions only. Future explicit merge decisions enqueue the affected forecast and context work. Applying this migration writes no product rows."}
-- +goose Up

-- Team-merge resolutions have a dated decision and reversal. Active alone would
-- hide a member before its merge and show it again during the merged interval.
-- +goose StatementBegin
CREATE FUNCTION football.product_fixture_is_duplicate_member(
    fixture_key uuid, knowledge_time timestamptz
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions resolution
        WHERE resolution.member_fixture_id = fixture_key
          AND resolution.created_at <= knowledge_time
          AND (resolution.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
               OR resolution.representative_fixture_id <> fixture_key)
          AND CASE WHEN resolution.resolution_version LIKE 'team-merge:%' THEN EXISTS (
              SELECT 1 FROM football.product_team_merge_decisions decision
              WHERE decision.decision_id = (resolution.evidence_json->>'team_merge_decision_id')::uuid
                AND decision.disposition = 'MERGED'
                AND (football.product_team_merge_current(decision.absorbed_team_id, knowledge_time))
                    .decision_id = decision.decision_id
          ) ELSE resolution.active END
    )
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_official_team_results_at(
    knowledge_time timestamptz, team_keys uuid[], before_kickoff timestamptz, per_team integer
) RETURNS TABLE (
    fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid,
    kickoff_at timestamptz, status text, home_goals smallint, away_goals smallint,
    score_basis text, known_at timestamptz
) LANGUAGE sql STABLE AS $$
    SELECT candidate.fixture_id, candidate.competition_id,
           football.product_team_merge_at(candidate.home_team_id, knowledge_time),
           football.product_team_merge_at(candidate.away_team_id, knowledge_time),
           candidate.kickoff_at, candidate.status,
           candidate.home_score, candidate.away_score, candidate.result_score_basis,
           candidate.updated_at
    FROM (
        SELECT DISTINCT ON (fixture.fixture_id) fixture.*
        FROM unnest(team_keys) AS team(team_id)
        CROSS JOIN LATERAL football.product_team_merge_members_at(
            football.product_team_merge_at(team.team_id, knowledge_time), knowledge_time
        ) AS members(ids)
        CROSS JOIN LATERAL (
            SELECT side.* FROM (
                (SELECT pf.* FROM football.product_fixtures pf
                 WHERE pf.home_team_id = ANY(members.ids)
                   AND pf.kickoff_at < before_kickoff
                   AND pf.status IN ('FINISHED', 'AWARDED') AND pf.home_score IS NOT NULL
                   AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= knowledge_time
                   AND NOT football.product_fixture_is_duplicate_member(pf.fixture_id, knowledge_time)
                 ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT per_team)
                UNION
                (SELECT pf.* FROM football.product_fixtures pf
                 WHERE pf.away_team_id = ANY(members.ids)
                   AND pf.kickoff_at < before_kickoff
                   AND pf.status IN ('FINISHED', 'AWARDED') AND pf.home_score IS NOT NULL
                   AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= knowledge_time
                   AND NOT football.product_fixture_is_duplicate_member(pf.fixture_id, knowledge_time)
                 ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT per_team)
            ) side
            ORDER BY side.kickoff_at DESC, side.fixture_id LIMIT per_team
        ) fixture
        WHERE per_team > 0
        ORDER BY fixture.fixture_id
    ) candidate
    ORDER BY candidate.kickoff_at DESC, candidate.fixture_id
$$;
-- +goose StatementEnd

-- Queue targets whose own identity changed even when they have no eligible history.
-- History changes also use the existing history-triggered refresh worklists.
-- +goose StatementBegin
CREATE FUNCTION football.enqueue_product_team_merge_refresh() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    target uuid;
    before_decision timestamptz := NEW.decided_at - interval '1 microsecond';
BEGIN
    FOR target IN
        SELECT fixture.fixture_id
        FROM football.product_fixtures fixture
        WHERE NEW.absorbed_team_id IN (fixture.home_team_id, fixture.away_team_id)
          AND fixture.status = 'SCHEDULED' AND fixture.identity_status = 'VERIFIED'
          AND fixture.kickoff_at > clock_timestamp()
          AND (
              football.product_fixture_team_at(fixture.fixture_id, fixture.home_team_id, NEW.decided_at),
              football.product_fixture_team_at(fixture.fixture_id, fixture.away_team_id, NEW.decided_at)
          ) IS DISTINCT FROM (
              football.product_fixture_team_at(fixture.fixture_id, fixture.home_team_id, before_decision),
              football.product_fixture_team_at(fixture.fixture_id, fixture.away_team_id, before_decision)
          )
        ORDER BY fixture.fixture_id
    LOOP
        PERFORM football.enqueue_product_forecast_refresh(target);
        PERFORM football.enqueue_product_context_report_refresh(target);
    END LOOP;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER enqueue_product_team_merge_refresh AFTER INSERT
    ON football.product_team_merge_decisions
    FOR EACH ROW EXECUTE FUNCTION football.enqueue_product_team_merge_refresh();

-- +goose Down

DROP TRIGGER enqueue_product_team_merge_refresh ON football.product_team_merge_decisions;
DROP FUNCTION football.enqueue_product_team_merge_refresh();

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_official_team_results_at(
    knowledge_time timestamptz, team_keys uuid[], before_kickoff timestamptz, per_team integer
) RETURNS TABLE (
    fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid,
    kickoff_at timestamptz, status text, home_goals smallint, away_goals smallint,
    score_basis text, known_at timestamptz
) LANGUAGE sql STABLE AS $$
    -- Each requested team also covers the IDs merged into it at knowledge_time, and
    -- every returned team ID is the one it stood for then. Duplicate copies left by a
    -- merge are DUPLICATE_RESOLVED members and stay excluded below.
    SELECT DISTINCT ON (candidate.fixture_id)
           candidate.fixture_id, candidate.competition_id,
           football.product_team_merge_at(candidate.home_team_id, knowledge_time),
           football.product_team_merge_at(candidate.away_team_id, knowledge_time),
           candidate.kickoff_at, candidate.status,
           candidate.home_score, candidate.away_score, candidate.result_score_basis,
           candidate.updated_at
    FROM unnest(team_keys) AS team(team_id)
    CROSS JOIN LATERAL (
        SELECT side.* FROM (
            (SELECT pf.* FROM football.product_fixtures pf
             WHERE pf.home_team_id = ANY(football.product_team_merge_members_at(team.team_id, knowledge_time))
               AND pf.kickoff_at < before_kickoff
               AND pf.status IN ('FINISHED', 'AWARDED') AND pf.home_score IS NOT NULL
               AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= knowledge_time
             ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT per_team)
            UNION ALL
            (SELECT pf.* FROM football.product_fixtures pf
             WHERE pf.away_team_id = ANY(football.product_team_merge_members_at(team.team_id, knowledge_time))
               AND pf.kickoff_at < before_kickoff
               AND pf.status IN ('FINISHED', 'AWARDED') AND pf.home_score IS NOT NULL
               AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= knowledge_time
             ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT per_team)
        ) side
        ORDER BY side.kickoff_at DESC, side.fixture_id LIMIT per_team
    ) candidate
    -- Applied after the per-team limit, exactly as before.
    WHERE per_team > 0 AND NOT football.product_fixture_is_duplicate_member(candidate.fixture_id)
    ORDER BY candidate.fixture_id
$$;
-- +goose StatementEnd
DROP FUNCTION football.product_fixture_is_duplicate_member(uuid, timestamptz);
