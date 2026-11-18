package app

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

const retryFixtureToken = "1234567890abcdef1234567890abcdef"

func retryFixture(t *testing.T, action ReleaseRetryAction, lastRetry string) (*App, string, releaseRetryRequest) {
	t.Helper()
	application, root := buildCacheApp(t, true)
	form := releaseRetryRequest{ReleaseID: "candidate", SHA: strings.Repeat("b", 40), RequestID: retryFixtureToken}
	record := map[string]any{
		"release_id": form.ReleaseID, "sha": form.SHA, "state": "FAILED",
		"kind": "MERGE", "step": "PREPARE", "retry_action": action, "retry": ReleaseRetry{RequestID: lastRetry},
	}
	data, err := json.Marshal(map[string]any{
		"running":  ReleaseRunning{SHA: strings.Repeat("a", 40), Verified: true},
		"releases": []any{record},
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, releaseStatePath), data, 0o600); err != nil {
		t.Fatal(err)
	}
	return application, root, form
}

func postReleaseRetry(application *App, origin string, form releaseRetryRequest) *httptest.ResponseRecorder {
	data, _ := json.Marshal(form)
	request := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080/v1/admin/releases/retry", strings.NewReader(string(data)))
	request.RemoteAddr = "127.0.0.1:12345"
	request.Header.Set("Origin", origin)
	request.Header.Set("Content-Type", "application/json")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	return response
}

func TestReleaseRetryConcurrentRequestsQueueOnce(t *testing.T) {
	application, root, form := retryFixture(t, ReleaseRetryAction{Token: retryFixtureToken}, "")
	var calls sync.WaitGroup
	for range 8 {
		calls.Go(func() {
			response := postReleaseRetry(application, "http://127.0.0.1:3000", form)
			if response.Code != http.StatusAccepted {
				t.Errorf("retry HTTP %d: %s", response.Code, response.Body.String())
			}
		})
	}
	calls.Wait()
	directory := filepath.Join(root, releaseRequestsPath)
	files, err := os.ReadDir(directory)
	if err != nil || len(files) != 1 {
		t.Fatalf("request files: %v, error: %v", files, err)
	}
	if files[0].Name() != "release-retry-"+form.RequestID+".json" {
		t.Fatalf("incorrect request identity: %s", files[0].Name())
	}
}

func TestReleaseRetryQueuePreservesPrivateCommitIdentity(t *testing.T) {
	application, root, form := retryFixture(t, ReleaseRetryAction{Token: retryFixtureToken}, "")
	response := postReleaseRetry(application, "http://127.0.0.1:3000", form)
	if response.Code != http.StatusAccepted {
		t.Fatalf("retry HTTP %d: %s", response.Code, response.Body.String())
	}
	path := filepath.Join(root, releaseRequestsPath, "release-retry-"+form.RequestID+".json")
	info, err := os.Stat(path)
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("request file: %v, error: %v", info, err)
	}
	data, err := os.ReadFile(path)
	var queued releaseRetryRequest
	if err != nil || json.Unmarshal(data, &queued) != nil || queued.RequestedAt == "" {
		t.Fatalf("invalid queued request: %s (%v)", data, err)
	}
	form.RequestedAt = queued.RequestedAt
	if form != queued {
		t.Fatalf("request subject changed: %+v", queued)
	}
}

func TestReleaseRetryHonorsAgentDenialAndAdminOrigin(t *testing.T) {
	const reason = "Restore rehearsal must pass."
	application, _, form := retryFixture(t, ReleaseRetryAction{Reason: reason}, "")
	if response := postReleaseRetry(application, "http://untrusted.invalid", form); response.Code != http.StatusForbidden {
		t.Fatalf("unexpected foreign-origin response: %d", response.Code)
	}
	response := postReleaseRetry(application, "http://127.0.0.1:3000", form)
	if response.Code != http.StatusConflict || !strings.Contains(response.Body.String(), reason) {
		t.Fatalf("safety block: %d %s", response.Code, response.Body.String())
	}
	form.RequestID = "../other"
	if response := postReleaseRetry(application, "http://127.0.0.1:3000", form); response.Code != http.StatusBadRequest {
		t.Fatalf("unexpected invalid token response: %d", response.Code)
	}
}

func TestReleaseRetryReplayAfterAgentAcknowledgementDoesNotQueue(t *testing.T) {
	application, root, form := retryFixture(t, ReleaseRetryAction{Reason: "The agent owns this release."}, retryFixtureToken)
	response := postReleaseRetry(application, "http://127.0.0.1:3000", form)
	if response.Code != http.StatusAccepted {
		t.Fatalf("replay HTTP %d: %s", response.Code, response.Body.String())
	}
	if _, err := os.Stat(filepath.Join(root, releaseRequestsPath, "release-retry-"+form.RequestID+".json")); !os.IsNotExist(err) {
		t.Fatalf("replay created a request file: %v", err)
	}
}
