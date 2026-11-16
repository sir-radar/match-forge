package app

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestRivalryFilterSQLAcceptsOnlyKnownValues(t *testing.T) {
	for value, want := range map[string]string{
		"": "", "exclude": " AND rivalry.rivalry_id IS NULL", "only": " AND rivalry.rivalry_id IS NOT NULL",
	} {
		got, err := rivalryFilterSQL(value)
		if err != nil || got != want {
			t.Fatalf("%q: %q %v", value, got, err)
		}
	}
	if _, err := rivalryFilterSQL("derby"); err == nil {
		t.Fatal("unknown rivalry filter accepted")
	}
}

func TestFixtureRivalryFilterIsValidatedBeforeQuerying(t *testing.T) {
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, unavailableProductStore{})
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/fixtures?date=2026-11-15&rivalry=maybe", nil))
	if response.Code != http.StatusBadRequest {
		t.Fatalf("status %d", response.Code)
	}
	response = httptest.NewRecorder()
	application.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/external-predictions?rivalry=maybe", nil))
	if response.Code != http.StatusBadRequest {
		t.Fatalf("external status %d", response.Code)
	}
}

func TestRivalryChangesValidation(t *testing.T) {
	text := func(value string) *string { return &value }
	valid := rivalryChanges{Name: text("North London derby"), Kind: text("DERBY"), Types: []string{"SAME_CITY"},
		CompetitionScope: []string{"LEAGUE", "CUP"}, ValidFrom: text("1886-01-01")}
	if err := validateRivalryChanges(valid); err != nil {
		t.Fatal(err)
	}
	for name, changes := range map[string]rivalryChanges{
		"kind":  {Kind: text("UNPREDICTABLE")},
		"types": {Types: []string{"PROXIMITY"}},
		"empty": {Types: []string{}},
		"scope": {CompetitionScope: []string{"FRIENDLIES"}},
		"date":  {ValidTo: text("2026-13-01")},
		"name":  {Name: text("  ")},
	} {
		if err := validateRivalryChanges(changes); err == nil {
			t.Fatalf("%s accepted", name)
		}
	}
}

func TestRivalryMaintenanceUsesTheExistingSyncRunner(t *testing.T) {
	args, err := providerSyncCommandArgs(SyncRequest{Type: SyncRivalryMaintenance})
	if err != nil || !slices.Contains(args, "rivalry-maintenance") {
		t.Fatalf("args %v %v", args, err)
	}
}

func TestRivalryChangesNeedOwnerApproval(t *testing.T) {
	application := newAdminTestApp(&syncRunnerStub{})
	request := localAdminTestRequest(http.MethodPost, "/v1/admin/rivalries/old-firm/actions",
		strings.NewReader(`{"action":"disable","reason":"test","confirmed":true}`))
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusServiceUnavailable && response.Code != http.StatusForbidden {
		t.Fatalf("status %d", response.Code)
	}
}

// Database tests: fixtures carry the registry rivalry and filters keep or drop
// them before any forecast is read; Admin decisions are audited.

func seedRivalry(t *testing.T, pool *pgxpool.Pool, home, away, status string) {
	t.Helper()
	ctx := context.Background()
	for key, team := range map[string]string{"wikidata:Q901": home, "wikidata:Q902": away} {
		mustExec(t, pool, `INSERT INTO football.rivalry_clubs(club_key,name,country,aliases,normalized_aliases)
			VALUES($1,$1,'Test','{x}','{x}') ON CONFLICT DO NOTHING`, key)
		mustExec(t, pool, `INSERT INTO football.rivalry_team_bindings(club_key,team_id,status,method,evidence,decided_by)
			VALUES($1,$2,'ACTIVE','ADMIN','{}','test')`, key, team)
	}
	_, err := pool.Exec(ctx, `INSERT INTO football.rivalry_definitions(
		rivalry_id,name,display_kind,rivalry_types,geographic_scope,valid_from,club_a,club_b,summary,
		source_references,review_status,origin,reviewed_by,reviewed_at)
		VALUES('test-derby','Test derby','DERBY','{SAME_CITY}','CITY','1900-01-01','wikidata:Q901','wikidata:Q902',
		'Same-city derby between two test clubs.','[{"kind":"WIKIPEDIA","url":"https://en.wikipedia.org/wiki/Test"}]',
		$1,'ADMIN','test',now())`, status)
	if err != nil {
		t.Fatal(err)
	}
}

func cleanupTestRivalry(t *testing.T, pool *pgxpool.Pool) {
	t.Cleanup(func() {
		mustExec(t, pool, `DELETE FROM football.rivalry_definitions WHERE rivalry_id='test-derby'`)
		mustExec(t, pool, `DELETE FROM football.rivalry_team_bindings WHERE club_key IN ('wikidata:Q901','wikidata:Q902')`)
	})
}

