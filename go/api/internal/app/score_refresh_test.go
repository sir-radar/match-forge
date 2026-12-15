package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type scoreRefreshRunnerStub struct {
	syncRunnerStub
	recent *SyncRun
}

func (runner *scoreRefreshRunnerStub) RecentScoreRefresh(_ context.Context, day, timezone string, _ time.Duration) (SyncRun, bool, error) {
	if runner.recent != nil && isScoreRefreshOf(*runner.recent, scoreRefreshInput{Date: day, Timezone: timezone}) {
		return *runner.recent, true, nil
	}
	return SyncRun{}, false, nil
}

func refreshRun(status, day, timezone string) SyncRun {
	return SyncRun{
		ID: "20000000-0000-4000-8000-000000000001", Type: SyncResultRecovery, Status: status,
		Parameters: map[string]interface{}{"score_refresh_matchday": day, "score_refresh_timezone": timezone},
		Summary: map[string]interface{}{"recovered": float64(2), "log": "hidden",
			"matchday":       map[string]interface{}{"VERIFIED": float64(10), "UNRESOLVED": float64(1)},
			"fixture_states": map[string]interface{}{"f1": "VERIFIED"}},
	}
}

func postScoreRefresh(t *testing.T, app *App, body string) (*httptest.ResponseRecorder, map[string]interface{}) {
	t.Helper()
	response := httptest.NewRecorder()
	app.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodPost, "/v1/score-refresh", strings.NewReader(body)))
	payload := map[string]interface{}{}
	_ = json.Unmarshal(response.Body.Bytes(), &payload)
	return response, payload
}

func TestScoreRefreshStartsOneMatchdayRecovery(t *testing.T) {
	runner := &scoreRefreshRunnerStub{}
	response, payload := postScoreRefresh(t, newAdminTestApp(runner), `{"date":"2026-11-29","timezone":"Africa/Lagos"}`)
	if response.Code != http.StatusAccepted || len(runner.started) != 1 {
		t.Fatalf("status %d, started %d: %s", response.Code, len(runner.started), response.Body)
	}
	if payload["reused"] != false || payload["run_id"] == "" {
		t.Fatalf("unexpected payload %v", payload)
	}
	assertMatchdayRecovery(t, runner.started[0], "2026-11-29", "Africa/Lagos")
}

// assertMatchdayRecovery checks that a started run recovers exactly one matchday.
func assertMatchdayRecovery(t *testing.T, request SyncRequest, day, timezone string) {
	t.Helper()
	if request.Type != SyncResultRecovery || request.ScoreRefreshMatchday != day ||
		request.ScoreRefreshTimezone != timezone || request.Date != "" || request.FixtureID != "" {
		t.Fatalf("unexpected request %+v", request)
	}
	args, err := syncCommandArgs(request)
	if err != nil || !strings.Contains(strings.Join(args, " "), "recover-results --matchday "+day+" --timezone "+timezone) {
		t.Fatalf("command %v %v", args, err)
	}
	if parameters := syncParameters(request); parameters["score_refresh_matchday"] != day || parameters["score_refresh_timezone"] != timezone {
		t.Fatalf("parameters %v", parameters)
	}
}

func TestScoreRefreshReusesARecentRunOfTheSameMatchday(t *testing.T) {
	recent := refreshRun("SUCCEEDED", "2026-11-29", "Africa/Lagos")
	runner := &scoreRefreshRunnerStub{recent: &recent}
	response, payload := postScoreRefresh(t, newAdminTestApp(runner), `{"date":"2026-11-29","timezone":"Africa/Lagos"}`)
	if response.Code != http.StatusOK || len(runner.started) != 0 || payload["reused"] != true || payload["recovered"] != float64(2) {
		t.Fatalf("recent: %d %v", response.Code, payload)
	}
	if _, leaked := payload["summary"]; leaked || strings.Contains(response.Body.String(), "hidden") {
		t.Fatalf("diagnostics leaked: %s", response.Body)
	}
}

