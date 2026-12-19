package app

import (
	"encoding/json"
	"maps"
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
		OperationProgress: map[string]releaseOperationRecord{
			key: {ReleaseOperationProgress: ReleaseOperationProgress{Status: "FAILED", RetryToken: retryFixtureToken}},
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

// The lifecycle reaches the API from the declaration, else from the worker's record, and
// is never guessed. A finished permanent operation stays listed; a temporary one retires.
func TestReleaseOperationProjectsLifecycle(t *testing.T) {
	const raw = `{"running":{"sha":"a","verified":true},"releases":[],"operations":{
	"declared":{"id":"declared","lifecycle":"TEMPORARY","resources":{"read":["teams"],"write":["fixtures"]}},
	"standing":{"id":"standing"},"sweeping":{"id":"sweeping"},"unknown":{"id":"unknown"},"finished":{"id":"finished"}},
	"operation_progress":{"declared":{"status":"RUNNING"},
	"standing":{"status":"COMPLETED","lifecycle":"PERMANENT"},
	"sweeping":{"status":"PENDING","lifecycle":"PERMANENT"},"unknown":{"status":"BLOCKED"},
	"finished":{"status":"COMPLETED","lifecycle":"TEMPORARY"}}}`
	root := t.TempDir()
	writeOperationFile(t, filepath.Join(root, operationStatusDir, "sweeping.json"),
		`{"status":"WAITING_FOR_PREREQUISITES"}`)
	view := projectReleases([]byte(raw), "a", time.Now())
	got := map[string]string{}
	for _, operation := range view.ActiveOperations {
		view.overlayOperation(root, &operation, false)
		encoded, err := json.Marshal(operation)
		if err != nil {
			t.Fatal(err)
		}
		var sent struct{ Lifecycle, Status string }
		if err := json.Unmarshal(encoded, &sent); err != nil {
			t.Fatal(err)
		}
		got[operation.ID] = sent.Lifecycle + " " + sent.Status
		if operation.ID == "declared" && !strings.Contains(string(encoded), `"resources":{"read":["teams"],"write":["fixtures"]}`) {
			t.Errorf("projection lacks the declared resources: %s", encoded)
		}
	}
	want := map[string]string{"declared": "TEMPORARY RUNNING", "unknown": "UNCLASSIFIED BLOCKED",
		"standing": "PERMANENT COMPLETED", "sweeping": "PERMANENT WAITING_FOR_PREREQUISITES"}
	if !maps.Equal(got, want) {
		t.Fatalf("lifecycles = %v, want %v", got, want)
	}
}

// The duplicate sweep's report passes through; its register state stays in the evidence file.
func TestReleaseOperationProjectsDuplicateSweepReport(t *testing.T) {
	const raw = `{"running":{"sha":"a","verified":true},"releases":[],
	"operations":{"d":{"id":"d","handler":"duplicate-history-sweep@1","source_pr":1199}},
	"operation_progress":{"d":{"status":"WAITING_FOR_PREREQUISITES",
	"duplicate_sweep":{"failed_days":{"2026-12-06":{"error":"cluster f1"}},"attempts":{"x":1},
	"summary":{"started_at":"t","completed_at":null,"next_sweep_at":"u",
	"days":{"discovered":3,"scheduled":4,"done":2,"left":2,"failed":1},
	"pairs":{"resolved":5,"dismissed":0,"awaiting_evidence":7,"owner_decision":1,"failed":2,
	"permission_refused":1,"unconfirmed":0,"recurring":4,"recreated":null},
	"reasons":{"OCCURRENCE_UNPROVEN":7},"permission_refusals":{"fotmob":1},
	"failure_classes":{"PERMISSION_REFUSED":1,"DATABASE_REJECTED":1}}}}}}`
	view := projectReleases([]byte(raw), "a", time.Now())
	if len(view.ActiveOperations) != 1 {
		t.Fatalf("missing operation: %+v", view.ActiveOperations)
	}
	encoded, err := json.Marshal(view.ActiveOperations[0])
	if err != nil {
		t.Fatal(err)
	}
	body := string(encoded)
	for _, want := range []string{`"completed_at":null`, `"recreated":null`, `"permission_refused":1`,
		`"days":{"discovered":3,"scheduled":4,"done":2,"left":2,"failed":1}`, `"fotmob":1`} {
		if !strings.Contains(body, want) {
			t.Errorf("projection lacks %s: %s", want, body)
		}
	}
	if strings.Contains(body, "failed_days") || strings.Contains(body, "cluster f1") {
		t.Errorf("projection exposes register state: %s", body)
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
