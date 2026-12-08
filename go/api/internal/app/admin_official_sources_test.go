package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func officialGuidance(t *testing.T, state officialScopeState, action string) officialActionGuidance {
	t.Helper()
	for _, guidance := range officialActions(state) {
		if guidance.Action == action {
			return guidance
		}
	}
	t.Fatalf("no guidance for %s", action)
	return officialActionGuidance{}
}

func TestOfficialActionsExplainAdmissionRequirements(t *testing.T) {
	adapter, competition, basis := "FOOTBALL_DATA_CSV", "0190f7a2-0000-7000-8000-000000000001", "REGULATION_90"
	state := officialScopeState{Status: "EXTRACTABLE", Adapter: &adapter, Evidence: []string{"https://example.org"}}
	if got := officialGuidance(t, state, "admit"); got.Enabled || !strings.Contains(got.Reason, "Map") {
		t.Fatalf("admit without a mapping = %+v", got)
	}
	state.CompetitionID = &competition
	if got := officialGuidance(t, state, "admit"); got.Enabled || !strings.Contains(got.Reason, "score basis") {
		t.Fatalf("admit without a score basis = %+v", got)
	}
	state.ScoreBasis = &basis
	if got := officialGuidance(t, state, "admit"); !got.Enabled || !got.Approval || !got.Confirm {
		t.Fatalf("admit when ready = %+v", got)
	}
	if got := officialGuidance(t, state, "run"); got.Enabled {
		t.Fatalf("a scope that is not admitted must not run: %+v", got)
	}
}

func TestOfficialActionsFollowLifecycle(t *testing.T) {
	cases := map[string][]string{
		"DISCOVERED": {"inspect", "map", "timezone", "reject", "retire"},
		"ADMITTED":   {"inspect", "map", "timezone", "enable", "schedule", "run", "backfill", "retire"},
		"ENABLED":    {"inspect", "timezone", "schedule", "pause", "run", "backfill", "retire"},
		"PAUSED":     {"inspect", "map", "timezone", "schedule", "resume", "run", "backfill", "retire"},
		"REJECTED":   {"reopen", "retire", "timezone"},
		"RETIRED":    {"reopen"},
		"BLOCKED":    {"reopen", "timezone", "reject", "retire"},
	}
	for status, want := range cases {
		var enabled []string
		for _, guidance := range officialActions(officialScopeState{Status: status, Evidence: []string{"x"}}) {
			if guidance.Enabled {
				enabled = append(enabled, guidance.Action)
			}
		}
		slices.Sort(enabled)
		slices.Sort(want)
		if !slices.Equal(enabled, want) {
			t.Errorf("%s enabled %v, want %v", status, enabled, want)
		}
	}
	busy := officialActions(officialScopeState{Status: "ENABLED", Active: true})
	for _, guidance := range busy {
		if (guidance.Action == "run" || guidance.Action == "inspect") && guidance.Enabled {
			t.Fatalf("%s must wait for the active job", guidance.Action)
		}
	}
}

func TestOfficialHTTPSRejectsUnsafeURLs(t *testing.T) {
	for _, raw := range []string{
		"http://example.org/", "https://127.0.0.1/", "https://user:pw@example.org/",
		"https://example.org:8443/", "https://intranet.local/", "https://example.org/#x",
		"https://example.org/a b", "ftp://example.org/", "", "https://localhost/",
	} {
		if _, err := officialHTTPS(raw); err == nil {
			t.Errorf("accepted %q", raw)
		}
	}
	value, err := officialHTTPS("https://WWW.Example-FA.org/results?season=2030")
	if err != nil || officialDomain(value) != "example-fa.org" {
		t.Fatalf("valid URL: %v %v", value, err)
	}
}