func TestScoreRefreshJoinsTheActiveRunOfTheSameMatchdayOnly(t *testing.T) {
	active := refreshRun("RUNNING", "2026-11-30", "Africa/Lagos")
	runner := &scoreRefreshRunnerStub{syncRunnerStub: syncRunnerStub{startErr: syncConflictError{ActiveRun: active}}}
	response, payload := postScoreRefresh(t, newAdminTestApp(runner), `{"date":"2026-11-30","timezone":"Africa/Lagos"}`)
	if response.Code != http.StatusAccepted || payload["reused"] != true || payload["status"] != "RUNNING" {
		t.Fatalf("join: %d %v", response.Code, payload)
	}
	// Another matchday's refresh holds the lane: busy, never a join.
	response, _ = postScoreRefresh(t, newAdminTestApp(runner), `{"date":"2026-11-28","timezone":"Africa/Lagos"}`)
	if response.Code != http.StatusConflict || response.Header().Get("Retry-After") == "" {
		t.Fatalf("busy: %d %s", response.Code, response.Body)
	}
}

func TestScoreRefreshRejectsInvalidAndFutureMatchdays(t *testing.T) {
	future := time.Now().AddDate(0, 0, 3).Format("2006-01-02")
	for _, body := range []string{
		`{"date":"2026-13-01","timezone":"UTC"}`, `{"date":"2026-11-29","timezone":"Mars/Base"}`,
		`{"date":"2026-11-29","timezone":"Local"}`, `{"date":"2026-11-29","extra":1}`,
		`{"date":"` + future + `","timezone":"UTC"}`, `not json`,
	} {
		runner := &scoreRefreshRunnerStub{}
		response, _ := postScoreRefresh(t, newAdminTestApp(runner), body)
		if response.Code != http.StatusBadRequest || len(runner.started) != 0 {
			t.Fatalf("%s: %d %s", body, response.Code, response.Body)
		}
	}
}

func TestScoreRefreshStatusOnlyServesScoreRefreshRuns(t *testing.T) {
	app := newAdminTestApp(&scoreRefreshRunnerStub{})
	response := httptest.NewRecorder()
	// The stub's Get returns an OpenFootball run, which is not a score refresh.
	app.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/score-refresh/20000000-0000-4000-8000-000000000001", nil))
	if response.Code != http.StatusNotFound {
		t.Fatalf("status %d: %s", response.Code, response.Body)
	}
	view := scoreRefreshView(refreshRun("SUCCEEDED", "2026-11-29", "UTC"), false)
	if view.Date != "2026-11-29" || *view.Recovered != 2 || view.States["UNRESOLVED"] != 1 || view.FixtureStates["f1"] != "VERIFIED" {
		t.Fatalf("view %+v", view)
	}
}

func TestScoreRefreshValidatesOriginContentTypeAndCrossMatchdayCooldown(t *testing.T) {
	runner := &scoreRefreshRunnerStub{}
	application := newAdminTestApp(runner)

	// Disallowed Origin is rejected with 403.
	badOrigin := httptest.NewRequest(http.MethodPost, "/v1/score-refresh", strings.NewReader(`{"date":"2026-11-29","timezone":"UTC"}`))
	badOrigin.Header.Set("Origin", "https://evil.example")
	badOrigin.Header.Set("Content-Type", "application/json")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, badOrigin)
	if response.Code != http.StatusForbidden || len(runner.started) != 0 {
		t.Fatalf("bad origin: %d started=%d", response.Code, len(runner.started))
	}

	// Non-JSON Content-Type is rejected with 415.
	badType := httptest.NewRequest(http.MethodPost, "/v1/score-refresh", strings.NewReader(`{"date":"2026-11-29","timezone":"UTC"}`))
	badType.Header.Set("Origin", "http://127.0.0.1:3000")
	badType.Header.Set("Content-Type", "text/plain")
	response = httptest.NewRecorder()
	application.Handler().ServeHTTP(response, badType)
	if response.Code != http.StatusUnsupportedMediaType || len(runner.started) != 0 {
		t.Fatalf("bad content-type: %d started=%d", response.Code, len(runner.started))
	}

	// Valid request starts a refresh; an immediate request for a different matchday hits cooldown (429).
	first := httptest.NewRequest(http.MethodPost, "/v1/score-refresh", strings.NewReader(`{"date":"2026-11-29","timezone":"UTC"}`))
	first.Header.Set("Origin", "http://127.0.0.1:3000")
	first.Header.Set("Content-Type", "application/json")
	response = httptest.NewRecorder()
	application.Handler().ServeHTTP(response, first)
	if response.Code != http.StatusAccepted || len(runner.started) != 1 {
		t.Fatalf("first valid refresh: %d started=%d", response.Code, len(runner.started))
	}

	second := httptest.NewRequest(http.MethodPost, "/v1/score-refresh", strings.NewReader(`{"date":"2026-11-28","timezone":"UTC"}`))
	second.Header.Set("Origin", "http://127.0.0.1:3000")
	second.Header.Set("Content-Type", "application/json")
	response = httptest.NewRecorder()
	application.Handler().ServeHTTP(response, second)
	if response.Code != http.StatusTooManyRequests || response.Header().Get("Retry-After") == "" || len(runner.started) != 1 {
		t.Fatalf("cross-matchday cooldown: %d retry-after=%q started=%d", response.Code, response.Header().Get("Retry-After"), len(runner.started))
	}
}

