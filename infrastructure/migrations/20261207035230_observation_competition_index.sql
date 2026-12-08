-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds an index on provider fixture observations by provider competition and kickoff (#910). Soccerway catalog discovery, archive listings and backfill bounds filter observations by provider_competition_id, which had no index, so each lookup read all 636k rows (about 0.5 s). No column, constraint or function changes."}
-- +goose Up
CREATE INDEX product_provider_fixture_competition_idx
    ON football.product_provider_fixture_observations (provider_code, provider_competition_id, kickoff_at)
    WHERE provider_competition_id IS NOT NULL;

-- +goose Down
DROP INDEX football.product_provider_fixture_competition_idx;