func TestOfficialProposalValidation(t *testing.T) {
	valid := officialProposal{
		PublisherName: "Example FA", Website: "https://example-fa.org/", Region: "EUROPE", CountryCode: "GB",
		ScopeName: "Premier Division", URL: "https://example-fa.org/results.csv", ScoreBasis: "REGULATION_90",
	}
	if err := valid.validate(); err != nil {
		t.Fatalf("valid proposal: %v", err)
	}
	extend := officialProposal{PublisherCode: "example_fa", ScopeName: "Cup", URL: "https://example-fa.org/cup"}
	if err := extend.validate(); err != nil {
		t.Fatalf("new scope for an existing publisher: %v", err)
	}
	for name, mutate := range map[string]func(*officialProposal){
		"bad url":         func(p *officialProposal) { p.URL = "http://example-fa.org/" },
		"bad region":      func(p *officialProposal) { p.Region = "MARS" },
		"bad country":     func(p *officialProposal) { p.CountryCode = "gbr" },
		"bad basis":       func(p *officialProposal) { p.ScoreBasis = "AWARDED" },
		"bad evidence":    func(p *officialProposal) { p.EvidenceURLs = []string{"https://10.0.0.1/"} },
		"no scope":        func(p *officialProposal) { p.ScopeName = " " },
		"bad competition": func(p *officialProposal) { p.CompetitionID = "x" },
	} {
		proposal := valid
		mutate(&proposal)
		if proposal.validate() == nil {
			t.Errorf("%s accepted", name)
		}
	}
}

func TestOfficialSlug(t *testing.T) {
	if got := officialSlug("Ligue 1 McDonald's", "scope"); got != "ligue_1_mcdonald_s" {
		t.Fatalf("slug = %q", got)
	}
	if got := officialSlug("2030 Cup", "scope"); got != "scope_2030_cup" {
		t.Fatalf("leading digit slug = %q", got)
	}
	if got := officialSlug("Кубок", "scope"); got != "scope" {
		t.Fatalf("non-latin slug = %q", got)
	}
}

func TestOfficialSourceCommandArgs(t *testing.T) {
	args, err := syncCommandArgs(SyncRequest{
		Type: SyncOfficialSources, ExternalOperation: "sync", ExternalSource: "example_fa", OfficialScope: "premier",
		Initiator: officialSourceScheduleInitiator, FromDate: "2030-08-01", Date: "2030-08-31",
	})
	if err != nil {
		t.Fatal(err)
	}
	joined := strings.Join(args, " ")
	for _, want := range []string{"official-sources", "--source-operation sync", "--source example_fa", "--scope premier",
		"--scheduled", "--from-date 2030-08-01", "--date 2030-08-31"} {
		if !strings.Contains(joined, want) {
			t.Errorf("args %q missing %q", joined, want)
		}
	}
	manual, _ := syncCommandArgs(SyncRequest{Type: SyncOfficialSources, ExternalOperation: "discover", Initiator: "OWNER"})
	if strings.Contains(strings.Join(manual, " "), "--scheduled") {
		t.Fatal("manual runs must not claim the schedule")
	}
	request := syncRequestFromRun(SyncRun{Type: SyncOfficialSources, Parameters: syncParameters(SyncRequest{
		Type: SyncOfficialSources, ExternalOperation: "sync", ExternalSource: "example_fa", OfficialScope: "premier",
	})})
	if request.OfficialScope != "premier" || request.ExternalSource != "example_fa" {
		t.Fatalf("retry lost the scope: %+v", request)
	}
}

