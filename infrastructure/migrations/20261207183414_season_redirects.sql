-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Canonical season identity (#941): adds football.season_redirects (empty; filled by the R08 worker's CanonicalSeasonIdentityV1 reconciliation) and football.product_season_root(uuid), and product_fixture_successor_chain compares season roots instead of raw season rows. With no redirects every root is the row itself, so behaviour is unchanged until reconciliation records proven equivalent rows. No source row is rewritten; signatures unchanged."}
-- +goose Up

-- One real season stored under several season rows (a provider's own label spelling:
-- "2025", "2025-26", "2025-2026") points at one canonical row. Only proven equivalent
-- rows of one competition root are redirected; the redirect is flattened (a target is
-- never itself redirected), so a root is one lookup.
CREATE TABLE football.season_redirects (
    source_season_id uuid PRIMARY KEY REFERENCES football.seasons (id),
    target_season_id uuid NOT NULL REFERENCES football.seasons (id),
    competition_root uuid NOT NULL,
    season_key text NOT NULL CHECK (season_key <> ''),
    policy_version text NOT NULL CHECK (policy_version <> ''),
    evidence jsonb NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK (source_season_id <> target_season_id)
);

CREATE INDEX season_redirects_target_idx ON football.season_redirects (target_season_id);

-- +goose StatementBegin
CREATE FUNCTION football.product_season_root(season uuid)
RETURNS uuid LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT coalesce((SELECT r.target_season_id FROM football.season_redirects r
                     WHERE r.source_season_id = season), season)
$$;
-- +goose StatementEnd

GRANT EXECUTE ON FUNCTION football.product_season_root(uuid) TO PUBLIC;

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
      -- hold the same event at the same kickoff; another kickoff needs the same season,
      -- compared through football.season_redirects (CanonicalSeasonIdentityV1).
      -- The same home and away teams on the same UTC day are one match whatever the
      -- kickoff time, season row or competition copy says; teams compare by canonical
      -- identity, so a copy listed under a merged-away team identity is the same match.
      AND (football.product_season_root(member_match.season_id)
           = football.product_season_root(target_match.season_id)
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

DROP FUNCTION football.product_season_root(uuid);
DROP TABLE football.season_redirects;
