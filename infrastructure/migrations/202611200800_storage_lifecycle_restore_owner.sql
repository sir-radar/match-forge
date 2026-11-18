-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Constraint DDL only: widens the storage lifecycle owner_kind check with RESTORE_VERIFICATION; no rows change. The previous build never writes the new value, and its cleanup treats any non-HARNESS_CHILD test database record the same way."}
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
-- Lifecycle rows are retained, so this fails while any RESTORE_VERIFICATION row
-- exists; such a history needs a forward migration instead.
ALTER TABLE football.storage_lifecycle_resources
 DROP CONSTRAINT storage_lifecycle_resources_owner_kind_check,
 ADD CONSTRAINT storage_lifecycle_resources_owner_kind_check
  CHECK (owner_kind IN ('INTEGRATION_HARNESS','HARNESS_CHILD','WORKTREE_DISCOVERY','POLICY_PATH'));
