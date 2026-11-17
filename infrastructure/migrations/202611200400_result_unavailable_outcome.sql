-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Constraint DDL only: widens the result-recovery outcome check with RESULT_UNAVAILABLE; no rows change. Declared DATA_MUTATION because DROP CONSTRAINT matches the release SQL inspector."}
-- +goose Up
-- Bounded result recovery. A fixture still missing a result 14 days after kickoff,
-- whose provider returned no final or refused the date under its plan, records
-- RESULT_UNAVAILABLE. It stays a recovery candidate for review, is never given a
-- score, and is checked again only for an operator request, a new exact mapping or a
-- newer identity decision (football.product.result_recovery.RECOVERY_HORIZON).
-- The previous build never writes the new value and accepts every existing one.
ALTER TABLE football.product_result_recovery_state
    DROP CONSTRAINT product_result_recovery_state_outcome_check;
ALTER TABLE football.product_result_recovery_state
    ADD CONSTRAINT product_result_recovery_state_outcome_check CHECK (outcome IN (
        'RECOVERED','CORRECTED','VERIFIED_UNCHANGED','NOT_RETURNED','NOT_YET_PUBLISHED',
        'SCORE_BASIS_UNAVAILABLE','IDENTITY_UNRESOLVED','RESULT_CONFLICT',
        'QUALIFICATION_FAILED','PROVIDER_UNAVAILABLE','PROVIDER_RATE_LIMITED',
        'RESULT_UNAVAILABLE'
    ));

-- +goose Down
-- Rows already marked RESULT_UNAVAILABLE must be rechecked (manual recovery) first.
ALTER TABLE football.product_result_recovery_state
    DROP CONSTRAINT product_result_recovery_state_outcome_check;
ALTER TABLE football.product_result_recovery_state
    ADD CONSTRAINT product_result_recovery_state_outcome_check CHECK (outcome IN (
        'RECOVERED','CORRECTED','VERIFIED_UNCHANGED','NOT_RETURNED','NOT_YET_PUBLISHED',
        'SCORE_BASIS_UNAVAILABLE','IDENTITY_UNRESOLVED','RESULT_CONFLICT',
        'QUALIFICATION_FAILED','PROVIDER_UNAVAILABLE','PROVIDER_RATE_LIMITED'
    ));
