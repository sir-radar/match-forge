package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func editState() officialSourceState {
	return officialSourceState{
		PublisherName: "Bhutan Football Federation", Website: "https://bhutanfootball.org/", Region: "ASIA", CountryCode: "bt",
		Name: "Bhutan Women's National League", Gender: "WOMEN", CompetitionType: "LEAGUE", AgeCategory: "SENIOR",
		Resources: []officialResourceLink{{URL: "https://BhutanFootball.org:443/bob-bhutan-womens-national-league/", Role: "STANDINGS", Primary: true}},
	}
}

func TestOfficialSourceStateNormalizesAndRefusesUnsafeValues(t *testing.T) {
	state := editState()
	state.EvidenceURLs = []string{"https://bhutanfootball.org/bob-bhutan-womens-national-league/", " https://bhutanfootball.org/ "}
	if err := state.normalize(); err != nil {
		t.Fatal(err)
	}
	if state.Resources[0].URL != "https://bhutanfootball.org/bob-bhutan-womens-national-league/" || state.CountryCode != "BT" {
		t.Fatalf("not canonical: %+v", state)
	}
	if len(state.EvidenceURLs) != 1 || state.EvidenceURLs[0] != "https://bhutanfootball.org/" {
		t.Fatalf("a resource URL must not repeat as evidence: %v", state.EvidenceURLs)
	}
	cases := map[string]func(*officialSourceState){
		"Use a public HTTPS URL": func(s *officialSourceState) { s.Resources[0].URL = "http://bhutanfootball.org/" },
		"not an IP address":      func(s *officialSourceState) { s.Resources[0].URL = "https://10.0.0.1/feed" },
		"Use a public DNS":       func(s *officialSourceState) { s.Resources[0].URL = "https://intranet.local/feed" },
		"credentials":            func(s *officialSourceState) { s.Resources[0].URL = "https://user:pw@bhutanfootball.org/" },
		"exactly one resource as": func(s *officialSourceState) {
			s.Resources = append(s.Resources, officialResourceLink{URL: "https://bhutanfootball.org/x", Role: "ARCHIVE", Primary: true})
		},
		"listed twice": func(s *officialSourceState) {
			s.Resources = append(s.Resources, officialResourceLink{URL: s.Resources[0].URL, Role: "ARCHIVE"})
		},
		"Choose a purpose": func(s *officialSourceState) { s.Resources[0].Role = "FEED" },
		"version 1":        func(s *officialSourceState) { s.Extraction = json.RawMessage(`{"version":2}`) },
		"Map date, home and away": func(s *officialSourceState) {
			s.Extraction = json.RawMessage(`{"version":1,"columns":{"date":"Date"},"date_formats":["%d/%m/%Y"]}`)
		},
		"IANA timezone":            func(s *officialSourceState) { s.KickoffTimezone = "BST" },
		"Name the authority":       func(s *officialSourceState) { s.KickoffTimezone = "Asia/Thimphu" },
		"Gender must be":           func(s *officialSourceState) { s.Gender = "female" },
		"between 1 and 10":         func(s *officialSourceState) { s.Resources = nil },
		"Enter the publisher name": func(s *officialSourceState) { s.PublisherName = " " },
	}
	for want, mutate := range cases {
		state := editState()
		mutate(&state)
		if err := state.normalize(); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: got %v", want, err)
		}
	}
}

