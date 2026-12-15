-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds SAME_IDENTITY to the allowed methods of football.rivalry_team_bindings. The constraint only widens, so every stored row and every value the previous build writes (NAME_COUNTRY, NAME_VARIANT_MEETING, ADMIN, DISCOVERY_SOURCE) stays valid. No row changes."}
-- +goose Up
-- A team linked because a merge or settled duplicate fixtures prove it is a club
-- that already has a linked team (football.rivalries.identity).
ALTER TABLE football.rivalry_team_bindings DROP CONSTRAINT rivalry_team_bindings_method_check;
ALTER TABLE football.rivalry_team_bindings ADD CONSTRAINT rivalry_team_bindings_method_check
    CHECK (method IN ('NAME_COUNTRY', 'NAME_VARIANT_MEETING', 'SAME_IDENTITY', 'ADMIN', 'DISCOVERY_SOURCE'));

-- +goose Down
DELETE FROM football.rivalry_team_bindings WHERE method = 'SAME_IDENTITY';
ALTER TABLE football.rivalry_team_bindings DROP CONSTRAINT rivalry_team_bindings_method_check;
ALTER TABLE football.rivalry_team_bindings ADD CONSTRAINT rivalry_team_bindings_method_check
    CHECK (method IN ('NAME_COUNTRY', 'NAME_VARIANT_MEETING', 'ADMIN', 'DISCOVERY_SOURCE'));
