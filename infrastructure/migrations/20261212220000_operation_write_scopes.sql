-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds one trigger function and row-level AFTER triggers on identity tables. They act only on sessions that set matchforge.write_scope, which no previous build sets, so every existing writer behaves as before. Sessions that set it (fixture-page score refresh, duplicate resolution and date correction) can no longer create competitions, seasons, teams, fixtures or provider mappings."}
-- +goose Up

-- Fixture-page operations declare what they may write. matchforge.write_scope is a
-- session setting:
--   score_only       Refresh scores. Updates scores and statuses of existing fixtures
--                    and records provider evidence. Creates no competition, season,
--                    team, fixture or provider mapping, resolves no identity, and
--                    rehomes or deletes no fixture.
--   no_new_identity  Resolve duplicates, correct dates. May consolidate and move
--                    existing fixtures, but creates no competition, season, team,
--                    fixture, or competition or team mapping.
-- Acquisition and administrative reconciliation (admin Data Sync) never set it.
-- A refused write raises, so the caller's transaction rolls back and the row is
-- reported unresolved instead of being admitted under a new identity.
-- +goose StatementBegin
CREATE FUNCTION football.enforce_operation_write_scope() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    scope text := nullif(current_setting('matchforge.write_scope', true), '');
BEGIN
    IF scope IS NULL THEN
        RETURN NULL;
    END IF;
    IF scope NOT IN ('score_only', 'no_new_identity') THEN
        RAISE EXCEPTION 'unknown matchforge.write_scope %', scope USING ERRCODE = '22023';
    END IF;
    -- TG_ARGV[0]: 'identity' is refused under both scopes, 'score' only under score_only.
    IF TG_ARGV[0] = 'identity' OR scope = 'score_only' THEN
        RAISE EXCEPTION 'WRITE_SCOPE_REFUSED: % may not % %.%', scope, lower(TG_OP),
            TG_TABLE_SCHEMA, TG_TABLE_NAME
            USING ERRCODE = '42501',
                  HINT = 'Identity creation and reconciliation belong to admin data acquisition.';
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

-- AFTER ROW triggers fire only for rows really written, so an
-- INSERT ... ON CONFLICT DO NOTHING that finds the existing row passes.
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.competitions
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('identity');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.product_competitions
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('identity');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.seasons
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('identity');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.teams
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('identity');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.product_teams
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('identity');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.matches
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('identity');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.product_fixtures
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('identity');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.competition_provider_mappings
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('identity');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.team_provider_mappings
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('identity');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.match_provider_mappings
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('score');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.competition_identity_redirects
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('score');
CREATE TRIGGER zz_write_scope AFTER INSERT ON football.fixture_identity_resolutions
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('score');
CREATE TRIGGER zz_write_scope_delete AFTER DELETE ON football.product_fixtures
    FOR EACH ROW EXECUTE FUNCTION football.enforce_operation_write_scope('score');
CREATE TRIGGER zz_write_scope_rehome AFTER UPDATE OF competition_id, home_team_id, away_team_id
    ON football.product_fixtures
    FOR EACH ROW WHEN (OLD.competition_id IS DISTINCT FROM NEW.competition_id
        OR OLD.home_team_id IS DISTINCT FROM NEW.home_team_id
        OR OLD.away_team_id IS DISTINCT FROM NEW.away_team_id)
    EXECUTE FUNCTION football.enforce_operation_write_scope('score');

-- +goose Down
DROP TRIGGER zz_write_scope_rehome ON football.product_fixtures;
DROP TRIGGER zz_write_scope_delete ON football.product_fixtures;
DROP TRIGGER zz_write_scope ON football.fixture_identity_resolutions;
DROP TRIGGER zz_write_scope ON football.competition_identity_redirects;
DROP TRIGGER zz_write_scope ON football.match_provider_mappings;
DROP TRIGGER zz_write_scope ON football.team_provider_mappings;
DROP TRIGGER zz_write_scope ON football.competition_provider_mappings;
DROP TRIGGER zz_write_scope ON football.product_fixtures;
DROP TRIGGER zz_write_scope ON football.matches;
DROP TRIGGER zz_write_scope ON football.product_teams;
DROP TRIGGER zz_write_scope ON football.teams;
DROP TRIGGER zz_write_scope ON football.seasons;
DROP TRIGGER zz_write_scope ON football.product_competitions;
DROP TRIGGER zz_write_scope ON football.competitions;
DROP FUNCTION football.enforce_operation_write_scope();
