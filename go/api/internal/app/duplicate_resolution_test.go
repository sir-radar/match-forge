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

// Resolve Duplicates needs the owner, accepts past and future days, runs
// resolve-duplicates in its own lane and coalesces repeated clicks.
func TestDuplicateResolutionStartsOneMatchdayRun(t *testing.T) {
	runner := &duplicateResolutionRunnerStub{}
	application := newAdminTestApp(runner)
	application.config.AdminCLIToken = "owner-secret"
	body := `{"date":"2030-01-05","timezone":"Africa/Lagos"}`
	if code, _ := postDuplicateResolution(application, body, false); code != http.StatusForbidden || len(runner.started) != 0 {
		t.Fatalf("without owner: %d, started %d", code, len(runner.started))
	}
	code, payload := postDuplicateResolution(application, body, true)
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
	if code, _ := postDuplicateResolution(application, `{"date":"05/01/2030"}`, true); code != http.StatusBadRequest {
		t.Fatalf("bad date: %d", code)
	}

	recent := SyncRun{ID: "20000000-0000-4000-8000-000000000002", Type: SyncResultRecovery, Status: "SUCCEEDED",
		Parameters: map[string]interface{}{"duplicate_resolution_matchday": "2030-01-05", "duplicate_resolution_timezone": "Africa/Lagos"},
		Summary:    map[string]interface{}{"policy_version": "FixtureMatchdayResolutionV1", "resolved": float64(4), "remaining": []interface{}{}, "log": "hidden"}}
	runner.recent = &recent
	code, payload = postDuplicateResolution(application, body, true)
	result, _ := payload["result"].(map[string]interface{})
	if code != http.StatusOK || payload["reused"] != true || result["resolved"] != float64(4) || len(runner.started) != 1 {
		t.Fatalf("reuse: %d %v", code, payload)
	}
	if _, leaked := result["log"]; leaked {
		t.Fatalf("diagnostics leaked: %v", result)
	}
}
