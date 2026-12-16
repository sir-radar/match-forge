-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds three non-unique indexes to eliminate sequential scans in Resolution Center overview and list queries (native_latest_mapping_decisions open partial index, product_fixtures non-verified partial index, and product_identity_admissions latest-by-mapping index). Every existing read and write behaves identically."}
-- +goose Up

CREATE INDEX IF NOT EXISTS native_latest_mapping_decisions_open_idx
    ON football.native_latest_mapping_decisions (provider_code, provider_match_id)
    WHERE disposition IN ('REVIEW_REQUIRED', 'CONTRADICTORY');

CREATE INDEX IF NOT EXISTS product_fixtures_non_verified_idx
    ON football.product_fixtures (fixture_id)
    WHERE identity_status <> 'VERIFIED';

CREATE INDEX IF NOT EXISTS product_identity_admissions_mapping_latest_idx
    ON football.product_identity_admissions (entity_type, mapping_id, decided_at DESC, decision_id DESC);

-- +goose Down

DROP INDEX IF EXISTS football.product_identity_admissions_mapping_latest_idx;
DROP INDEX IF EXISTS football.product_fixtures_non_verified_idx;
DROP INDEX IF EXISTS football.native_latest_mapping_decisions_open_idx;
