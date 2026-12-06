package app

import (
	"context"
	"errors"
	"github.com/jackc/pgx/v5/pgxpool"
	"testing"

	"github.com/jackc/pgx/v5/pgconn"
)

func TestProductStableIDMatchesPython(t *testing.T) {
	// football.product.domain.stable_id("provider", "official_example_fa")
	if got := productStableID("provider", "official_example_fa"); got != "3b30a842-9d2e-5a19-a9ae-902164ec7386" {
		t.Fatalf("stable id = %s", got)
	}
	if got := productStableID("provider", "  Official_Example_FA "); got != "3b30a842-9d2e-5a19-a9ae-902164ec7386" {
		t.Fatalf("normalized stable id = %s", got)
	}
}

// activateOfficialScope records the owner's activation event, then admits the provider.
func activateOfficialScope(t *testing.T, pool *pgxpool.Pool, publisher, scope, to string) error {
	t.Helper()
	ctx := context.Background()
	transaction, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = transaction.Rollback(ctx) }()
	// The harness gives new providers the rollout baseline; this test needs a real new provider.
	if _, err = transaction.Exec(ctx, `SET LOCAL matchforge.test_provider_onboarding = 'strict'`); err != nil {
		t.Fatal(err)
	}
	if err = recordOfficialEvent(ctx, transaction, publisher, scope, "ADMIT", "EXTRACTABLE", to, "OWNER", "test", map[string]any{}); err != nil {
		t.Fatal(err)
	}
	if err = admitOfficialProvider(ctx, transaction, publisher, scope, to); err != nil {
		return err
	}
	return transaction.Commit(ctx)
}

func TestDatabaseOfficialActivationAdmitsItsProvider(t *testing.T) {
	pool := servingDatabasePool(t)
	publisher, _ := seedEditableSource(t, pool)
	code := officialProviderCode(publisher)
	activate := func(scope, to string) error {
		t.Helper()
		return activateOfficialScope(t, pool, publisher, scope, to)
	}
	if err := activate("womens", "ADMITTED"); err != nil {
		t.Fatalf("first activation: %v", err)
	}
	if got := queryString(t, pool, `SELECT id::text FROM football.providers WHERE code=$1`, code); got != productStableID("provider", code) {
		t.Fatalf("provider id %s", got)
	}
	decision := `SELECT d.state||'|'||d.canonical_level||'|'||d.model_input_level||'|'||d.cause||'|'||
		(d.evidence->>'official_source_event_id' = (SELECT max(event_id)::text FROM football.official_source_events
		 WHERE publisher_code=$2 AND to_status='ADMITTED'))::text
		FROM football.provider_admission_decisions d
		WHERE d.provider_code=$1 AND d.kind='TRUST' AND d.scope_kind='PROVIDER'
		ORDER BY d.control_seq DESC LIMIT 1`
	if got := queryString(t, pool, decision, code, publisher); got != "CONDITIONAL|FULL|FULL|OPERATIONAL|true" {
		t.Fatalf("activation decision: %s", got)
	}
	trustDecisions := `SELECT count(*) FROM football.provider_admission_decisions WHERE provider_code=$1 AND kind='TRUST'`
	before := queryInt(t, pool, trustDecisions, code)
	if err := activate("mens", "ENABLED"); err != nil {
		t.Fatalf("later activation: %v", err)
	}
	if after := queryInt(t, pool, trustDecisions, code); after != before {
		t.Fatalf("a later activation recorded %d more decisions", after-before)
	}
	var pgError *pgconn.PgError
	if err := activate("womens", "PAUSED"); !errors.As(err, &pgError) || pgError.Code != "22023" {
		t.Fatalf("a pause is not an activation: %v", err)
	}
	requireActivationNeedsOwnerEvent(t, pool, publisher)
}

func requireActivationNeedsOwnerEvent(t *testing.T, pool *pgxpool.Pool, publisher string) {
	t.Helper()
	ctx := context.Background()
	transaction, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = transaction.Rollback(ctx) }()
	var pgError *pgconn.PgError
	if err = admitOfficialProvider(ctx, transaction, publisher, "mens", "ADMITTED"); !errors.As(err, &pgError) || pgError.Code != "MFP03" {
		t.Fatalf("an activation without its owner event: %v", err)
	}
}
