-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Creates the team-reconciliation run, outcome and activation audit tables with the existing append-only trigger function; no existing table, row or function changes. The previous build never reads or writes them."}
-- +goose Up

-- One worker pass under ProductTeamMergeAutomationPolicyV1. A DRY_RUN pass only
-- classifies; an APPLY pass may merge, and only when every activation gate passed.
CREATE TABLE football.product_team_reconciliation_runs (
    run_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    policy_version text NOT NULL CHECK (policy_version <> ''),
    mode text NOT NULL CHECK (mode IN ('DRY_RUN', 'APPLY')),
    status text NOT NULL CHECK (status IN (
        'RUNNING', 'COMPLETED', 'BLOCKED', 'STOPPED', 'INTERRUPTED'
    )),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    gates jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(gates) = 'array'),
    summary jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(summary) = 'object'),
    stop_reason text,
    CHECK ((status = 'RUNNING') = (finished_at IS NULL))
);

-- At most one pass runs at a time; the worker also holds an advisory lock.
CREATE UNIQUE INDEX product_team_reconciliation_one_running
    ON football.product_team_reconciliation_runs ((true)) WHERE status = 'RUNNING';

-- Append-only: one row per candidate per pass, recording what was decided and why.
CREATE TABLE football.product_team_reconciliation_outcomes (
    run_id uuid NOT NULL REFERENCES football.product_team_reconciliation_runs (run_id),
    group_key text NOT NULL CHECK (group_key <> ''),
    team_ids uuid[] NOT NULL CHECK (cardinality(team_ids) >= 2),
    survivor_team_id uuid,
    absorbed_team_id uuid,
    outcome text NOT NULL CHECK (outcome IN (
        'ELIGIBLE', 'HELD', 'APPLIED', 'ALREADY_APPLIED', 'FAILED', 'REVERSED', 'DEFERRED'
    )),
    reasons text[] NOT NULL DEFAULT '{}',
    evidence_sha256 text,
    -- The merge or reversal decision written; no foreign key, so the append-only
    -- decision table keeps its own guard as the only one.
    merge_decision_id uuid,
    checks jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(checks) = 'object'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, group_key, outcome),
    CHECK ((survivor_team_id IS NULL) = (absorbed_team_id IS NULL)),
    CHECK (outcome NOT IN ('APPLIED', 'ALREADY_APPLIED', 'REVERSED')
           OR merge_decision_id IS NOT NULL)
);
CREATE INDEX product_team_reconciliation_outcomes_by_team
    ON football.product_team_reconciliation_outcomes USING gin (team_ids);

-- Append-only owner switch. The latest row decides whether APPLY passes may merge.
CREATE TABLE football.product_team_reconciliation_activations (
    activation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    policy_version text NOT NULL CHECK (policy_version <> ''),
    active boolean NOT NULL,
    approval_reference text NOT NULL CHECK (approval_reference <> ''),
    sync_prevention_deployed_at timestamptz,
    gates jsonb NOT NULL CHECK (jsonb_typeof(gates) = 'array'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (NOT active OR sync_prevention_deployed_at IS NOT NULL)
);

CREATE TRIGGER product_team_reconciliation_outcomes_append_only
    BEFORE UPDATE OR DELETE ON football.product_team_reconciliation_outcomes
    FOR EACH ROW EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER product_team_reconciliation_activations_append_only
    BEFORE UPDATE OR DELETE ON football.product_team_reconciliation_activations
    FOR EACH ROW EXECUTE FUNCTION football.reject_dependency_lineage_mutation();

-- +goose Down

DROP TABLE football.product_team_reconciliation_activations;
DROP TABLE football.product_team_reconciliation_outcomes;
DROP TABLE football.product_team_reconciliation_runs;