func TestOfficialDeriveResourcesKeepsPrimaryAndRecordedRoles(t *testing.T) {
	links, evidence := officialDeriveResources("https://a.org/feed", []string{"FIXTURE_SCHEDULE", "MATCH_RESULTS"},
		[]string{"https://a.org/feed", "https://a.org/about"}, nil)
	if len(links) != 1 || links[0].Role != "FIXTURES_AND_RESULTS" || !links[0].Primary || len(evidence) != 1 {
		t.Fatalf("catalog derivation: %+v %v", links, evidence)
	}
	// A worker switch to another URL keeps that URL as primary; a removed link is dropped.
	recorded := json.RawMessage(`[{"url":"https://a.org/old","role":"ANNOUNCEMENT","primary":true},{"url":"https://a.org/feed","role":"MATCH_RESULTS","primary":false},{"url":"https://a.org/gone","role":"ARCHIVE","primary":false}]`)
	links, evidence = officialDeriveResources("https://a.org/feed", nil, []string{"https://a.org/feed", "https://a.org/old"}, recorded)
	if len(links) != 2 || links[0].URL != "https://a.org/feed" || links[0].Role != "MATCH_RESULTS" || links[1].Primary || len(evidence) != 0 {
		t.Fatalf("recorded derivation: %+v %v", links, evidence)
	}
}

func TestOfficialPlanImpactReinspectsOnlyVerificationChanges(t *testing.T) {
	adapter, interval := "HTML_RESULTS_TABLE", 12
	current := officialCurrent{Status: "ENABLED", Adapter: &adapter, Interval: &interval, State: editState()}
	_ = current.State.normalize()
	next := current.State
	next.Name = "Renamed"
	impact := officialPlanImpact(current, officialDiff(current.State, next))
	if impact.Operation != "none" || impact.StatusAfter != "ENABLED" || !strings.Contains(impact.Schedule, "continues") {
		t.Fatalf("metadata edit: %+v", impact)
	}
	next.Resources = []officialResourceLink{{URL: "https://bhutanfootball.org/category/womens-national-league/", Role: "MATCH_RESULTS", Primary: true}}
	impact = officialPlanImpact(current, officialDiff(current.State, next))
	if impact.Operation != "inspect" || impact.StatusAfter != "INSPECTION_REQUIRED" || !impact.AdapterReset || !strings.Contains(impact.Schedule, "every 12 hours") {
		t.Fatalf("resource edit: %+v", impact)
	}
	assertFrozenAndTimezoneImpact(t, current, next)
}

func assertFrozenAndTimezoneImpact(t *testing.T, current officialCurrent, next officialSourceState) {
	t.Helper()
	current.Status = "RETIRED"
	if impact := officialPlanImpact(current, officialDiff(current.State, next)); impact.Operation != "none" || impact.StatusAfter != "RETIRED" {
		t.Fatalf("retired scopes are not inspected: %+v", impact)
	}
	current.Status = "ADAPTER_REQUIRED"
	next = current.State
	next.KickoffTimezone, next.TimezoneAuthority, next.TimezoneEvidenceURL = "Asia/Thimphu", "BFF", "https://bhutanfootball.org/"
	if impact := officialPlanImpact(current, officialDiff(current.State, next)); impact.Operation != "reparse" {
		t.Fatalf("timezone edit: %+v", impact)
	}
}

func TestOfficialPublicAddress(t *testing.T) {
	for address, want := range map[string]bool{"104.21.3.4": true, "10.1.2.3": false, "127.0.0.1": false, "169.254.169.254": false,
		"100.64.1.1": false, "::1": false, "fd00::1": false, "2606:4700::1": true, "::ffff:192.168.1.1": false} {
		if got := officialPublicAddress(netip.MustParseAddr(address)); got != want {
			t.Errorf("%s = %v", address, got)
		}
	}
}

func TestOfficialNextStepIsSpecific(t *testing.T) {
	current := officialCurrent{Status: "ADAPTER_REQUIRED", State: editState()}
	tables := map[string]any{"tables": []any{map[string]any{"kind": "RESULTS"}}}
	if next := officialNextFor(current, "NO_SUPPORTED_ADAPTER", tables); next.Code != "DECLARE_MAPPING" || next.Tab != "extraction" {
		t.Fatalf("results table: %+v", next)
	}
	candidates := map[string]any{"link_candidates": []any{map[string]any{"url": "https://bhutanfootball.org/x/"}}}
	if next := officialNextFor(current, "NO_SUPPORTED_ADAPTER", candidates); next.Code != "TRY_CANDIDATE" || next.Action != "edit" {
		t.Fatalf("candidates: %+v", next)
	}
	current.Active = true
	if next := officialNextFor(current, "", nil); next.Code != "JOB_ACTIVE" {
		t.Fatalf("active: %+v", next)
	}
	suggestions := officialSuggestionsFor(officialCurrent{State: editState()}, candidates)
	if len(suggestions) != 1 || suggestions[0].URL != "https://bhutanfootball.org/x/" {
		t.Fatalf("suggestions: %+v", suggestions)
	}
}

