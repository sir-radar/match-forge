-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds one covering index on product_provider_mapping_decisions. No data, column or function changes; every build reads the same rows, only faster."}
-- +goose Up
-- V3 R12: the Resolution overview finds each native's latest decision by a
-- skip-scan (155,855 probes on the operating database). The existing index
-- lacks decision_id and every selected column, so each probe sorted and read
-- the 1.7 GB heap and the fixtures section hit its 15 s limit. This index
-- matches the ORDER BY and covers the columns, so each probe is index-only.
CREATE INDEX product_provider_mapping_latest_idx
    ON football.product_provider_mapping_decisions
       (provider_code, provider_match_id, observed_at DESC, decision_id DESC)
    INCLUDE (disposition, candidate_fixture_id, source_snapshot_id, created_at, reason);

-- +goose Down
DROP INDEX football.product_provider_mapping_latest_idx;
