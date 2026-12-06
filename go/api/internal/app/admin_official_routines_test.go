package app

import (
	"context"
	"testing"

	"github.com/jackc/pgx/v5/pgxpool"
)

// V3 R13: Admin proposals and lifecycle actions write the worker-owned registry only
// through owner routines; the stored rows and audit events are what Admin wrote before.
func TestServingDatabaseOfficialProposalAndActionsUseOwnerRoutines(t *testing.T) {
	pool := servingDatabasePool(t)
	publisher, domain := seedEditableSource(t, pool)
	assertOfficialProposalsUseRoutines(t, pool, publisher, domain)
	assertOfficialActionsUseRoutines(t, pool, publisher, domain)
}

func assertOfficialProposalsUseRoutines(t *testing.T, pool *pgxpool.Pool, publisher, domain string) {
	t.Helper()
	ctx := context.Background()
	created := publisher + "_new"
	transaction, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = transaction.Rollback(ctx) }()
	proposal := officialProposal{PublisherName: "New FA", Website: "https://new." + domain + "/", Region: "ASIA",
		CountryCode: "BT", OwnershipEvidenceURLs: []string{"https://new." + domain + "/about"}, ScopeName: "Cup",
		URL: "https://new." + domain + "/cup/", Gender: "MEN", EvidenceURLs: []string{"https://new." + domain + "/cup/"}}
	plan := officialPlan{PublisherAction: "CREATE", PublisherCode: created, ScopeCode: "cup", CanonicalDomain: "new." + domain}
	if err = insertOfficialProposal(ctx, transaction, proposal, plan, "OWNER"); err != nil {
		t.Fatal(err)
	}
	extra := officialProposal{ScopeName: "Shield", URL: "https://new." + domain + "/shield/",
		OwnershipEvidenceURLs: []string{"https://new." + domain + "/statutes"}}
	if err = insertOfficialProposal(ctx, transaction, extra, officialPlan{PublisherCode: created, ScopeCode: "shield"}, "OWNER"); err != nil {
		t.Fatal(err)
	}
	if err = transaction.Commit(ctx); err != nil {
		t.Fatal(err)
	}
	if got := queryString(t, pool, `SELECT origin||'|'||array_to_string(ARRAY(SELECT unnest(ownership_evidence_urls) ORDER BY 1),',')
		FROM football.official_source_publishers WHERE publisher_code=$1`, created); got !=
		"ADMIN|https://new."+domain+"/about,https://new."+domain+"/statutes" {
		t.Fatalf("publisher: %s", got)
	}
	if got := queryInt(t, pool, `SELECT count(*) FROM football.official_source_scopes
		WHERE publisher_code=$1 AND status='INSPECTION_REQUIRED' AND reason_code='ADMIN_PROPOSAL' AND origin='ADMIN'`, created); got != 2 {
		t.Fatalf("proposed scopes: %d", got)
	}
}

func assertOfficialActionsUseRoutines(t *testing.T, pool *pgxpool.Pool, publisher, domain string) {
	t.Helper()
	ctx := context.Background()
	store := NewPostgresProductStore(pool)
	act := func(action string, revision int, input officialActionInput) string {
		t.Helper()
		input.Action, input.Revision = action, revision
		status, err := store.applyOfficialAction(ctx, publisher, "womens", input, officialTransitions[action].to, "OWNER")
		if err != nil {
			t.Fatalf("%s: %v", action, err)
		}
		return status
	}
	if status := act("timezone", 1, officialActionInput{KickoffTimezone: "Asia/Thimphu", TimezoneAuthority: "FA",
		TimezoneEvidenceURL: "https://" + domain + "/tz"}); status != "ADAPTER_REQUIRED" {
		t.Fatalf("timezone: %s", status)
	}
	if status := act("map", 2, officialActionInput{SeasonLabel: "2026", EvidenceURLs: []string{"https://" + domain + "/map"}}); status != "ADAPTER_REQUIRED" {
		t.Fatalf("map: %s", status)
	}
	if status := act("reject", 3, officialActionInput{Note: "not official"}); status != "REJECTED" {
		t.Fatalf("reject: %s", status)
	}
	if _, err := store.applyOfficialAction(ctx, publisher, "womens", officialActionInput{Action: "reopen", Revision: 3},
		"INSPECTION_REQUIRED", "OWNER"); err != errOfficialConflict {
		t.Fatalf("stale revision accepted: %v", err)
	}
	row := queryString(t, pool, `SELECT status||'|'||revision||'|'||kickoff_timezone||'|'||season_label||'|'||
		(kickoff_timezone_evidence ? 'recorded_at')::text
		FROM football.official_source_scopes WHERE publisher_code=$1 AND scope_code='womens'`, publisher)
	if row != "REJECTED|4|Asia/Thimphu|2026|true" {
		t.Fatalf("scope: %s", row)
	}
	if got := queryString(t, pool, `SELECT string_agg(action, ',' ORDER BY event_id) FROM football.official_source_events
		WHERE publisher_code=$1 AND scope_code='womens'`, publisher); got != "KICKOFF_TIMEZONE_SET,MAP,REJECT" {
		t.Fatalf("events: %s", got)
	}
}