// --- Database ------------------------------------------------------------------

func seedEditableSource(t *testing.T, pool *pgxpool.Pool) (string, string) {
	t.Helper()
	suffix := fmt.Sprintf("%d", time.Now().UnixNano()%1_000_000_000)
	publisher, domain := "edit_test_"+suffix, "edit-test-"+suffix+".org"
	mustExec(t, pool, `INSERT INTO football.official_source_publishers
		(publisher_code, publisher_name, region, country_code, website, canonical_domain, ownership_evidence_urls, origin)
		VALUES ($1,'Edit Test FA','ASIA','BT','https://'||$2||'/',$2,ARRAY['https://'||$2||'/'],'CATALOG')`, publisher, domain)
	mustExec(t, pool, `INSERT INTO football.official_source_scopes
		(publisher_code, scope_code, name, url, status, reason_code, reason, evidence_urls, gender, adapter, origin)
		VALUES ($1,'womens','Edit Test Women''s League','https://'||$2||'/category/bpl/','ADAPTER_REQUIRED','NO_SUPPORTED_ADAPTER','No adapter',
		        ARRAY['https://'||$2||'/category/bpl/'],'WOMEN','HTML_RESULTS_TABLE','CATALOG'),
		       ($1,'mens','Edit Test Premier League','https://'||$2||'/premier/','INSPECTION_REQUIRED','SAMPLE','Sample',
		        ARRAY['https://'||$2||'/premier/'],'MEN',NULL,'CATALOG')`, publisher, domain)
	t.Cleanup(func() {
		ctx := context.Background()
		// Events are immutable; the disposable test database is dropped after the run.
		_, _ = pool.Exec(ctx, `DELETE FROM football.product_sync_run_lane_claims WHERE lane LIKE 'OFFICIAL_SOURCE:'||$1||'/%'`, publisher)
	})
	return publisher, domain
}

func stubResolve(t *testing.T, addresses map[string]string) {
	t.Helper()
	previous := officialResolve
	officialResolve = func(_ context.Context, host string) ([]netip.Addr, error) {
		if address, ok := addresses[host]; ok {
			return []netip.Addr{netip.MustParseAddr(address)}, nil
		}
		return []netip.Addr{netip.MustParseAddr("104.21.3.4")}, nil
	}
	t.Cleanup(func() { officialResolve = previous })
}

// officialEditFixture drives one editable source through a sequence of edits.
type officialEditFixture struct {
	t                 *testing.T
	ctx               context.Context
	pool              *pgxpool.Pool
	store             *PostgresProductStore
	publisher, domain string
	oldURL, newURL    string
}

func (fixture officialEditFixture) edit(preview bool, revision int, state officialSourceState) (officialEditPlan, error) {
	if err := state.normalize(); err != nil {
		fixture.t.Fatal(err)
	}
	plan, _, err := fixture.store.applyOfficialEdit(fixture.ctx, fixture.publisher, "womens", officialEditInput{Preview: preview, Revision: revision, State: state, Note: "test"}, "OWNER")
	return plan, err
}

func TestServingDatabaseOfficialSourceEditRevisionsAndRollback(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	publisher, domain := seedEditableSource(t, pool)
	stubResolve(t, map[string]string{"intranet-" + domain: "10.0.0.8"})
	fixture := officialEditFixture{t: t, ctx: ctx, pool: pool, store: NewPostgresProductStore(pool), publisher: publisher, domain: domain,
		oldURL: "https://" + domain + "/category/bpl/", newURL: "https://" + domain + "/bob-bhutan-womens-national-league/"}
	current, err := readOfficialCurrent(ctx, pool, publisher, "womens", false)
	if err != nil {
		t.Fatal(err)
	}
	reread := fixture.previewAndSave(current)
	mens := fixture.blockingIssues(reread)
	fixture.jobFence(mens)
	fixture.publisherEditAndRollback(reread)
}

