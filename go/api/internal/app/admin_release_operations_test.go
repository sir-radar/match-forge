package app

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const testReleaseOperation = "history-backfill"

func operationReleaseFixture(t *testing.T) (string, []byte) {
	t.Helper()
	sha := strings.Repeat("a", 40)
	const key = testReleaseOperation
	state := releaseState{
		Running: &ReleaseRunning{SHA: sha, Verified: true},
		Releases: []ReleaseRecord{{
			SHA: sha, Kind: "MERGE", State: "SUCCEEDED", OperationIDs: []string{key},
			ServiceDeployedAt: "2026-11-19T01:04:40Z", RolloutState: "SERVICE_DEPLOYED",
		}},
		Operations: map[string]ReleaseOperationDefinition{key: {ID: key, SourcePR: 369}},
		OperationProgress: map[string]ReleaseOperationProgress{
			key: {Status: "FAILED", RetryToken: retryFixtureToken},
		},
	}
	data, err := json.Marshal(state)
	if err != nil {
		t.Fatal(err)
	}
	return sha, data
}

func TestReleaseOperationProjectionKeepsServicesHealthy(t *testing.T) {
	sha, data := operationReleaseFixture(t)
	view := projectReleases(data, sha, time.Now())
	if !view.ServingMatches || view.LatestMerged.Gates.Service == "FAIL" ||
		view.LatestMerged.OperationsCompletedAt != "" || view.LatestMerged.Operations[0].Status != "FAILED" {
		t.Fatalf("operation failure affected service deployment projection: %+v", view)
	}
	if len(view.ActiveOperations) != 1 || view.ActiveOperations[0].ID != testReleaseOperation {
		t.Fatalf("missing outstanding operation: %+v", view.ActiveOperations)
	}

}

func TestReleaseOperationRetryIsCommitScoped(t *testing.T) {
	application, root := buildCacheApp(t, true)
	_, data := operationReleaseFixture(t)
	if err := os.WriteFile(filepath.Join(root, releaseStatePath), data, 0o600); err != nil {
		t.Fatal(err)
	}

	post := func(origin, token string) int {
		form, err := json.Marshal(operationRetryRequest{OperationID: testReleaseOperation, RequestID: token})
		if err != nil {
			t.Fatal(err)
		}
		request := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080/v1/admin/releases/operations/retry", strings.NewReader(string(form)))
		request.RemoteAddr = "127.0.0.1:12345"
		request.Header.Set("Origin", origin)
		request.Header.Set("Content-Type", "application/json")
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, request)
		return response.Code
	}
	if status := post("http://untrusted.invalid", retryFixtureToken); status != http.StatusForbidden {
		t.Fatalf("untrusted retry returned %d", status)
	}
	if status := post("http://127.0.0.1:3000", strings.Repeat("a", 32)); status != http.StatusConflict {
		t.Fatalf("stale retry returned %d", status)
	}
	if status := post("http://127.0.0.1:3000", retryFixtureToken); status != http.StatusAccepted {
		t.Fatalf("valid retry returned %d", status)
	}
	if _, err := os.Stat(filepath.Join(root, releaseRequestsPath, "operation-retry-"+retryFixtureToken+".json")); err != nil {
		t.Fatal(err)
	}
}

func TestReleaseProjectionReportsFlatOperationMeasurements(t *testing.T) {
	const raw = `{"running":{"sha":"a"},"releases":[{"release_id":"r1","operation_ids":["external","recovery"]}],
	"operations":{"external":{"id":"external"},"recovery":{"id":"recovery"}},
	"operation_progress":{
		"external":{"status":"COMPLETED","measurements":{"before":40,"remaining":12,"safely_resolvable":0}},
		"recovery":{"status":"RUNNING","measurements":{"overdue":{"before":25,"after":null}}}
	}}`
	view := projectReleases([]byte(raw), "a", time.Now())
	if !view.Installed {
		t.Fatalf("release state unavailable: %s", view.Message)
	}
	encoded, err := json.Marshal(view.Releases)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		`"release_id":"r1"`,
		`"before":{"before":40,"after":null}`,
		`"remaining":{"before":null,"after":12}`,
		`"safely_resolvable":{"before":null,"after":0}`,
		`"overdue":{"before":25,"after":null}`,
	} {
		if !strings.Contains(string(encoded), want) {
			t.Errorf("projection lacks %s: %s", want, encoded)
		}
	}
}

// A command operation's evidence passes through; stage summaries stay in the evidence file.
func TestReleaseOperationProjectsCommandEvidence(t *testing.T) {
	const raw = `{"running":{"sha":"a","verified":true},"releases":[],
	"operations":{"h":{"id":"h","handler":"historical-recovery@1","source_pr":488,"issues":[486,471]}},
	"operation_progress":{"h":{"status":"RUNNING","ledger_kind":"COMPREHENSIVE_HISTORY_471",
	"job":{"job_id":"j","pid":7,"started_at":"t","release_sha":"a","exit_file":"/secret/path"},
	"stages":{"PLAN":{"status":"COMPLETED","summary":{"large":true}}},
	"measurements":{"overdue":{"before":40,"after":null}},
	"issue_reports":{"486":{"report":"COMPLETED-1","url":"https://x"}}}}}`
	view := projectReleases([]byte(raw), "a", time.Now())
	if len(view.ActiveOperations) != 1 {
		t.Fatalf("missing operation: %+v", view.ActiveOperations)
	}
	encoded, err := json.Marshal(view.ActiveOperations[0])
	if err != nil {
		t.Fatal(err)
	}
	body := string(encoded)
	for _, want := range []string{`"issues":[486,471]`, `"pid":7`, `"PLAN":{"status":"COMPLETED"}`,
		`"overdue":{"before":40,"after":null}`, `"url":"https://x"`} {
		if !strings.Contains(body, want) {
			t.Errorf("projection lacks %s: %s", want, body)
		}
	}
	if strings.Contains(body, "summary") || strings.Contains(body, "/secret/path") {
		t.Errorf("projection exposes internal evidence: %s", body)
	}
}

func TestReleaseOpStatusHelpers(t *testing.T) {
	for _, status := range []ReleaseOpStatus{ReleaseOpCompleted, ReleaseOpCancelled, ReleaseOpSuperseded} {
		if !status.IsSettled() || status.CanPause() || status.CanRetry() {
			t.Fatalf("settled status %s misclassified", status)
		}
	}
	if !ReleaseOpFailed.CanRetry() || !ReleaseOpFailed.CanPause() || ReleaseOpRunning.CanRetry() || !ReleaseOpPending.CanPause() {
		t.Fatal("open/failed status helpers misclassified")
	}
}
