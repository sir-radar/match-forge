-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Function definitions, and one-time context report refresh work for the fixtures whose context source changes. public_context_source (v1) is unchanged for N-1 readers. No product rows change."}
-- +goose Up
-- Fixture context listed each side's pending and next fixtures by stored team ID,
-- so a fixture stored under a merged-away team was missed: form read complete
-- while that team's result was still pending. public_context_source_v2 now lists
-- them across every merge member and overrides v1's 'upcoming' the same way.
-- public_context_source stays unchanged for N-1 readers and its published reports.

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.public_context_source_v2(fixture_key uuid)
RETURNS jsonb LANGUAGE sql STABLE SET timezone = 'UTC' AS $$
    WITH target AS (
        SELECT fixture_id, competition_id, kickoff_at,
            LEAST(kickoff_at, statement_timestamp()) AS knowledge_cutoff,
            football.product_fixture_team_at(fixture_id, home_team_id,
                LEAST(kickoff_at, statement_timestamp())) AS home_team_id,
            football.product_fixture_team_at(fixture_id, away_team_id,
                LEAST(kickoff_at, statement_timestamp())) AS away_team_id
        FROM football.product_fixtures WHERE fixture_id = fixture_key
    ), base AS (
        SELECT football.public_context_source(fixture_key) AS value
    ), results AS (
        SELECT r.*, home.name AS home_team, away.name AS away_team
        FROM target t
        CROSS JOIN LATERAL football.product_official_team_results_at(
            t.knowledge_cutoff, ARRAY[t.home_team_id, t.away_team_id], t.kickoff_at, 30) r
        JOIN football.product_teams home ON home.team_id = r.home_team_id
        JOIN football.product_teams away ON away.team_id = r.away_team_id
        WHERE r.fixture_id <> t.fixture_id
    ), members AS (
        -- Every team merged into each side as of the cutoff: a fixture stored under
        -- a merged-away team is that side's fixture (product_official_team_results_at).
        SELECT team.team_id,
               football.product_team_merge_members_at(team.team_id, t.knowledge_cutoff) AS ids
        FROM target t
        CROSS JOIN LATERAL unnest(ARRAY[t.home_team_id, t.away_team_id]) AS team(team_id)
    ), upcoming AS (
        -- public_context_source's next fixture of each side, across its merge members.
        SELECT team.team_id, f.kickoff_at AS next_kickoff, f.fixture_id, f.updated_at
        FROM members team
        CROSS JOIN target t
        LEFT JOIN LATERAL (
            SELECT pf.fixture_id, pf.kickoff_at, pf.updated_at FROM football.product_fixtures pf
            WHERE (pf.home_team_id = ANY(team.ids) OR pf.away_team_id = ANY(team.ids))
              AND pf.fixture_id <> t.fixture_id AND pf.kickoff_at > t.kickoff_at
              AND pf.updated_at <= t.knowledge_cutoff
            ORDER BY pf.kickoff_at, pf.fixture_id LIMIT 1
        ) f ON true
    ), pending AS (
        SELECT team.team_id, p.fixture_id, p.kickoff_at, p.status
        FROM members team
        CROSS JOIN target t
        CROSS JOIN LATERAL (
            SELECT pf.fixture_id, pf.kickoff_at, pf.status FROM football.product_fixtures pf
            WHERE (pf.home_team_id = ANY(team.ids) OR pf.away_team_id = ANY(team.ids))
              AND pf.fixture_id <> t.fixture_id AND pf.kickoff_at < t.kickoff_at
              AND pf.kickoff_at >= t.kickoff_at - interval '400 days'
              AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= t.knowledge_cutoff
              AND (pf.status IN ('SCHEDULED', 'LIVE', 'HALF_TIME', 'SUSPENDED', 'INTERRUPTED')
                   OR (pf.status = 'AWARDED' AND pf.home_score IS NULL))
            ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT 10
        ) p
    ), scopes AS (
        SELECT c.competition_id,
               football.product_competition_scope(c.competition_type, c.name) AS scope
        FROM football.product_competitions c
        WHERE c.competition_id IN (
            SELECT competition_id FROM target
            UNION SELECT competition_id FROM results
            UNION SELECT (item->>'competition_id')::uuid
                  FROM base, jsonb_array_elements(base.value->'history') item)
    )
    SELECT base.value || jsonb_build_object(
        'source_version', 'public-context-source-v2',
        'form_policy_version', 'form-policy-v1',
        'results', (SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.kickoff_at DESC, r.fixture_id), '[]')
                    FROM results r),
        'upcoming', (SELECT coalesce(jsonb_agg(to_jsonb(u) ORDER BY u.team_id), '[]')
                     FROM upcoming u),
        'pending_results', (SELECT coalesce(jsonb_agg(to_jsonb(p)
                    ORDER BY p.team_id, p.kickoff_at DESC, p.fixture_id), '[]') FROM pending p),
        'competition_scopes', (SELECT coalesce(jsonb_object_agg(s.competition_id, s.scope), '{}')
                    FROM scopes s)
    ) FROM base WHERE base.value IS NOT NULL
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_product_team_merge_refresh() RETURNS trigger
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
        UNION
        -- The survivor's coming fixtures: their context lists the absorbed team's
        -- pending and next fixtures while the merge holds, and no longer once reversed.
        SELECT fixture.fixture_id
        FROM football.product_fixtures fixture
        WHERE NEW.survivor_team_id IN (fixture.home_team_id, fixture.away_team_id)
          AND fixture.status = 'SCHEDULED' AND fixture.identity_status = 'VERIFIED'
          AND fixture.kickoff_at > clock_timestamp()
        ORDER BY 1
    LOOP
        PERFORM football.enqueue_product_forecast_refresh(target);
        PERFORM football.enqueue_product_context_report_refresh(target);
    END LOOP;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- Fixtures whose v2 source changes now lose the report published for the old