// previewAndSave: preview never writes; saving bumps the revision, clears the
// adapter for re-detection and keeps the old URL in history.
func (fixture officialEditFixture) previewAndSave(current officialCurrent) officialCurrent {
	t, pool, publisher := fixture.t, fixture.pool, fixture.publisher
	next := current.State
	next.Resources = []officialResourceLink{{URL: fixture.newURL, Role: "STANDINGS", Primary: true}, {URL: fixture.oldURL, Role: "ANNOUNCEMENT"}}
	plan, err := fixture.edit(true, 1, next)
	if err != nil || !plan.Accepted || plan.Impact.Operation != "inspect" || !plan.Impact.AdapterReset {
		t.Fatalf("preview: %+v %v", plan, err)
	}
	if queryString(t, pool, `SELECT url FROM football.official_source_scopes WHERE publisher_code=$1 AND scope_code='womens'`, publisher) != fixture.oldURL {
		t.Fatal("preview wrote the change")
	}
	if plan, err = fixture.edit(false, 1, next); err != nil || !plan.Accepted {
		t.Fatalf("save: %+v %v", plan, err)
	}
	return fixture.assertSaved(next)
}

// assertSaved: the saved row and its history, read back; a stale form is refused.
func (fixture officialEditFixture) assertSaved(next officialSourceState) officialCurrent {
	t, pool, publisher := fixture.t, fixture.pool, fixture.publisher
	row := queryString(t, pool, `SELECT url||'|'||status||'|'||revision||'|'||coalesce(adapter,'-')||'|'||array_to_string(resources,',')
		FROM football.official_source_scopes WHERE publisher_code=$1 AND scope_code='womens'`, publisher)
	if row != fixture.newURL+"|INSPECTION_REQUIRED|2|-|ANNOUNCEMENT,STANDINGS" {
		t.Fatalf("saved row: %s", row)
	}
	if got := queryString(t, pool, `SELECT details->'before'->'resources'->0->>'url' FROM football.official_source_events
		WHERE publisher_code=$1 AND scope_code='womens' AND action='SOURCE_REVISED'`, publisher); got != fixture.oldURL {
		t.Fatalf("history lost the old URL: %s", got)
	}
	reread, _ := readOfficialCurrent(fixture.ctx, pool, publisher, "womens", false)
	if len(reread.State.Resources) != 2 || reread.State.Resources[1].Role != "ANNOUNCEMENT" {
		t.Fatalf("roles not read back: %+v", reread.State.Resources)
	}
	if _, err := fixture.edit(false, 1, next); !errors.Is(err, errOfficialStale) {
		t.Fatalf("stale revision: %v", err)
	}
	return reread
}

// blockingIssues: a duplicate scope, a private network target and an unchanged
// form block; a men's URL on a women's scope only warns.
func (fixture officialEditFixture) blockingIssues(reread officialCurrent) officialSourceState {
	t := fixture.t
	duplicate := reread.State
	duplicate.Name = "Edit Test Premier League"
	duplicate.Resources = append(duplicate.Resources, officialResourceLink{URL: "https://intranet-" + fixture.domain + "/x", Role: "ARCHIVE"})
	if plan, err := fixture.edit(true, 2, duplicate); err != nil || plan.Accepted || !hasIssue(plan, "DUPLICATE_SCOPE") || !hasIssue(plan, "NETWORK") {
		t.Fatalf("duplicate/network: %+v %v", plan.Issues, err)
	}
	if plan, err := fixture.edit(true, 2, reread.State); err != nil || plan.Accepted || !hasIssue(plan, "NO_CHANGE") {
		t.Fatalf("no change: %+v %v", plan.Issues, err)
	}
	return fixture.relevanceWarning(reread)
}

