package app

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"testing"
	"time"
)

type duplicateResolutionRunnerStub struct {
	syncRunnerStub
	recent *SyncRun
}

func (runner *duplicateResolutionRunnerStub) RecentDuplicateResolution(_ context.Context, day, timezone string, _ time.Duration) (SyncRun, bool, error) {
	if runner.recent != nil && isDuplicateResolutionOf(*runner.recent, scoreRefreshInput{Date: day, Timezone: timezone}) {
		return *runner.recent, true, nil
	}
	return SyncRun{}, false, nil
}

func postDuplicateResolution(application *App, body string, owner bool) (int, map[string]interface{}) {
	headers := map[string]string{}
	if owner {
		headers["Authorization"] = "Bearer owner-secret"
	}
	response := serveDuplicateRoute(application, duplicateRouteCase{method: http.MethodPost, path: "/v1/admin/duplicate-resolution", body: body, headers: headers})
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

// Resolve Duplicates needs the owner and validates the day.
func TestDuplicateResolutionNeedsTheOwnerAndAValidDay(t *testing.T) {
	application, runner := newDuplicateResolutionApp()
	if code, _ := postDuplicateResolution(application, futureMatchday, false); code != http.StatusForbidden || len(runner.started) != 0 {
		t.Fatalf("without owner: %d, started %d", code, len(runner.started))
	}
	if code, _ := postDuplicateResolution(application, `{"date":"05/01/2030"}`, true); code != http.StatusBadRequest {
		t.Fatalf("bad date: %d", code)
	}
}

// Any day, including a future one, runs resolve-duplicates for that matchday only.
func TestDuplicateResolutionStartsOneMatchdayRun(t *testing.T) {
	application, runner := newDuplicateResolutionApp()
	code, payload := postDuplicateResolution(application, futureMatchday, true)
	if code != http.StatusAccepted || len(runner.started) != 1 || payload["reused"] != false {
		t.Fatalf("start: %d %v", code, payload)
	}
	request := runner.started[0]
	args, err := syncCommandArgs(request)
	if err != nil || !strings.HasSuffix(strings.Join(args, " "), "resolve-duplicates --matchday 2030-01-05 --timezone Africa/Lagos") {
		t.Fatalf("command %v %v", args, err)
	}
	if parameters := syncParameters(request); parameters["duplicate_resolution_matchday"] != "2030-01-05" || parameters["score_refresh_matchday"] != nil {
		t.Fatalf("parameters %v", parameters)
	}
}

// A repeated click shortly after a run finished returns that run, without diagnostics.
func TestDuplicateResolutionReusesARecentRun(t *testing.T) {
	application, runner := newDuplicateResolutionApp()
	runner.recent = &SyncRun{ID: "20000000-0000-4000-8000-000000000002", Type: SyncResultRecovery, Status: "SUCCEEDED",
		Parameters: map[string]interface{}{"duplicate_resolution_matchday": "2030-01-05", "duplicate_resolution_timezone": "Africa/Lagos"},
		Summary:    map[string]interface{}{"policy_version": "FixtureMatchdayResolutionV1", "resolved": float64(4), "remaining": []interface{}{}, "log": "hidden"}}
	code, payload := postDuplicateResolution(application, futureMatchday, true)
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
