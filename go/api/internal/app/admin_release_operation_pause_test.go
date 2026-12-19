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

func postOperationPause(application *App, origin, body string) *httptest.ResponseRecorder {
	request := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080/v1/admin/releases/operations/pause", strings.NewReader(body))
	request.RemoteAddr = "127.0.0.1:12345"
	request.Header.Set("Origin", origin)
	request.Header.Set("Content-Type", "application/json")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	return response
}

func pauseFixture(t *testing.T, status string) (*App, string) {
	t.Helper()
	application, root := buildCacheApp(t, true)
	state := releaseState{
		Running:           &ReleaseRunning{SHA: strings.Repeat("a", 40), Verified: true},
		Operations:        map[string]ReleaseOperationDefinition{testReleaseOperation: {ID: testReleaseOperation, SourcePR: 369}},
		OperationProgress: map[string]releaseOperationRecord{},
	}
	if status != "" {
		state.OperationProgress[testReleaseOperation] = releaseOperationRecord{
			ReleaseOperationProgress: ReleaseOperationProgress{Status: status}}
	}
	data, err := json.Marshal(state)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, releaseStatePath), data, 0o600); err != nil {
		t.Fatal(err)
	}
	return application, root
}

func expectOperationPause(t *testing.T, application *App, paused bool, want operationPauseResult) {
	t.Helper()
	form := `{"operation_id":"` + testReleaseOperation + `","paused":` + map[bool]string{true: "true", false: "false"}[paused] + `}`
	response := postOperationPause(application, "http://127.0.0.1:3000", form)
	var actual operationPauseResult
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &actual) != nil || actual != want {
		t.Fatalf("pause %v: %d %s, want %+v", paused, response.Code, response.Body, want)
	}
}

// Pending operations can be paused; both choices are idempotent and the last wins.
func TestOperationPauseIsIdempotentFromPending(t *testing.T) {
	application, root := pauseFixture(t, "")
	path := operationPausePath(root, testReleaseOperation)
	requested := operationPauseResult{OperationID: testReleaseOperation, Paused: true, Status: "PENDING", PauseRequest: operationPauseRequest}
	expectOperationPause(t, application, true, requested)
	first, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	expectOperationPause(t, application, true, requested)
	second, _ := os.ReadFile(path)
	if string(first) != string(second) {
		t.Fatalf("a replayed pause rewrote the request: %s vs %s", first, second)
	}
	if info, err := os.Stat(path); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("pause request mode: %v %v", info, err)
	}
	cleared := operationPauseResult{OperationID: testReleaseOperation, Status: "PENDING"}
	expectOperationPause(t, application, false, cleared)
	expectOperationPause(t, application, false, cleared)
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("resume left the request: %v", err)
	}
}

// The worker's live checkpoint decides the status; a paused operation offers Resume.
func TestOperationPauseUsesTheLiveCheckpoint(t *testing.T) {
	application, root := pauseFixture(t, "RUNNING")
	directory := filepath.Join(root, operationStatusDir)
	if err := os.MkdirAll(directory, 0o700); err != nil {
		t.Fatal(err)
	}
	live := `{"status":"PAUSED","paused_status":"RUNNING","paused_at":"2026-12-02T10:00:00Z"}`
	if err := os.WriteFile(filepath.Join(directory, testReleaseOperation+".json"), []byte(live), 0o600); err != nil {
		t.Fatal(err)
	}
	expectOperationPause(t, application, false, operationPauseResult{
		OperationID: testReleaseOperation, Status: "PAUSED", PauseRequest: operationResumeRequest,
	})
	expectOperationPause(t, application, true, operationPauseResult{
		OperationID: testReleaseOperation, Paused: true, Status: "PAUSED",
	})
}

