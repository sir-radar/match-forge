-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds four non-unique partial B-tree indexes to eliminate sequential scans and GiST lookups on /v1/fixtures day queries (product_forecasts.supersedes_forecast_id, product_provider_fixture_observations finished REGULATION_90 rows, product_read_reports INTERPRETATION/LATEST rows, and active match_provider_mappings by provider_id/provider_match_id). Every existing read and write behaves identically."}
-- +goose Up

CREATE INDEX IF NOT EXISTS product_forecasts_supersedes_idx
    ON football.product_forecasts (supersedes_forecast_id)
    WHERE supersedes_forecast_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS product_provider_fixture_finished_reg90_idx
    ON football.product_provider_fixture_observations (
        canonical_fixture_id,
        provider_code,
        last_fetched_at DESC,
        observed_at DESC,
        observation_id DESC
    )
    WHERE canonical_fixture_id IS NOT NULL
      AND canonical_status = 'FINISHED'
      AND result_score_basis = 'REGULATION_90'
      AND home_score IS NOT NULL
      AND away_score IS NOT NULL;

CREATE INDEX IF NOT EXISTS product_read_reports_interpretation_latest_idx
    ON football.product_read_reports (scope_id, registered_at DESC, input_sha256)
    WHERE report_kind = 'INTERPRETATION' AND horizon = 'LATEST';

CREATE INDEX IF NOT EXISTS match_provider_mappings_active_provider_match_idx
    ON football.match_provider_mappings (provider_match_id, provider_id)
    INCLUDE (match_id, mapping_method, mapping_confidence)
    WHERE valid_to IS NULL;

-- +goose Down

DROP INDEX IF EXISTS football.match_provider_mappings_active_provider_match_idx;
DROP INDEX IF EXISTS football.product_read_reports_interpretation_latest_idx;
DROP INDEX IF EXISTS football.product_provider_fixture_finished_reg90_idx;
DROP INDEX IF EXISTS football.product_forecasts_supersedes_idx;
