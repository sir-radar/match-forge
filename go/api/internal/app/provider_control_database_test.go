package app

import (
	"context"
	"testing"

	"github.com/jackc/pgx/v5/pgxpool"
)

// providerBaselineSQL appends the rollout baseline (CONDITIONAL, canonical and model
// input FULL) that migration 20261203075145 gave every provider registered before it.
const providerBaselineSQL = `
WITH provider AS (
    SELECT code, control_seq FROM football.providers WHERE code = $1 FOR NO KEY UPDATE
), decision AS (
    INSERT INTO football.provider_admission_decisions (
        provider_code, kind, channel, scope_kind, scope_value, state, canonical_level,
        model_input_level, cause, origin, actor, reason, evidence, previous_decision_id,
        expected_control_seq, control_seq, effective_before, effective_after)
    SELECT provider.code, 'TRUST', 'ALL', 'PROVIDER', '*', 'CONDITIONAL', 'FULL', 'FULL',
           'BASELINE', 'MIGRATION', 'test:rollout-baseline',
           'Test fixture: admitted as at the provider control rollout.',
           '{"basis": "test fixture rollout baseline"}',
           (SELECT d.decision_id FROM football.provider_admission_decisions d
            WHERE d.provider_code = provider.code AND d.kind = 'TRUST'
              AND d.scope_kind = 'PROVIDER'
            ORDER BY d.control_seq DESC NULLS LAST, d.decided_at DESC LIMIT 1),
           provider.control_seq,
           nextval('football.provider_control_seq'),
           football.provider_permission_summary(provider.code),
           football.provider_permission_summary(provider.code, jsonb_build_object(
               'provider_code', provider.code, 'kind', 'TRUST', 'channel', 'ALL',
               'scope_kind', 'PROVIDER', 'scope_value', '*', 'state', 'CONDITIONAL',
               'canonical_level', 'FULL', 'model_input_level', 'FULL'))
    FROM provider
    RETURNING control_seq
)
UPDATE football.providers SET control_seq = decision.control_seq
FROM decision WHERE code = $1`

// admitTestProvider gives a test provider the rollout baseline. A provider registered
// after the provider control rollout starts at canonical STAGING_ONLY and no runtime
// path can raise it before assessments exist, so a disposable test database recreates
// the production state with triggers suspended, as the rollout itself appended it.
func admitTestProvider(t *testing.T, pool *pgxpool.Pool, code string) {
	t.Helper()
	ctx := context.Background()
	transaction, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = transaction.Rollback(ctx) }()
	if _, err := transaction.Exec(ctx, `SET LOCAL session_replication_role = replica`); err != nil {
		t.Fatal(err)
	}
	if _, err := transaction.Exec(ctx, providerBaselineSQL, code); err != nil {
		t.Fatal(err)
	}
	if err := transaction.Commit(ctx); err != nil {
		t.Fatal(err)
	}
}
