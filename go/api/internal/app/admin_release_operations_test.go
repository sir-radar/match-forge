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