func TestScoreRefreshRejectsInvalidCompetitionUUID(t *testing.T) {
	runner := &scoreRefreshRunnerStub{}
	application := newAdminTestApp(runner)

	badResp, _ := postScoreRefresh(t, application, `{"date":"2026-11-29","timezone":"Africa/Lagos","competition_id":"not-a-uuid"}`)
	if badResp.Code != http.StatusBadRequest || len(runner.started) != 0 {
		t.Fatalf("invalid competition_id: %d started=%d", badResp.Code, len(runner.started))
	}
}

func TestScoreRefreshCompetitionScopedStartsConcurrently(t *testing.T) {
	runner := &scoreRefreshRunnerStub{}
	application := newAdminTestApp(runner)

	compA := "11111111-1111-4111-8111-111111111111"
	compB := "22222222-2222-4222-8222-222222222222"
	respA, _ := postScoreRefresh(t, application, `{"date":"2026-11-29","timezone":"Africa/Lagos","competition_id":"`+compA+`"}`)
	respB, _ := postScoreRefresh(t, application, `{"date":"2026-11-29","timezone":"Africa/Lagos","competition_id":"`+compB+`"}`)
	if respA.Code != http.StatusAccepted || respB.Code != http.StatusAccepted || len(runner.started) != 2 {
		t.Fatalf("concurrent competitions: A=%d B=%d started=%d", respA.Code, respB.Code, len(runner.started))
	}
	if runner.started[0].IntegrityCompetitionID != compA || runner.started[1].IntegrityCompetitionID != compB {
		t.Fatalf("competition_id in started: %+v", runner.started)
	}
	view := scoreRefreshView(SyncRun{
		ID: "run-a", Type: SyncResultRecovery, Status: "SUCCEEDED",
		Parameters: syncParameters(runner.started[0]),
	}, false)
	if view.CompetitionID != compA {
		t.Fatalf("view.CompetitionID = %q", view.CompetitionID)
	}
	argsA, err := syncCommandArgs(runner.started[0])
	if err != nil || !strings.Contains(strings.Join(argsA, " "), "--competition-id "+compA) {
		t.Fatalf("argsA = %v %v", argsA, err)
	}
	if params := syncParameters(runner.started[0]); params["competition_id"] != compA {
		t.Fatalf("paramsA = %v", params)
	}
}

type activeScoreRefreshStub struct {
	scoreRefreshRunnerStub
	active map[string]SyncRun
}

func (runner *activeScoreRefreshStub) ActiveScoreRefresh(_ context.Context, day, timezone, competitionID string) (SyncRun, bool, error) {
	for _, key := range []string{competitionID, ""} {
		if run, ok := runner.active[day+"|"+timezone+"|"+key]; ok {
			return run, true, nil
		}
	}
	return SyncRun{}, false, nil
}

func TestScoreRefreshViewExposesOnlySafeProgressAndOutcome(t *testing.T) {
	running := refreshRun("RUNNING", "2026-12-11", "UTC")
	running.Summary["progress"] = map[string]interface{}{"phase": "PROVIDERS", "providers_total": float64(4),
		"providers_completed": float64(2), "fixtures_in_scope": float64(31), "raw": "Traceback api key"}
	view := scoreRefreshView(running, false)
	if view.Progress["phase"] != "PROVIDERS" || view.Progress["providers_completed"] != 2 || view.Progress["fixtures_in_scope"] != 31 || view.Result != nil {
		t.Fatalf("running view %+v", view)
	}
	if _, leaked := view.Progress["raw"]; leaked {
		t.Fatalf("diagnostics leaked: %+v", view.Progress)
	}
	done := refreshRun("SUCCEEDED", "2026-12-11", "UTC")
	done.Summary["provider_errors"] = map[string]interface{}{"soccerway": "HTTP 503 from upstream"}
	done.Summary["result"] = map[string]interface{}{"outcome": "PARTIAL", "refreshed": float64(3),
		"providers_failed": float64(1), "detail": "HTTP 503"}
	body, _ := json.Marshal(scoreRefreshView(done, false))
	if text := string(body); !strings.Contains(text, `"outcome":"PARTIAL"`) || strings.Contains(text, "503") || strings.Contains(text, "hidden") {
		t.Fatalf("finished view %s", text)
	}
	done.Summary["result"] = map[string]interface{}{"outcome": "SOMETHING_ELSE"}
	if scoreRefreshView(done, false).Result != nil {
		t.Fatal("unknown outcome must not be served")
	}
}

