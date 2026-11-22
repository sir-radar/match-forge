-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Widens the result recovery state provider check to admit soccerway (#492). Every existing row satisfies the new check; previous builds never write soccerway rows, so they behave as before."}
-- +goose Up
-- Soccerway joins scheduled result recovery (#492); its per-fixture outcomes are
-- recorded like every other recovery provider's.
ALTER TABLE football.product_result_recovery_state
    DROP CONSTRAINT product_result_recovery_state_provider_code_check,
    ADD CONSTRAINT product_result_recovery_state_provider_code_check
        CHECK (provider_code IN ('fotmob','pitchapi','soccerway','api_football'));

-- +goose Down
-- Soccerway recovery state is scheduling state, rebuilt by the next run; retained
-- Soccerway evidence, mappings and decisions are kept.
DELETE FROM football.product_result_recovery_state WHERE provider_code = 'soccerway';
ALTER TABLE football.product_result_recovery_state
    DROP CONSTRAINT product_result_recovery_state_provider_code_check,
    ADD CONSTRAINT product_result_recovery_state_provider_code_check
        CHECK (provider_code IN ('fotmob','pitchapi','api_football'));
