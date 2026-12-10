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

type duplicateResolutionRunnerStub struct {
	syncRunnerStub
	recent         *SyncRun
	recentDateCorr *SyncRun
	conflictRun    *SyncRun
}

func (runner *duplicateResolutionRunnerStub) Start(ctx context.Context, request SyncRequest) (SyncRun, error) {
	if runner.conflictRun != nil {
		return SyncRun{}, syncConflictError{ActiveRun: *runner.conflictRun}
	}
	return runner.syncRunnerStub.Start(ctx, request)
}

func (runner *duplicateResolutionRunnerStub) RecentDuplicateResolution(_ context.Context, day, timezone string, _ time.Duration) (SyncRun, bool, error) {
	if runner.recent != nil && isDuplicateResolutionOf(*runner.recent, scoreRefreshInput{Date: day, Timezone: timezone}) {
		return *runner.recent, true, nil
	}
	return SyncRun{}, false, nil
}

func (runner *duplicateResolutionRunnerStub) RecentFixtureDateCorrection(_ context.Context, day, timezone string, _ time.Duration) (SyncRun, bool, error) {
	if runner.recentDateCorr != nil && isFixtureDateCorrectionOf(*runner.recentDateCorr, scoreRefreshInput{Date: day, Timezone: timezone}) {
		return *runner.recentDateCorr, true, nil
	}
	return SyncRun{}, false, nil
}

func postAdminMatchdayRoute(application *App, path, body string, headers map[string]string) (int, map[string]interface{}) {
	response := serveDuplicateRoute(application, duplicateRouteCase{method: http.MethodPost, path: path, body: body, headers: headers})
	payload := map[string]interface{}{}
	_ = json.Unmarshal(response.Body.Bytes(), &payload)
	return response.Code, payload
}

func newDuplicateResolutionApp() (*App, *duplicateResolutionRunnerStub) {
	runner := &duplicateResolutionRunnerStub{}
	application := newAdminTestApp(runner)
	application.config.AdminCLIToken = "owner-secret"
	return application, runner
}

const futureMatchday = `{"date":"2030-01-05","timezone":"Africa/Lagos"}`

// Resolve Duplicates and Correct Fixture Dates run one-click from the authenticated
// Admin origin without manual owner credentials, while rejecting unauthorized callers.
func TestMatchdayAdminActionsEnforceAdminAccessWithoutOwnerPrompt(t *testing.T) {
	for _, path := range []string{"/v1/admin/duplicate-resolution", "/v1/admin/fixture-date-correction"} {
		t.Run(path, func(t *testing.T) {
			application, runner := newDuplicateResolutionApp()

			// Trusted Admin origin (no Authorization or owner session) succeeds.
			if code, _ := postAdminMatchdayRoute(application, path, futureMatchday, nil); code != http.StatusAccepted || len(runner.started) != 1 {
				t.Fatalf("trusted admin origin: %d, started %d", code, len(runner.started))
			}

			// Invalid date rejected.
			if code, _ := postAdminMatchdayRoute(application, path, `{"date":"05/01/2030"}`, nil); code != http.StatusBadRequest {
				t.Fatalf("bad date: %d", code)
			}

			// Untrusted origin rejected by adminAccess.
			untrusted := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080"+path, strings.NewReader(futureMatchday))
			untrusted.RemoteAddr = "127.0.0.1:54321"
			untrusted.Header.Set("Origin", "https://evil.example")
			untrusted.Header.Set("Content-Type", "application/json")
			rec := httptest.NewRecorder()
			application.Handler().ServeHTTP(rec, untrusted)
			if rec.Code != http.StatusForbidden {
				t.Fatalf("untrusted origin: %d", rec.Code)
			}

			// Origin-less call without CLI token rejected; valid CLI token accepted.
			noAuth := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080"+path, strings.NewReader(futureMatchday))
			noAuth.RemoteAddr = "127.0.0.1:54321"
			noAuth.Header.Set("Content-Type", "application/json")
			rec = httptest.NewRecorder()
			application.Handler().ServeHTTP(rec, noAuth)
			if rec.Code != http.StatusForbidden {
				t.Fatalf("origin-less without token: %d", rec.Code)
			}

			cliAuth := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080"+path, strings.NewReader(futureMatchday))
			cliAuth.RemoteAddr = "127.0.0.1:54321"
			cliAuth.Header.Set("Authorization", "Bearer owner-secret")
			cliAuth.Header.Set("Content-Type", "application/json")
			rec = httptest.NewRecorder()
			application.Handler().ServeHTTP(rec, cliAuth)
			if rec.Code != http.StatusAccepted {
				t.Fatalf("CLI with valid token: %d %s", rec.Code, rec.Body.String())
			}

			// Non-JSON Content-Type rejected (CSRF protection).
			badCT := localAdminTestRequest(http.MethodPost, path, strings.NewReader(futureMatchday))
			badCT.Header.Set("Content-Type", "text/plain")
			rec = httptest.NewRecorder()
			application.Handler().ServeHTTP(rec, badCT)
			if rec.Code != http.StatusUnsupportedMediaType {
				t.Fatalf("non-JSON content-type: %d", rec.Code)
			}
		})
	}
}