// fixtureRivalries returns each listed fixture's rivalry for one filter value.
func fixtureRivalries(t *testing.T, store *PostgresProductStore, filters FixtureFilters, rivalry string) map[string]*FixtureRivalry {
	t.Helper()
	filters.Rivalry = rivalry
	groups, err := store.Fixtures(context.Background(), filters)
	if err != nil {
		t.Fatal(err)
	}
	found := map[string]*FixtureRivalry{}
	for _, group := range groups {
		for _, fixture := range group.Fixtures {
			found[fixture.ID] = fixture.Rivalry
		}
	}
	return found
}

func assertRivalryFilters(t *testing.T, store *PostgresProductStore, filters FixtureFilters, derby, plain string) {
	t.Helper()
	all := fixtureRivalries(t, store, filters, "")
	if len(all) != 2 || all[plain] != nil || all[derby] == nil || all[derby].Name+"/"+all[derby].Kind != "Test derby/DERBY" {
		t.Fatalf("classification: %+v", all)
	}
	only, excluded := fixtureRivalries(t, store, filters, "only"), fixtureRivalries(t, store, filters, "exclude")
	_, kept := excluded[plain]
	if len(only) != 1 || only[derby] == nil || !kept || len(excluded) != 1 {
		t.Fatalf("only %+v exclude %+v", only, excluded)
	}
}

func TestServingDatabaseFixtureRivalryAndFilters(t *testing.T) {
	pool := servingDatabasePool(t)
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Rivalry")
	kickoff := time.Date(2031, time.March, 2, 15, 0, 0, 0, time.UTC)
	derby := seedFixtureForSeason(t, pool, competition, away, home, season, kickoff) // reversed order
	_, other, _, _ := seedServingFixtureIdentities(t, pool, "Rivalry other")
	plain := seedFixtureForSeason(t, pool, competition, home, other, season, kickoff.Add(time.Hour))
	seedRivalry(t, pool, home, away, "VERIFIED")
	cleanupTestRivalry(t, pool)
	store := NewPostgresProductStore(pool)
	filters := FixtureFilters{Start: kickoff.Add(-time.Hour), End: kickoff.Add(3 * time.Hour), CompetitionID: competition}
	assertRivalryFilters(t, store, filters, derby, plain)
	// Forecast availability is untouched by the registry.
	if queryString(t, pool, `SELECT forecast_availability FROM football.product_fixtures WHERE fixture_id=$1`, derby) != "SOURCE_DATA_INCOMPLETE" {
		t.Fatal("forecast state changed")
	}
	mustExec(t, pool, `UPDATE football.rivalry_definitions SET review_status='CANDIDATE' WHERE rivalry_id='test-derby'`)
	if got := fixtureRivalries(t, store, filters, ""); got[derby] != nil {
		t.Fatal("unverified candidate shown")
	}
}

func ownerAdminCall(t *testing.T, application *App, method, path, body string) *httptest.ResponseRecorder {
	t.Helper()
	request := localAdminTestRequest(method, path, strings.NewReader(body))
	request.Header.Set("Authorization", "Bearer owner-secret")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	return response
}

func TestServingDatabaseRivalryAdminActionsAreAudited(t *testing.T) {
	pool := servingDatabasePool(t)
	_, home, away, _ := seedServingFixtureIdentities(t, pool, "Rivalry admin")
	seedRivalry(t, pool, home, away, "CANDIDATE")
	cleanupTestRivalry(t, pool)
	application := New(Config{AllowedOrigin: "http://127.0.0.1:3000", AdminCLIToken: "owner-secret"},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, NewPostgresProductStore(pool))
	steps := []struct {
		path, body string
		want       int
	}{
		{"/v1/admin/rivalries/test-derby/actions", `{"action":"disable","reason":"r","confirmed":true}`, http.StatusConflict},
		{"/v1/admin/rivalries/test-derby/actions", `{"action":"approve","reason":"checked","confirmed":true,"source_url":"https://example.org/derby"}`, http.StatusOK},
		{"/v1/admin/rivalries/test-derby/actions", `{"action":"update","reason":"fix","confirmed":true,"changes":{"name":"Renamed derby","types":["SAME_CITY","HISTORIC"]}}`, http.StatusOK},
		{"/v1/admin/rivalry-bindings", `{"action":"reject","club_key":"wikidata:Q901","team_id":"` + home + `","reason":"wrong club","confirmed":true}`, http.StatusOK},
	}
	for _, step := range steps {
		if response := ownerAdminCall(t, application, http.MethodPost, step.path, step.body); response.Code != step.want {
			t.Fatalf("%s: %d %s", step.body, response.Code, response.Body)
		}
	}
	var detail RivalryDetail
	response := ownerAdminCall(t, application, http.MethodGet, "/v1/admin/rivalries/test-derby", "")
	if err := json.Unmarshal(response.Body.Bytes(), &detail); err != nil {
		t.Fatal(err, response.Body.String())
	}
	audited := detail.Status == "VERIFIED" && detail.Name == "Renamed derby" &&
		slices.Equal([]int{len(detail.Events), detail.EventCount, detail.Revision}, []int{2, 2, 3})
	if !audited || !strings.Contains(string(detail.References), "example.org/derby") {
		t.Fatalf("detail: %+v", detail)
	}
	if queryInt(t, pool, `SELECT count(*) FROM football.rivalry_team_bindings WHERE team_id=$1 AND status='REJECTED'`, home) != 1 {
		t.Fatal("binding rejection not stored")
	}
}

