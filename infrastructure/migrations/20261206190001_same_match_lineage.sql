-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Same-match lineage (#887): copies of one pairing on one UTC day compare teams by canonical identity, so a copy listed under a merged-away team identity follows the same-day rule; accepted external predictions follow an automatic cross-kickoff duplicate decision (FixtureCrossKickoffV1) as they follow the owner's Mark as Duplicate, both carrying the same evidence-checked proof of one occurrence. Function bodies only; signatures unchanged; product_fixture_successors is refreshed (about 25 s on production data). No source row is rewritten."}
-- +goose Up

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_fixture_successor_chain(member_fixture uuid)
RETURNS TABLE (successor_fixture_id uuid, depth integer, resolution_versions text[])
LANGUAGE sql STABLE STRICT AS $$
    WITH RECURSIVE chain(fixture_id, depth, path, versions) AS (
        SELECT member_fixture, 0, ARRAY[member_fixture], ARRAY[]::text[]
        UNION ALL
        SELECT r.representative_fixture_id, c.depth + 1, c.path || r.representative_fixture_id,
               c.versions || r.resolution_version
        FROM chain c
        JOIN football.fixture_identity_resolutions r
          ON r.member_fixture_id = c.fixture_id AND r.active
         AND r.resolution_status = 'DUPLICATE_RESOLVED'
         AND r.representative_fixture_id <> c.fixture_id
        WHERE c.depth < 8 AND NOT r.representative_fixture_id = ANY (c.path)
    )
    SELECT c.fixture_id, c.depth, c.versions
    FROM chain c
    JOIN football.matches member_match ON member_match.id = member_fixture
    JOIN football.matches target_match ON target_match.id = c.fixture_id
    JOIN football.product_fixtures member ON member.fixture_id = member_fixture
    JOIN football.product_fixtures target ON target.fixture_id = c.fixture_id
    WHERE c.depth > 0
      -- Parallel season rows (one competition period stored under several season IDs)
      -- hold the same event at the same kickoff; another kickoff needs the same season.
      -- The same home and away teams on the same UTC day are one match whatever the
      -- kickoff time, season row or competition copy says; teams compare by canonical
      -- identity, so a copy listed under a merged-away team identity is the same match.
      AND (member_match.season_id = target_match.season_id
           OR member.kickoff_at = target.kickoff_at
           OR ((member.kickoff_at AT TIME ZONE 'UTC')::date = (target.kickoff_at AT TIME ZONE 'UTC')::date
               AND ((member.home_team_id, member.away_team_id)
                    = (target.home_team_id, target.away_team_id)
                    OR (football.product_team_merge_at(member.home_team_id, statement_timestamp()),
                        football.product_team_merge_at(member.away_team_id, statement_timestamp()))
                       = (football.product_team_merge_at(target.home_team_id, statement_timestamp()),
                          football.product_team_merge_at(target.away_team_id, statement_timestamp())))))
      AND (football.product_competition_root(member.competition_id)
           = football.product_competition_root(target.competition_id)
           OR ((member.kickoff_at AT TIME ZONE 'UTC')::date = (target.kickoff_at AT TIME ZONE 'UTC')::date
               AND ((member.home_team_id, member.away_team_id)
                    = (target.home_team_id, target.away_team_id)
                    OR (football.product_team_merge_at(member.home_team_id, statement_timestamp()),
                        football.product_team_merge_at(member.away_team_id, statement_timestamp()))
                       = (football.product_team_merge_at(target.home_team_id, statement_timestamp()),
                          football.product_team_merge_at(target.away_team_id, statement_timestamp())))))
      AND NOT EXISTS (
          SELECT 1 FROM football.fixture_identity_resolutions hidden
          WHERE hidden.member_fixture_id = c.fixture_id AND hidden.active
            AND (hidden.resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                              'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
                 OR (hidden.resolution_status = 'DUPLICATE_RESOLVED'
                     AND hidden.representative_fixture_id <> hidden.member_fixture_id)))
    ORDER BY c.depth DESC
    LIMIT 1
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_fixture_representative(member_fixture uuid)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
    SELECT s.successor_fixture_id
    FROM football.product_fixture_successors s
    JOIN football.product_fixtures member ON member.fixture_id=s.member_fixture_id
    JOIN football.product_fixtures target ON target.fixture_id=s.successor_fixture_id
    WHERE s.member_fixture_id=member_fixture AND target.identity_status='VERIFIED'
      AND (target.kickoff_at=member.kickoff_at
           OR ((member.kickoff_at AT TIME ZONE 'UTC')::date=(target.kickoff_at AT TIME ZONE 'UTC')::date
               AND ((member.home_team_id,member.away_team_id)
                    =(target.home_team_id,target.away_team_id)
                    OR (football.product_team_merge_at(member.home_team_id,statement_timestamp()),
                        football.product_team_merge_at(member.away_team_id,statement_timestamp()))
                       =(football.product_team_merge_at(target.home_team_id,statement_timestamp()),
                         football.product_team_merge_at(target.away_team_id,statement_timestamp()))))
           OR NOT EXISTS (SELECT 1 FROM unnest(s.resolution_versions) v
                          WHERE v NOT LIKE 'OwnerFixtureDuplicateV1:%'
                            AND v NOT LIKE 'FixtureCrossKickoffV1:%'))
$$;
-- +goose StatementEnd

SELECT football.refresh_fixture_successors(NULL);

-- +goose Down

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_fixture_successor_chain(member_fixture uuid)
RETURNS TABLE (successor_fixture_id uuid, depth integer, resolution_versions text[])
LANGUAGE sql STABLE STRICT AS $$
    WITH RECURSIVE chain(fixture_id, depth, path, versions) AS (
        SELECT member_fixture, 0, ARRAY[member_fixture], ARRAY[]::text[]
        UNION ALL
        SELECT r.representative_fixture_id, c.depth + 1, c.path || r.representative_fixture_id,
               c.versions || r.resolution_version
        FROM chain c
        JOIN football.fixture_identity_resolutions r
          ON r.member_fixture_id = c.fixture_id AND r.active
         AND r.resolution_status = 'DUPLICATE_RESOLVED'
         AND r.representative_fixture_id <> c.fixture_id
        WHERE c.depth < 8 AND NOT r.representative_fixture_id = ANY (c.path)
    )
    SELECT c.fixture_id, c.depth, c.versions
    FROM chain c
    JOIN football.matches member_match ON member_match.id = member_fixture
    JOIN football.matches target_match ON target_match.id = c.fixture_id
    JOIN football.product_fixtures member ON member.fixture_id = member_fixture
    JOIN football.product_fixtures target ON target.fixture_id = c.fixture_id
    WHERE c.depth > 0
      -- Parallel season rows (one competition period stored under several season IDs)
      -- hold the same event at the same kickoff; another kickoff needs the same season.
      -- The same home and away teams on the same UTC day are one match whatever the
      -- kickoff time, season row or competition copy says.
      AND (member_match.season_id = target_match.season_id
           OR member.kickoff_at = target.kickoff_at
           OR ((member.kickoff_at AT TIME ZONE 'UTC')::date = (target.kickoff_at AT TIME ZONE 'UTC')::date
               AND (member.home_team_id, member.away_team_id)
                   = (target.home_team_id, target.away_team_id)))
      AND (football.product_competition_root(member.competition_id)
           = football.product_competition_root(target.competition_id)
           OR ((member.kickoff_at AT TIME ZONE 'UTC')::date = (target.kickoff_at AT TIME ZONE 'UTC')::date
               AND (member.home_team_id, member.away_team_id)
                   = (target.home_team_id, target.away_team_id)))
      AND NOT EXISTS (
          SELECT 1 FROM football.fixture_identity_resolutions hidden
          WHERE hidden.member_fixture_id = c.fixture_id AND hidden.active
            AND (hidden.resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                              'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
                 OR (hidden.resolution_status = 'DUPLICATE_RESOLVED'
                     AND hidden.representative_fixture_id <> hidden.member_fixture_id)))
    ORDER BY c.depth DESC
    LIMIT 1
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_fixture_representative(member_fixture uuid)
RETURNS uuid LANGUAGE sql STABLE STRICT AS $$
    SELECT s.successor_fixture_id
    FROM football.product_fixture_successors s
    JOIN football.product_fixtures member ON member.fixture_id=s.member_fixture_id
    JOIN football.product_fixtures target ON target.fixture_id=s.successor_fixture_id
    WHERE s.member_fixture_id=member_fixture AND target.identity_status='VERIFIED'
      AND (target.kickoff_at=member.kickoff_at
           OR ((member.kickoff_at AT TIME ZONE 'UTC')::date=(target.kickoff_at AT TIME ZONE 'UTC')::date
               AND (member.home_team_id,member.away_team_id)
                   =(target.home_team_id,target.away_team_id))
           OR NOT EXISTS (SELECT 1 FROM unnest(s.resolution_versions) v
                          WHERE v NOT LIKE 'OwnerFixtureDuplicateV1:%'))
$$;
-- +goose StatementEnd

SELECT football.refresh_fixture_successors(NULL);