func (fixture officialEditFixture) relevanceWarning(reread officialCurrent) officialSourceState {
	t := fixture.t
	mens := reread.State
	mens.Resources = []officialResourceLink{{URL: "https://" + fixture.domain + "/premier-results/", Role: "MATCH_RESULTS", Primary: true}}
	if plan, err := fixture.edit(true, 2, mens); err != nil || !plan.Accepted || !hasIssue(plan, "RELEVANCE") {
		t.Fatalf("relevance: %+v %v", plan.Issues, err)
	}
	return mens
}

// jobFence: an in-flight job refuses saves and shows in previews.
func (fixture officialEditFixture) jobFence(mens officialSourceState) {
	t, pool, publisher := fixture.t, fixture.pool, fixture.publisher
	run := queryString(t, pool, `INSERT INTO football.product_sync_runs (sync_type, status, parameters, started_at, finished_at)
		VALUES ('OFFICIAL_SOURCES','SUCCEEDED', jsonb_build_object('source',$1::text,'official_scope','womens','source_operation','inspect'),
		        clock_timestamp(), clock_timestamp())
		RETURNING run_id::text`, publisher)
	mustExec(t, pool, `INSERT INTO football.product_sync_run_lane_claims (lane, run_id) VALUES ('OFFICIAL_SOURCE:'||$1||'/womens', $2::uuid)`, publisher, run)
	if _, err := fixture.edit(false, 2, mens); !errors.Is(err, errOfficialJobActive) {
		t.Fatalf("in-flight job: %v", err)
	}
	if plan, err := fixture.edit(true, 2, mens); err != nil || !hasIssue(plan, "JOB_ACTIVE") {
		t.Fatalf("in-flight preview: %+v %v", plan.Issues, err)
	}
	mustExec(t, pool, `DELETE FROM football.product_sync_run_lane_claims WHERE run_id=$1::uuid`, run)
}

// publisherEditAndRollback: publisher edits are recorded so catalog
// reconciliation leaves them alone; rollback restores revision 1 as revision 4
// without deleting history.
func (fixture officialEditFixture) publisherEditAndRollback(reread officialCurrent) {
	t, pool, publisher := fixture.t, fixture.pool, fixture.publisher
	publisherEdit := reread.State
	publisherEdit.PublisherName = "Edit Test Football Federation"
	if _, err := fixture.edit(false, 2, publisherEdit); err != nil {
		t.Fatal(err)
	}
	if queryInt(t, pool, `SELECT count(*) FROM football.official_source_events WHERE publisher_code=$1 AND scope_code IS NULL AND action='PUBLISHER_EDITED'`, publisher) != 1 {
		t.Fatal("publisher edit not recorded")
	}
	fixture.rollback()
}

func (fixture officialEditFixture) rollback() {
	t, ctx, pool, store, publisher := fixture.t, fixture.ctx, fixture.pool, fixture.store, fixture.publisher
	target := 1
	plan, _, err := store.applyOfficialEdit(ctx, publisher, "womens", officialEditInput{Revision: 3, RollbackTo: &target, Note: "undo"}, "OWNER")
	if err != nil || !plan.Accepted {
		t.Fatalf("rollback: %+v %v", plan, err)
	}
	row := queryString(t, pool, `SELECT url||'|'||revision||'|'||p.publisher_name FROM football.official_source_scopes s
		JOIN football.official_source_publishers p USING (publisher_code) WHERE s.publisher_code=$1 AND scope_code='womens'`, publisher)
	if row != fixture.oldURL+"|4|Edit Test FA" {
		t.Fatalf("rolled back row: %s", row)
	}
	if queryInt(t, pool, `SELECT count(*) FROM football.official_source_events WHERE publisher_code=$1 AND action='SOURCE_REVISED'`, publisher) != 3 {
		t.Fatal("expected three revision events")
	}
	missing := 99
	if _, _, err = store.applyOfficialEdit(ctx, publisher, "womens", officialEditInput{Revision: 4, RollbackTo: &missing}, "OWNER"); err == nil {
		t.Fatal("an unknown revision must not restore")
	}
	workspace, err := store.officialWorkspace(ctx, publisher, "womens", "SOURCE_REVISED", nil)
	if err != nil || len(workspace.Revisions) != 3 || workspace.Revisions[0].Kind != "ROLLBACK" || workspace.Next.Code != "INSPECT" {
		t.Fatalf("workspace: %+v %v", workspace, err)
	}
}

