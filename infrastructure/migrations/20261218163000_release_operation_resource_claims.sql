-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds standalone football.release_operation_resource_claims table for distributed conflict-aware post-deployment operation resource locking and lease recovery."}
-- +goose Up

CREATE TABLE IF NOT EXISTS football.release_operation_resource_claims (
    resource_name text NOT NULL CHECK (btrim(resource_name) <> ''),
    operation_id text NOT NULL CHECK (btrim(operation_id) <> ''),
    execution_token uuid NOT NULL,
    claim_mode text NOT NULL CHECK (claim_mode IN ('READ', 'WRITE')),
    owner_pid integer NOT NULL CHECK (owner_pid > 0),
    owner_host text NOT NULL CHECK (btrim(owner_host) <> ''),
    acquired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    heartbeat_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_expires_at timestamptz NOT NULL,
    PRIMARY KEY (resource_name, operation_id)
);

CREATE INDEX IF NOT EXISTS idx_release_op_claims_operation_id
    ON football.release_operation_resource_claims (operation_id);

CREATE INDEX IF NOT EXISTS idx_release_op_claims_lease_expires
    ON football.release_operation_resource_claims (lease_expires_at);

-- +goose Down

DROP TABLE IF EXISTS football.release_operation_resource_claims;
