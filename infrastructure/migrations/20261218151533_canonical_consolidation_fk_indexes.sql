-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds non-unique foreign-key indexes on event_observations, fixture_identity_resolutions, matches, and product_fixtures to eliminate sequential scans during canonical identity consolidation and deletes."}
-- +goose Up
CREATE INDEX IF NOT EXISTS event_observations_team_id_idx
    ON football.event_observations (team_id)
    WHERE team_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS event_observations_possession_team_id_idx
    ON football.event_observations (possession_team_id)
    WHERE possession_team_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS fixture_identity_resolutions_selected_comp_idx
    ON football.fixture_identity_resolutions (selected_competition_id)
    WHERE selected_competition_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS matches_competition_id_idx
    ON football.matches (competition_id);

CREATE INDEX IF NOT EXISTS product_fixtures_competition_id_idx
    ON football.product_fixtures (competition_id);

-- +goose Down
DROP INDEX IF EXISTS football.product_fixtures_competition_id_idx;
DROP INDEX IF EXISTS football.matches_competition_id_idx;
DROP INDEX IF EXISTS football.fixture_identity_resolutions_selected_comp_idx;
DROP INDEX IF EXISTS football.event_observations_possession_team_id_idx;
DROP INDEX IF EXISTS football.event_observations_team_id_idx;
