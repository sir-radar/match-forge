-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Builds, CONCURRENTLY and outside a transaction, the four missing indexes on fixture references (#883): product_provider_mapping_decisions.candidate_fixture_id (3.7 GB table), event_catalog.match_id, team_elo_history.match_id and post_match_evaluation_inputs.fixture_id. Without them deleting any fixture row scans those tables, and retention checks cannot verify those references. Concurrent builds take no lock that blocks reads or writes; a failed build leaves an INVALID index that IF NOT EXISTS would keep, so each statement drops one first. No row or existing object changes."}
-- +goose NO TRANSACTION
-- +goose Up

DROP INDEX CONCURRENTLY IF EXISTS football.product_provider_mapping_decisions_candidate_fixture;
CREATE INDEX CONCURRENTLY product_provider_mapping_decisions_candidate_fixture
    ON football.product_provider_mapping_decisions (candidate_fixture_id)
    WHERE candidate_fixture_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS football.event_catalog_match;
CREATE INDEX CONCURRENTLY event_catalog_match ON football.event_catalog (match_id)
    WHERE match_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS football.team_elo_history_match;
CREATE INDEX CONCURRENTLY team_elo_history_match ON football.team_elo_history (match_id);

DROP INDEX CONCURRENTLY IF EXISTS football.post_match_evaluation_inputs_fixture;
CREATE INDEX CONCURRENTLY post_match_evaluation_inputs_fixture
    ON football.post_match_evaluation_inputs (fixture_id);

-- +goose Down

DROP INDEX CONCURRENTLY IF EXISTS football.post_match_evaluation_inputs_fixture;
DROP INDEX CONCURRENTLY IF EXISTS football.team_elo_history_match;
DROP INDEX CONCURRENTLY IF EXISTS football.event_catalog_match;
DROP INDEX CONCURRENTLY IF EXISTS football.product_provider_mapping_decisions_candidate_fixture;
