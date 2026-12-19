-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Widens product_result_recovery_state_provider_code_check to admit soccervital and btfscores alongside fotmob, pitchapi, soccerway, and api_football. Every existing row satisfies the widened check; previous builds behave identically."}
-- +goose Up
ALTER TABLE football.product_result_recovery_state
    DROP CONSTRAINT product_result_recovery_state_provider_code_check,
    ADD CONSTRAINT product_result_recovery_state_provider_code_check
        CHECK (provider_code IN ('fotmob','pitchapi','soccerway','api_football','soccervital','btfscores'));

-- +goose Down
DELETE FROM football.product_result_recovery_state WHERE provider_code IN ('soccervital','btfscores');
ALTER TABLE football.product_result_recovery_state
    DROP CONSTRAINT product_result_recovery_state_provider_code_check,
    ADD CONSTRAINT product_result_recovery_state_provider_code_check
        CHECK (provider_code IN ('fotmob','pitchapi','soccerway','api_football'));
