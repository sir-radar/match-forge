-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Lets product_team_merge_decisions record ProductTeamNativeContinuityMergeV1 merges (AUTHORIZE_EVIDENCE_VERIFIED_TEAM_IDENTITY_RECONCILIATION_V1): the contract CHECK accepts a third value; the validation trigger already requires evidence of the row's own contract with a passed gate. The previous build writes only the two existing contracts, which still pass; no row changes."}
-- +goose Up

-- A team a re-pointed provider mapping left disconnected merges into the one team
-- every native it had now resolves to (docs/architecture/provider-integrity-center.md,
-- IDENTITY_ORPHANED_TEAM_IDS_AFTER_CROSSWALK_CHANGE). Every other guard (identity
-- fence, ordering, no chains, append-only, reversal) is unchanged.
ALTER TABLE football.product_team_merge_decisions
    DROP CONSTRAINT product_team_merge_decisions_contract_check,
    ADD CONSTRAINT product_team_merge_decisions_contract_check
        CHECK (contract IN ('ProductTeamMergeV1', 'ProductTeamContinuityMergeV1',
                            'ProductTeamNativeContinuityMergeV1'));

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.product_team_merge_decisions
               WHERE contract = 'ProductTeamNativeContinuityMergeV1') THEN
        RAISE EXCEPTION 'native continuity merge decisions are recorded; roll forward';
    END IF;
END $$;
-- +goose StatementEnd
ALTER TABLE football.product_team_merge_decisions
    DROP CONSTRAINT product_team_merge_decisions_contract_check,
    ADD CONSTRAINT product_team_merge_decisions_contract_check
        CHECK (contract IN ('ProductTeamMergeV1', 'ProductTeamContinuityMergeV1'));