func TestServingDatabaseRivalryQueuesAndBulkActions(t *testing.T) {
	pool := servingDatabasePool(t)
	_, home, away, _ := seedServingFixtureIdentities(t, pool, "Rivalry queues")
	seedRivalry(t, pool, home, away, "CANDIDATE")
	cleanupTestRivalry(t, pool)
	t.Cleanup(func() {
		mustExec(t, pool, `DELETE FROM football.rivalry_link_suggestions WHERE club_key='wikidata:Q902'`)
	})
	// Club Q902 has no team yet; a suggestion explains the likely one.
	mustExec(t, pool, `DELETE FROM football.rivalry_team_bindings WHERE club_key='wikidata:Q902'`)
	mustExec(t, pool, `INSERT INTO football.rivalry_link_suggestions(club_key,team_id,reason,explanation,evidence)
		VALUES('wikidata:Q902',$1,'NO_RECORDED_MEETING','Name matches.','{}')`, away)
	application := New(Config{AllowedOrigin: "http://127.0.0.1:3000", AdminCLIToken: "owner-secret"},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, NewPostgresProductStore(pool))
	steps := []struct {
		path, body string
		want       int
	}{
		{"/v1/admin/rivalries/bulk", `{"action":"reject","rivalry_ids":["test-derby"]}`, http.StatusBadRequest},
		{"/v1/admin/rivalries/bulk", `{"action":"approve","rivalry_ids":["test-derby"]}`, http.StatusOK},
		{"/v1/admin/rivalries/test-derby/actions", `{"action":"update","changes":{"types":["HISTORIC"]}}`, http.StatusOK},
	}
	for _, step := range steps {
		if response := ownerAdminCall(t, application, http.MethodPost, step.path, step.body); response.Code != step.want {
			t.Fatalf("%s: %d %s", step.body, response.Code, response.Body)
		}
	}
	if kind := queryString(t, pool, `SELECT display_kind||'/'||geographic_scope FROM football.rivalry_definitions WHERE rivalry_id='test-derby'`); kind != "RIVALRY/NATIONAL" {
		t.Fatalf("type correction did not set badge and scope: %s", kind)
	}
	assertLinkSuggestion(t, application, "wikidata:Q902", away)
	link := `{"action":"bind","club_key":"wikidata:Q902","team_id":"` + away + `"}`
	if response := ownerAdminCall(t, application, http.MethodPost, "/v1/admin/rivalry-bindings", link); response.Code != http.StatusOK {
		t.Fatalf("link: %d %s", response.Code, response.Body)
	}
	if queryInt(t, pool, `SELECT count(*) FROM football.rivalry_link_suggestions WHERE team_id=$1`, away) != 0 {
		t.Fatal("suggestion survived the decision")
	}
	var overview RivalryOverview
	response := ownerAdminCall(t, application, http.MethodGet, "/v1/admin/rivalry-overview", "")
	if err := json.Unmarshal(response.Body.Bytes(), &overview); err != nil || response.Code != http.StatusOK {
		t.Fatalf("overview: %v %s", err, response.Body)
	}
}

func assertLinkSuggestion(t *testing.T, application *App, club, team string) {
	t.Helper()
	var queue RivalryLinkQueue
	response := ownerAdminCall(t, application, http.MethodGet, "/v1/admin/rivalry-links", "")
	if err := json.Unmarshal(response.Body.Bytes(), &queue); err != nil {
		t.Fatal(err, response.Body.String())
	}
	index := slices.IndexFunc(queue.Clubs, func(item RivalryMissingClub) bool { return item.ClubKey == club })
	if index < 0 || len(queue.Clubs[index].Suggestions) != 1 || queue.Clubs[index].Suggestions[0].TeamID != team {
		t.Fatalf("link queue: %+v", queue)
	}
}