// Any day, including a future one, runs resolve-duplicates for that matchday only.
func TestDuplicateResolutionStartsOneMatchdayRun(t *testing.T) {
	application, runner := newDuplicateResolutionApp()
	code, payload := postAdminMatchdayRoute(application, "/v1/admin/duplicate-resolution", futureMatchday, nil)
	if code != http.StatusAccepted || len(runner.started) != 1 || payload["reused"] != false {
		t.Fatalf("start: %d %v", code, payload)
	}
	request := runner.started[0]
	args, err := syncCommandArgs(request)
	if err != nil || !strings.HasSuffix(strings.Join(args, " "), "resolve-duplicates --matchday 2030-01-05 --timezone Africa/Lagos") {
		t.Fatalf("command %v %v", args, err)
	}
	if parameters := syncParameters(request); parameters["duplicate_resolution_matchday"] != "2030-01-05" || parameters["score_refresh_matchday"] != nil || parameters["date_correction_matchday"] != nil {
		t.Fatalf("parameters %v", parameters)
	}
}

// Correct Fixture Dates dispatches correct-fixture-dates on the DUPLICATE_RESOLUTION lane
// and round-trips through syncRequestFromRun for interruption recovery.
func TestFixtureDateCorrectionStartsAndRoundTripsMatchdayRun(t *testing.T) {
	application, runner := newDuplicateResolutionApp()
	code, payload := postAdminMatchdayRoute(application, "/v1/admin/fixture-date-correction", futureMatchday, nil)
	if code != http.StatusAccepted || len(runner.started) != 1 {
		t.Fatalf("start: %d %v", code, payload)
	}
	if payload["reused"] != false {
		t.Fatalf("expected fresh run: %v", payload)
	}
	request := runner.started[0]
	args, err := syncCommandArgs(request)
	if err != nil || !strings.HasSuffix(strings.Join(args, " "), "correct-fixture-dates --matchday 2030-01-05 --timezone Africa/Lagos") {
		t.Fatalf("command %v %v", args, err)
	}
	params := syncParameters(request)
	got := [3]interface{}{params["date_correction_matchday"], params["date_correction_timezone"], params["duplicate_resolution_matchday"]}
	if got != [3]interface{}{"2030-01-05", "Africa/Lagos", "2030-01-05"} {
		t.Fatalf("parameters %v", params)
	}
	rebuilt := syncRequestFromRun(SyncRun{ID: "run-1", Type: SyncResultRecovery, Parameters: params})
	if [3]string{rebuilt.DateCorrectionMatchday, rebuilt.DateCorrectionTimezone, rebuilt.DuplicateResolutionMatchday} != [3]string{"2030-01-05", "Africa/Lagos", ""} {
		t.Fatalf("syncRequestFromRun %+v", rebuilt)
	}
}

// Repeated clicks reuse a recent finished run or join an active one; another day gets 409.
func TestFixtureDateCorrectionReusesJoinsAndConflicts(t *testing.T) {
	application, runner := newDuplicateResolutionApp()
	runner.recentDateCorr = &SyncRun{
		ID: "30000000-0000-4000-8000-000000000003", Type: SyncResultRecovery, Status: "SUCCEEDED",
		Parameters: map[string]interface{}{"date_correction_matchday": "2030-01-05", "date_correction_timezone": "Africa/Lagos", "duplicate_resolution_matchday": "2030-01-05"},
		Summary:    map[string]interface{}{"policy_version": "FixtureDateCorrectionV1", "fixtures_examined": float64(12), "relocated": float64(2), "log": "hidden"},
	}
	code, payload := postAdminMatchdayRoute(application, "/v1/admin/fixture-date-correction", futureMatchday, nil)
	result, _ := payload["result"].(map[string]interface{})
	if code != http.StatusOK || payload["reused"] != true || result["relocated"] != float64(2) || len(runner.started) != 0 {
		t.Fatalf("reuse: %d %v", code, payload)
	}
	if _, leaked := result["log"]; leaked {
		t.Fatalf("diagnostics leaked: %v", result)
	}

	runner.recentDateCorr = nil
	runner.conflictRun = &SyncRun{
		ID: "40000000-0000-4000-8000-000000000004", Type: SyncResultRecovery, Status: "RUNNING",
		Parameters: map[string]interface{}{"date_correction_matchday": "2030-01-05", "date_correction_timezone": "Africa/Lagos"},
	}
	code, payload = postAdminMatchdayRoute(application, "/v1/admin/fixture-date-correction", futureMatchday, nil)
	if code != http.StatusAccepted || payload["reused"] != true || payload["run_id"] != "40000000-0000-4000-8000-000000000004" {
		t.Fatalf("join active: %d %v", code, payload)
	}
	code, _ = postAdminMatchdayRoute(application, "/v1/admin/fixture-date-correction", `{"date":"2030-01-06","timezone":"Africa/Lagos"}`, nil)
	if code != http.StatusConflict {
		t.Fatalf("different day conflict: %d", code)
	}
}