func hasIssue(plan officialEditPlan, kind string) bool {
	for _, issue := range plan.Issues {
		if issue.Kind == kind {
			return true
		}
	}
	return false
}

func TestServingDatabaseOfficialSourceEditNeedsTheOwner(t *testing.T) {
	pool := servingDatabasePool(t)
	publisher, domain := seedEditableSource(t, pool)
	stubResolve(t, nil)
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	runner := NewCommandSyncRunner(context.Background(), pool, t.TempDir(), logger)
	application := NewWithSyncRunner(Config{AllowedOrigin: "http://127.0.0.1:3000", AdminCLIToken: "owner-secret"}, logger, readinessStub{}, NewPostgresProductStore(pool), runner)
	state := map[string]any{"publisher_name": "Edit Test FA", "website": "https://" + domain + "/", "region": "ASIA", "country_code": "BT",
		"name": "Edit Test Women's League", "gender": "WOMEN",
		"resources": []map[string]any{{"url": "https://" + domain + "/wnl/", "role": "MATCH_RESULTS", "primary": true}}}
	call := func(body map[string]any, owner bool) *httptest.ResponseRecorder {
		encoded, _ := json.Marshal(body)
		request := localAdminTestRequest(http.MethodPost, "/v1/admin/official-sources/"+publisher+"/womens/edit", strings.NewReader(string(encoded)))
		request.Header.Set("Content-Type", "application/json")
		// The Admin bridge's origin; saving additionally needs the owner credential.
		request.Header.Set("Origin", "http://127.0.0.1:3000")
		if owner {
			request.Header.Set("Authorization", "Bearer owner-secret")
		}
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, request)
		return response
	}
	expectResponse(t, "unauthenticated save", call(map[string]any{"preview": false, "revision": 1, "state": state}, false), http.StatusForbidden)
	expectResponse(t, "preview", call(map[string]any{"preview": true, "revision": 1, "state": state}, false), http.StatusOK, `"accepted":true`)
	expectResponse(t, "stale", call(map[string]any{"preview": true, "revision": 7, "state": state}, false), http.StatusConflict, "stale_revision")
	broken := map[string]any{}
	for key, value := range state {
		broken[key] = value
	}
	broken["extraction"] = map[string]any{"version": 1, "columns": map[string]any{"date": "Date"}}
	expectResponse(t, "malformed mapping", call(map[string]any{"preview": true, "revision": 1, "state": broken}, false), http.StatusBadRequest)
	expectResponse(t, "unknown field", call(map[string]any{"preview": true, "revision": 1, "state": state, "unknown": true}, false), http.StatusBadRequest)
	detail := localAdminTestRequest(http.MethodGet, "/v1/admin/official-sources/"+publisher+"/womens", nil)
	detail.Header.Set("Origin", "http://127.0.0.1:3000")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, detail)
	expectResponse(t, "detail", response, http.StatusOK, `"workspace"`, `"next_action"`)
}

// expectResponse fails unless the response has the status and contains every text.
func expectResponse(t *testing.T, label string, response *httptest.ResponseRecorder, status int, contains ...string) {
	t.Helper()
	body := response.Body.String()
	if response.Code != status || slices.ContainsFunc(contains, func(text string) bool { return !strings.Contains(body, text) }) {
		t.Fatalf("%s: %d %s", label, response.Code, body)
	}
}