func TestOperationPauseRefusesFinishedUnknownAndInvalidRequests(t *testing.T) {
	for _, status := range []string{"COMPLETED", "CANCELLED", "SUPERSEDED"} {
		application, root := pauseFixture(t, status)
		response := postOperationPause(application, "http://127.0.0.1:3000", `{"operation_id":"`+testReleaseOperation+`","paused":true}`)
		if response.Code != http.StatusConflict {
			t.Fatalf("%s pause returned %d", status, response.Code)
		}
		if _, err := os.Stat(operationPausePath(root, testReleaseOperation)); !os.IsNotExist(err) {
			t.Fatalf("%s pause wrote a request", status)
		}
	}
	application, _ := pauseFixture(t, "")
	for body, want := range map[string]int{
		`{"operation_id":"unknown-op","paused":true}`:              http.StatusNotFound,
		`{"operation_id":"../escape","paused":true}`:               http.StatusBadRequest,
		`{"operation_id":"` + testReleaseOperation + `"}`:          http.StatusBadRequest,
		`{"operation_id":"` + testReleaseOperation + `","x":true}`: http.StatusBadRequest,
	} {
		if response := postOperationPause(application, "http://127.0.0.1:3000", body); response.Code != want {
			t.Errorf("%s returned %d, want %d", body, response.Code, want)
		}
	}
	if response := postOperationPause(application, "http://untrusted.invalid", `{"operation_id":"`+testReleaseOperation+`","paused":true}`); response.Code != http.StatusForbidden {
		t.Fatalf("untrusted pause returned %d", response.Code)
	}
}

// A request file the worker would refuse (shared-readable) is replaced, not trusted.
func TestOperationPauseReplacesAnUnacceptableRequest(t *testing.T) {
	application, root := pauseFixture(t, "")
	path := operationPausePath(root, testReleaseOperation)
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(`{"operation_id":"`+testReleaseOperation+`"}`), 0o644); err != nil {
		t.Fatal(err)
	}
	expectOperationPause(t, application, true, operationPauseResult{
		OperationID: testReleaseOperation, Paused: true, Status: "PENDING", PauseRequest: operationPauseRequest,
	})
	if info, err := os.Stat(path); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("request was not replaced: %v %v", info, err)
	}
}

func projectedOperations(t *testing.T, root, raw string) map[string]ReleaseOperation {
	t.Helper()
	view := projectReleases([]byte(raw), "a", time.Now())
	view.overlayOperationWorker(root, time.Now())
	byID := map[string]ReleaseOperation{}
	for _, operation := range view.ActiveOperations {
		byID[operation.ID] = operation
	}
	return byID
}

// The release view offers the right control and shows unapplied choices.
func TestReleaseViewProjectsPauseControls(t *testing.T) {
	_, root := pauseFixture(t, "")
	const raw = `{"running":{"sha":"a","verified":true},"releases":[],
	"operations":{"history-backfill":{"id":"history-backfill","source_pr":1},"done-op":{"id":"done-op","source_pr":2}},
	"operation_progress":{"history-backfill":{"status":"FAILED","retry_token":"t",
	"failure":{"at":"2026-12-02T10:00:00Z","summary":"A database lock was held by other work.","error":"LockNotAvailable (55P03)"}},
	"done-op":{"status":"CANCELLED"}}}`
	byID := projectedOperations(t, root, raw)
	if op := byID[testReleaseOperation]; op.PauseAction != operationPauseAction || op.PauseRequest != "" || op.Failure == nil {
		t.Fatalf("open operation projection: %+v", op)
	}
	if op := byID["done-op"]; op.PauseAction != "" {
		t.Fatalf("cancelled operation offers a pause: %+v", op)
	}
	if err := writeOperationPause(root, testReleaseOperation, true); err != nil {
		t.Fatal(err)
	}
	if op := projectedOperations(t, root, raw)[testReleaseOperation]; op.PauseAction != operationResumeAction || op.PauseRequest != operationPauseRequest {
		t.Fatalf("requested pause projection: %+v", op)
	}
}

func TestOperationPauseAndResumeWakeWorker(t *testing.T) {
	application, root := pauseFixture(t, "")
	wakePath := filepath.Join(root, operationWakePath)
	expectOperationPause(t, application, true, operationPauseResult{
		OperationID: testReleaseOperation, Paused: true, Status: "PENDING", PauseRequest: operationPauseRequest,
	})
	if _, err := os.Stat(wakePath); err != nil {
		t.Fatalf("pause did not create operation-wake: %v", err)
	}
	if err := os.Remove(wakePath); err != nil {
		t.Fatal(err)
	}
	expectOperationPause(t, application, false, operationPauseResult{
		OperationID: testReleaseOperation, Status: "PENDING",
	})
	if _, err := os.Stat(wakePath); err != nil {
		t.Fatalf("resume did not create operation-wake: %v", err)
	}
}
