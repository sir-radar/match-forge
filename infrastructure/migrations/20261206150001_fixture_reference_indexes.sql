-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Builds the four missing indexes on fixture references (#883): product_provider_mapping_decisions.candidate_fixture_id (1.8 GB table), event_catalog.match_id, team_elo_history.match_id and post_match_evaluation_inputs.fixture_id. Without them deleting any fixture row scans those tables, and retention checks cannot verify those references. The release agent applies migrations with writers fenced and the API stopped, so a plain build in the migration's transaction blocks nothing a concurrent build would spare, and the restored-copy rehearsal can time it (it cannot rehearse NO TRANSACTION migrations). No row or existing object changes."}
-- +goose Up

CREATE INDEX IF NOT EXISTS product_provider_mapping_decisions_candidate_fixture
    ON football.product_provider_mapping_decisions (candidate_fixture_id)
    WHERE candidate_fixture_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS event_catalog_match ON football.event_catalog (match_id)
    WHERE match_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS team_elo_history_match ON football.team_elo_history (match_id);

CREATE INDEX IF NOT EXISTS post_match_evaluation_inputs_fixture
    ON football.post_match_evaluation_inputs (fixture_id);

-- +goose Down

DROP INDEX IF EXISTS football.post_match_evaluation_inputs_fixture;
DROP INDEX IF EXISTS football.team_elo_history_match;
DROP INDEX IF EXISTS football.event_catalog_match;
DROP INDEX IF EXISTS football.product_provider_mapping_decisions_candidate_fixture;