-- source; queue each once for a rebuild. A side with a merge member listing a
-- fixture in its pending window or after the target's kickoff may change.
-- +goose StatementBegin
DO $$
DECLARE
    target uuid;
BEGIN
    FOR target IN
        WITH sides AS (
            SELECT f.fixture_id, f.kickoff_at,
                   LEAST(f.kickoff_at, statement_timestamp()) AS cutoff, side.team_id
            FROM football.product_fixtures f
            CROSS JOIN LATERAL (VALUES
                (football.product_fixture_team_at(f.fixture_id, f.home_team_id,
                    LEAST(f.kickoff_at, statement_timestamp()))),
                (football.product_fixture_team_at(f.fixture_id, f.away_team_id,
                    LEAST(f.kickoff_at, statement_timestamp())))) AS side(team_id)
            WHERE side.team_id IN (SELECT survivor_team_id FROM football.product_team_merge_decisions
                                   WHERE disposition = 'MERGED')
        )
        SELECT DISTINCT s.fixture_id
        FROM sides s
        CROSS JOIN LATERAL unnest(football.product_team_merge_members_at(s.team_id, s.cutoff))
            AS member(team_id)
        WHERE member.team_id <> s.team_id AND EXISTS (
            SELECT 1 FROM football.product_fixtures pf
            WHERE (pf.home_team_id = member.team_id OR pf.away_team_id = member.team_id)
              AND pf.fixture_id <> s.fixture_id AND pf.updated_at <= s.cutoff
              AND (pf.kickoff_at > s.kickoff_at
                   OR (pf.kickoff_at < s.kickoff_at
                       AND pf.kickoff_at >= s.kickoff_at - interval '400 days')))
        ORDER BY 1
    LOOP
        PERFORM football.enqueue_product_context_report_refresh(target);
    END LOOP;
END $$;
-- +goose StatementEnd

-- +goose Down
-- Restores the stored-team lists. Reports rebuilt under this source stop matching
-- once it is restored, as on the way up; the next refresh rebuilds them.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.public_context_source_v2(fixture_key uuid)
RETURNS jsonb LANGUAGE sql STABLE SET timezone = 'UTC' AS $$
    WITH target AS (
        SELECT fixture_id, competition_id, kickoff_at,
            LEAST(kickoff_at, statement_timestamp()) AS knowledge_cutoff,
            football.product_fixture_team_at(fixture_id, home_team_id,
                LEAST(kickoff_at, statement_timestamp())) AS home_team_id,
            football.product_fixture_team_at(fixture_id, away_team_id,
                LEAST(kickoff_at, statement_timestamp())) AS away_team_id
        FROM football.product_fixtures WHERE fixture_id = fixture_key
    ), base AS (
        SELECT football.public_context_source(fixture_key) AS value
    ), results AS (
        SELECT r.*, home.name AS home_team, away.name AS away_team
        FROM target t
        CROSS JOIN LATERAL football.product_official_team_results_at(
            t.knowledge_cutoff, ARRAY[t.home_team_id, t.away_team_id], t.kickoff_at, 30) r
        JOIN football.product_teams home ON home.team_id = r.home_team_id
        JOIN football.product_teams away ON away.team_id = r.away_team_id
        WHERE r.fixture_id <> t.fixture_id
    ), pending AS (
        SELECT team.team_id, p.fixture_id, p.kickoff_at, p.status
        FROM target t
        CROSS JOIN LATERAL unnest(ARRAY[t.home_team_id, t.away_team_id]) AS team(team_id)
        CROSS JOIN LATERAL (
            SELECT pf.fixture_id, pf.kickoff_at, pf.status FROM football.product_fixtures pf
            WHERE (pf.home_team_id = team.team_id OR pf.away_team_id = team.team_id)
              AND pf.fixture_id <> t.fixture_id AND pf.kickoff_at < t.kickoff_at
              AND pf.kickoff_at >= t.kickoff_at - interval '400 days'
              AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= t.knowledge_cutoff
              AND (pf.status IN ('SCHEDULED', 'LIVE', 'HALF_TIME', 'SUSPENDED', 'INTERRUPTED')
                   OR (pf.status = 'AWARDED' AND pf.home_score IS NULL))
            ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT 10
        ) p
    ), scopes AS (
        SELECT c.competition_id,
               football.product_competition_scope(c.competition_type, c.name) AS scope
        FROM football.product_competitions c
        WHERE c.competition_id IN (
            SELECT competition_id FROM target
            UNION SELECT competition_id FROM results
            UNION SELECT (item->>'competition_id')::uuid
                  FROM base, jsonb_array_elements(base.value->'history') item)
    )
    SELECT base.value || jsonb_build_object(
        'source_version', 'public-context-source-v2',
        'form_policy_version', 'form-policy-v1',
        'results', (SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.kickoff_at DESC, r.fixture_id), '[]')
                    FROM results r),
        'pending_results', (SELECT coalesce(jsonb_agg(to_jsonb(p)
                    ORDER BY p.team_id, p.kickoff_at DESC, p.fixture_id), '[]') FROM pending p),
        'competition_scopes', (SELECT coalesce(jsonb_object_agg(s.competition_id, s.scope), '{}')
                    FROM scopes s)
    ) FROM base WHERE base.value IS NOT NULL
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_product_team_merge_refresh() RETURNS trigger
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