// A repeated click shortly after a run finished returns that run, without diagnostics.
func TestDuplicateResolutionReusesARecentRun(t *testing.T) {
	application, runner := newDuplicateResolutionApp()
	runner.recent = &SyncRun{ID: "20000000-0000-4000-8000-000000000002", Type: SyncResultRecovery, Status: "SUCCEEDED",
		Parameters: map[string]interface{}{"duplicate_resolution_matchday": "2030-01-05", "duplicate_resolution_timezone": "Africa/Lagos"},
		Summary:    map[string]interface{}{"policy_version": "FixtureMatchdayResolutionV1", "resolved": float64(4), "remaining": []interface{}{}, "log": "hidden"}}
	code, payload := postAdminMatchdayRoute(application, "/v1/admin/duplicate-resolution", futureMatchday, nil)
	result, _ := payload["result"].(map[string]interface{})
	if code != http.StatusOK || payload["reused"] != true || result["resolved"] != float64(4) || len(runner.started) != 0 {
		t.Fatalf("reuse: %d %v", code, payload)
	}
	if _, leaked := result["log"]; leaked {
		t.Fatalf("diagnostics leaked: %v", result)
	}
}

// The nightly sweep's last run also runs the bounded governed deletion cycle (#883).
func TestScheduledLastRunRunsGovernedDeletion(t *testing.T) {
	request := SyncRequest{Type: SyncResultRecovery, DuplicateResolutionMatchday: "2030-01-05",
		DuplicateResolutionTimezone: "UTC", DuplicateResolutionDeletion: true}
	args, ok := duplicateResolutionArgs(request)
	if !ok || !strings.HasSuffix(strings.Join(args, " "), "--governed-deletion-minutes 45") {
		t.Fatalf("args = %v", args)
	}
	request.DuplicateResolutionDeletion = false
	if args, _ := duplicateResolutionArgs(request); strings.Contains(strings.Join(args, " "), "governed-deletion") {
		t.Fatalf("a matchday run deletes nothing: %v", args)
	}
}

func TestCompetitionScopedDuplicateResolutionAndDateCorrection(t *testing.T) {
	application, runner := newDuplicateResolutionApp()
	compA := "11111111-1111-4111-8111-111111111111"

	code, _ := postAdminMatchdayRoute(application, "/v1/admin/duplicate-resolution", `{"date":"2030-01-05","timezone":"Africa/Lagos","competition_id":"bad"}`, nil)
	if code != http.StatusBadRequest {
		t.Fatalf("invalid competition_id: %d", code)
	}

	code, _ = postAdminMatchdayRoute(application, "/v1/admin/duplicate-resolution", `{"date":"2030-01-05","timezone":"Africa/Lagos","competition_id":"`+compA+`"}`, nil)
	if code != http.StatusAccepted || len(runner.started) != 1 || runner.started[0].IntegrityCompetitionID != compA {
		t.Fatalf("duplicate resolution: %d started=%+v", code, runner.started)
	}
	dupArgs, ok := duplicateResolutionArgs(runner.started[0])
	if !ok || !strings.Contains(strings.Join(dupArgs, " "), "--competition-id "+compA) {
		t.Fatalf("dupArgs = %v", dupArgs)
	}
	dupView := duplicateResolutionView(SyncRun{
		ID: "run-dup", Type: SyncResultRecovery, Status: "SUCCEEDED",
		Parameters: syncParameters(runner.started[0]),
	}, false)
	if dupView.CompetitionID != compA {
		t.Fatalf("dupView.CompetitionID = %q", dupView.CompetitionID)
	}

	code, _ = postAdminMatchdayRoute(application, "/v1/admin/fixture-date-correction", `{"date":"2030-01-05","timezone":"Africa/Lagos","competition_id":"`+compA+`"}`, nil)
	if code != http.StatusAccepted || len(runner.started) != 2 || runner.started[1].IntegrityCompetitionID != compA {
		t.Fatalf("date correction: %d started=%+v", code, runner.started)
	}
	dateArgs, ok := dateCorrectionArgs(runner.started[1])
	if !ok || !strings.Contains(strings.Join(dateArgs, " "), "--competition-id "+compA) {
		t.Fatalf("dateArgs = %v", dateArgs)
	}
	dateView := fixtureDateCorrectionView(SyncRun{
		ID: "run-date", Type: SyncResultRecovery, Status: "SUCCEEDED",
		Parameters: syncParameters(runner.started[1]),
	}, false)
	if dateView.CompetitionID != compA {
		t.Fatalf("dateView.CompetitionID = %q", dateView.CompetitionID)
	}
	rebuilt := syncRequestFromRun(SyncRun{ID: "run-comp", Type: SyncResultRecovery, Parameters: syncParameters(runner.started[1])})
	if rebuilt.IntegrityCompetitionID != compA {
		t.Fatalf("syncRequestFromRun IntegrityCompetitionID = %q", rebuilt.IntegrityCompetitionID)
	}
}