func TestReadOfficialGate(t *testing.T) {
	root := t.TempDir()
	write := func(body string) {
		if err := os.MkdirAll(filepath.Join(root, "docs"), 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(root, "docs", "project-status.json"), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write(`{"official_source_federation":{"gate_g1":"IN_PROGRESS"}}`)
	if gate := readOfficialGate(root); gate.CanonicalWrite != "GATED" || gate.G2 != "NOT_STARTED" {
		t.Fatalf("in-progress gate = %+v", gate)
	}
	write(`{"official_source_federation":{"gate_g1":"PASS","gate_g2":"PASS"}}`)
	if gate := readOfficialGate(root); gate.CanonicalWrite != "ALLOWED" {
		t.Fatalf("passed gate = %+v", gate)
	}
	if gate := readOfficialGate(t.TempDir()); gate.CanonicalWrite != "GATED" {
		t.Fatalf("missing status must stay gated: %+v", gate)
	}
}

func TestOfficialTimezoneActionNeedsAVerifiedIANAZone(t *testing.T) {
	valid := officialActionInput{Action: "timezone", KickoffTimezone: "Europe/Madrid",
		TimezoneAuthority: "RFEF competition regulations", TimezoneEvidenceURL: "https://rfef.es/es/competiciones"}
	if err := valid.validate(); err != nil {
		t.Fatalf("valid timezone refused: %v", err)
	}
	for _, zone := range []string{"CET", "Etc/GMT+1", "Local", "Mars/Olympus", "../zoneinfo", "+02:00"} {
		input := valid
		input.KickoffTimezone = zone
		if input.validate() == nil {
			t.Errorf("accepted timezone %q", zone)
		}
	}
	missing := valid
	missing.TimezoneAuthority = " "
	if missing.validate() == nil {
		t.Error("accepted a timezone without its authority")
	}
	unsafe := valid
	unsafe.TimezoneEvidenceURL = "http://rfef.es/"
	if unsafe.validate() == nil {
		t.Error("accepted non-HTTPS timezone evidence")
	}
	clear := officialActionInput{Action: "timezone"}
	if clear.validate() == nil {
		t.Error("removing a verified timezone needs a reason")
	}
	clear.Note = "Authority withdrew the regulation"
	if err := clear.validate(); err != nil {
		t.Fatalf("clearing with a reason refused: %v", err)
	}
	if transition := officialTransitions["timezone"]; !transition.approval || transition.allows("RETIRED") {
		t.Fatalf("timezone action must need owner approval and skip retired scopes: %+v", transition)
	}
}

func TestOfficialActionRejectsInvalidDateRange(t *testing.T) {
	for _, invalid := range []officialActionInput{
		{Action: "run", Date: "bad-date"},
		{Action: "run", FromDate: "2026-10-10", Date: "2026-10-01"},
		{Action: "inspect", FromDate: "bad-date"},
	} {
		if invalid.validate() == nil {
			t.Errorf("accepted invalid date range on %+v", invalid)
		}
	}
}

func TestOfficialExtractionMappingIsDeclarativeOnly(t *testing.T) {
	valid := `{"version":1,"columns":{"date":"試合日","time":"K/O時刻","home":"ホーム","away":"アウェイ","score":"スコア"},"date_formats":["%y/%m/%d"]}`
	if err := validOfficialExtraction(json.RawMessage(valid)); err != nil {
		t.Fatalf("valid mapping refused: %v", err)
	}
	if err := validOfficialExtraction(json.RawMessage(`null`)); err != nil {
		t.Fatalf("null clears the mapping: %v", err)
	}
	for _, raw := range []string{
		`{"version":2,"columns":{"date":"D","home":"H","away":"A","score":"S"},"date_formats":["%d"]}`,
		`{"version":1,"columns":{"date":"D","home":"H","away":"A","score":"S"},"date_formats":["%d"],"script":"x"}`,
		`{"version":1,"columns":{"date":"D","home":"H","away":"A","score":"S","eval":"x"},"date_formats":["%d"]}`,
		`{"version":1,"columns":{"date":"D","home":"H","away":"A"},"date_formats":["%d"]}`,
		`{"version":1,"columns":{"date":"D","home":"H","away":"A","score":"S","home_goals":"G","away_goals":"g"},"date_formats":["%d"]}`,
		`{"version":1,"columns":{"date":"D","home":"H","away":"A","score":"S"},"date_formats":["%H:%M"]}`,
		`{"version":1,"columns":{"date":"D","home":"H","away":"A","score":"S"},"date_formats":[]}`,
		`{"version":1,"columns":{"date":"D","home":"H","away":"A","score":"S"},"date_formats":["%d"],"table_index":99}`,
		`[1,2]`,
	} {
		if validOfficialExtraction(json.RawMessage(raw)) == nil {
			t.Errorf("accepted %s", raw)
		}
	}
}

func TestOfficialOutcomeFilterAndEngineDigest(t *testing.T) {
	for raw, valid := range map[string]bool{"": true, "WORKING": true, "EXCEPTION": true, "REPAIRING": true, "broken": false} {
		request := httptest.NewRequest(http.MethodGet, "/v1/admin/official-sources?outcome="+raw, nil)
		filter, err := readOfficialFilter(request)
		if (err == nil) != valid || (valid && filter.Outcome != raw) {
			t.Fatalf("outcome %q: filter %+v, err %v", raw, filter, err)
		}
	}
	root := filepath.Join("..", "..", "..", "..")
	digest := officialRepairEngineDigest(root)
	if len(digest) != 64 || officialRepairEngineDigest(t.TempDir()) != "" {
		t.Fatalf("engine digest %q", digest)
	}
}

func TestServingDatabaseOfficialOutcomesAndAutomation(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	store := NewPostgresProductStore(pool)
	publisher, _ := seedEditableSource(t, pool)
	// "mens" was inspected by the current engine and not repaired: an exception.
	mustExec(t, pool, `UPDATE football.official_source_scopes SET inspected_at=statement_timestamp(),
		inspection='{"engine":"current","diagnosis":{"code":"NO_FIXTURE_ROUTE_FOUND","detail":"x"},
		             "next_attempt_at":"2030-01-01T00:00:00Z","failures":2}'
		WHERE publisher_code=$1 AND scope_code='mens'`, publisher)
	read := func(outcome string) map[string]any {
		body, err := store.officialSourceOverview(ctx, officialScopeFilter{Publisher: publisher, Outcome: outcome, Engine: "current", Page: 1, PageSize: 25})
		if err != nil {
			t.Fatal(err)
		}
		return body
	}
	exceptions := read("EXCEPTION")["scopes"].([]map[string]any)
	if len(exceptions) != 1 || exceptions[0]["scope_code"] != "mens" || exceptions[0]["outcome"] != "EXCEPTION" ||
		exceptions[0]["next_attempt_at"] != "2030-01-01T00:00:00Z" {
		t.Fatalf("exceptions: %+v", exceptions)
	}
	repairing := read("REPAIRING")["scopes"].([]map[string]any)
	if len(repairing) != 1 || repairing[0]["scope_code"] != "womens" {
		t.Fatalf("repairing: %+v", repairing)
	}
	assertOfficialAutomation(t, read("")["automation"].(json.RawMessage))
}

func assertOfficialAutomation(t *testing.T, raw json.RawMessage) {
	t.Helper()
	var automation struct {
		Working          map[string]int `json:"working"`
		ScheduledRetries *int           `json:"scheduled_retries"`
		Outcomes         map[string]int `json:"outcomes"`
		Exceptions       []struct {
			Diagnosis string `json:"diagnosis"`
			Scopes    int    `json:"scopes"`
		} `json:"exceptions"`
	}
	if err := json.Unmarshal(raw, &automation); err != nil {
		t.Fatal(err)
	}
	if automation.Outcomes["EXCEPTION"] < 1 || automation.Outcomes["REPAIRING"] < 1 ||
		!slices.ContainsFunc(automation.Exceptions, func(item struct {
			Diagnosis string `json:"diagnosis"`
			Scopes    int    `json:"scopes"`
		}) bool {
			return item.Diagnosis == "NO_FIXTURE_ROUTE_FOUND"
		}) {
		t.Fatalf("automation: %+v", automation)
	}
	// The future next attempt is a scheduled retry; nothing is working yet.
	if automation.ScheduledRetries == nil || *automation.ScheduledRetries < 1 || automation.Working["verified"] != 0 {
		t.Fatalf("working and retries: %+v", automation)
	}
}
