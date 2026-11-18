-- +goose Up
-- A restore-verification run (scripts/backup_recovery.py verify-restore) creates a
-- full copy of the operating database and drops it in a finally block, which a
-- killed process never reaches. The run now registers that database as a
-- TEST_DATABASE owned by the verifying process, so the five-hour cleanup can drop
-- it once that process has verifiably exited.

ALTER TABLE football.storage_lifecycle_resources
 DROP CONSTRAINT storage_lifecycle_resources_owner_kind_check,
 ADD CONSTRAINT storage_lifecycle_resources_owner_kind_check
  CHECK (owner_kind IN ('INTEGRATION_HARNESS','HARNESS_CHILD','WORKTREE_DISCOVERY','POLICY_PATH',
   'RESTORE_VERIFICATION'));

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN RAISE EXCEPTION 'storage lifecycle history requires a forward migration'; END $$;
-- +goose StatementEnd