func TestScoreRefreshLookupRejoinsTheRunningRefreshOfItsScope(t *testing.T) {
	competition := "30000000-0000-4000-8000-000000000003"
	dayWide := refreshRun("RUNNING", "2026-12-11", "Africa/Lagos")
	app := newAdminTestApp(&activeScoreRefreshStub{active: map[string]SyncRun{"2026-12-11|Africa/Lagos|": dayWide}})
	get := func(query string) *httptest.ResponseRecorder {
		response := httptest.NewRecorder()
		app.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/score-refresh?"+query, nil))
		return response
	}
	if response := get("date=2026-12-11&timezone=Africa/Lagos"); response.Code != http.StatusOK || !strings.Contains(response.Body.String(), dayWide.ID) {
		t.Fatalf("day-wide: %d %s", response.Code, response.Body)
	}
	// A competition is covered by the day-wide refresh already running.
	if response := get("date=2026-12-11&timezone=Africa/Lagos&competition_id=" + competition); response.Code != http.StatusOK {
		t.Fatalf("competition: %d %s", response.Code, response.Body)
	}
	if response := get("date=2026-12-10&timezone=Africa/Lagos"); response.Code != http.StatusNoContent {
		t.Fatalf("idle day: %d %s", response.Code, response.Body)
	}
	for _, bad := range []string{"date=11-12-2026", "date=2026-12-11&timezone=Mars/Base", "date=2026-12-11&competition_id=x"} {
		if response := get(bad); response.Code != http.StatusBadRequest {
			t.Fatalf("%s: %d", bad, response.Code)
		}
	}
}

func TestRecoverySignalSQLIncludesSoccerVital(t *testing.T) {
	if !strings.Contains(recoverySignalSQL, "'soccervital'") {
		t.Fatalf("recoverySignalSQL must include soccervital as a routed recovery provider")
	}
}

func TestScoreRefreshViewSeparatesExecutionAndCoverageStatusAndExposesOutcomes(t *testing.T) {
	run := refreshRun("SUCCEEDED", "2026-12-15", "UTC")
	run.Summary["execution_status"] = "SUCCEEDED"
	run.Summary["coverage_status"] = "INCOMPLETE"
	run.Summary["result"] = map[string]interface{}{
		"outcome":                  "COMPLETE",
		"execution_status":         "SUCCEEDED",
		"coverage_status":          "INCOMPLETE",
		"refreshed":                float64(2),
		"consensus_applied":        float64(1),
		"waiting_for_verification": float64(1),
		"waiting_for_repair":       float64(1),
	}
	run.Summary["fixture_outcomes"] = map[string]interface{}{
		"f1": map[string]interface{}{
			"disposition":       "CONSENSUS_APPLIED",
			"reason":            "Majority consensus applied; awaiting verification",
			"consensus_applied": true,
		},
	}
	view := scoreRefreshView(run, false)
	if view.ExecutionStatus != "SUCCEEDED" || view.CoverageStatus != "INCOMPLETE" {
		t.Fatalf("unexpected statuses: exec=%q cov=%q", view.ExecutionStatus, view.CoverageStatus)
	}
	if view.Result["consensus_applied"] != 1 || view.Result["waiting_for_verification"] != 1 {
		t.Fatalf("unexpected result counts: %v", view.Result)
	}
	if view.FixtureOutcomes["f1"].Disposition != "CONSENSUS_APPLIED" || !view.FixtureOutcomes["f1"].ConsensusApplied {
		t.Fatalf("unexpected fixture outcomes: %v", view.FixtureOutcomes)
	}
}
