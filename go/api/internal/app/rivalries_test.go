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

func TestServingDatabaseFixtureRivalryAndFilters(t *testing.T) {
	pool := servingDatabasePool(t)
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Rivalry")
	kickoff := time.Date(2031, time.March, 2, 15, 0, 0, 0, time.UTC)
	derby := seedFixtureForSeason(t, pool, competition, away, home, season, kickoff) // reversed order
	_, other, _, _ := seedServingFixtureIdentities(t, pool, "Rivalry other")
	plain := seedFixtureForSeason(t, pool, competition, home, other, season, kickoff.Add(time.Hour))
	seedRivalry(t, pool, home, away, "VERIFIED")
	t.Cleanup(func() {
		mustExec(t, pool, `DELETE FROM football.rivalry_definitions WHERE rivalry_id='test-derby'`)
		mustExec(t, pool, `DELETE FROM football.rivalry_team_bindings WHERE club_key IN ('wikidata:Q901','wikidata:Q902')`)
	})
	store := NewPostgresProductStore(pool)
	ids := func(rivalry string) map[string]*FixtureRivalry {
		groups, err := store.Fixtures(context.Background(), FixtureFilters{
			Start: kickoff.Add(-time.Hour), End: kickoff.Add(3 * time.Hour), CompetitionID: competition, Rivalry: rivalry})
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
	all := ids("")
	if len(all) != 2 || all[derby] == nil || all[derby].Name != "Test derby" || all[derby].Kind != "DERBY" || all[plain] != nil {
		t.Fatalf("classification: %+v", all)
	}
	if only := ids("only"); len(only) != 1 || only[derby] == nil {
		t.Fatalf("only: %+v", only)
	}
	excluded := ids("exclude")
	if _, kept := excluded[plain]; !kept || len(excluded) != 1 {
		t.Fatalf("exclude: %+v", excluded)
	}
	// Forecast availability is untouched by the registry.
	if queryString(t, pool, `SELECT forecast_availability FROM football.product_fixtures WHERE fixture_id=$1`, derby) != "SOURCE_DATA_INCOMPLETE" {
		t.Fatal("forecast state changed")
	}
	mustExec(t, pool, `UPDATE football.rivalry_definitions SET review_status='CANDIDATE' WHERE rivalry_id='test-derby'`)
	if got := ids(""); got[derby] != nil {
		t.Fatal("unverified candidate shown")
	}
}

func TestServingDatabaseRivalryAdminActionsAreAudited(t *testing.T) {
	pool := servingDatabasePool(t)
	_, home, away, _ := seedServingFixtureIdentities(t, pool, "Rivalry admin")
	seedRivalry(t, pool, home, away, "CANDIDATE")
	t.Cleanup(func() {
		mustExec(t, pool, `DELETE FROM football.rivalry_definitions WHERE rivalry_id='test-derby'`)
		mustExec(t, pool, `DELETE FROM football.rivalry_team_bindings WHERE club_key IN ('wikidata:Q901','wikidata:Q902')`)
	})
	application := New(Config{AllowedOrigin: "http://127.0.0.1:3000", AdminCLIToken: "owner-secret"},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, NewPostgresProductStore(pool))
	post := func(path, body string) *httptest.ResponseRecorder {
		request := localAdminTestRequest(http.MethodPost, path, strings.NewReader(body))
		request.Header.Set("Authorization", "Bearer owner-secret")
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, request)
		return response
	}
	if response := post("/v1/admin/rivalries/test-derby/actions", `{"action":"disable","reason":"r","confirmed":true}`); response.Code != http.StatusConflict {
		t.Fatalf("candidate disabled: %d %s", response.Code, response.Body)
	}
	if response := post("/v1/admin/rivalries/test-derby/actions", `{"action":"approve","reason":"checked","confirmed":true,"source_url":"https://example.org/derby"}`); response.Code != http.StatusOK {
		t.Fatalf("approve: %d %s", response.Code, response.Body)
	}
	body := `{"action":"update","reason":"fix","confirmed":true,"changes":{"name":"Renamed derby","types":["SAME_CITY","HISTORIC"]}}`
	if response := post("/v1/admin/rivalries/test-derby/actions", body); response.Code != http.StatusOK {
		t.Fatalf("update: %d %s", response.Code, response.Body)
	}
	if response := post("/v1/admin/rivalry-bindings", `{"action":"reject","club_key":"wikidata:Q901","team_id":"`+home+`","reason":"wrong club","confirmed":true}`); response.Code != http.StatusOK {
		t.Fatalf("binding: %d %s", response.Code, response.Body)
	}
	request := localAdminTestRequest(http.MethodGet, "/v1/admin/rivalries/test-derby", nil)
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	var detail RivalryDetail
	if err := json.Unmarshal(response.Body.Bytes(), &detail); err != nil {
		t.Fatal(err, response.Body.String())
	}
	if detail.Status != "VERIFIED" || detail.Name != "Renamed derby" || len(detail.Events) != 2 || detail.Revision != 3 {
		t.Fatalf("detail: %+v", detail)
	}
	if !strings.Contains(string(detail.References), "example.org/derby") {
		t.Fatal("reference not recorded")
	}
	if queryInt(t, pool, `SELECT count(*) FROM football.rivalry_team_bindings WHERE team_id=$1 AND status='REJECTED'`, home) != 1 {
		t.Fatal("binding rejection not stored")
	}
}
