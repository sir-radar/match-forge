package app

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestResumeReviewRequiresOwnerAndCurrentCheckpoint(t *testing.T) {
	application, root := pauseFixture(t, "BLOCKED")
	application.config.AdminCLIToken = "test-owner-resume-token"
	review := strings.Repeat("c", 64)
	path := filepath.Join(root, operationStatusDir, testReleaseOperation+".json")
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	progress := ReleaseOperationProgress{Status: "BLOCKED", ResumeReview: &releaseOperationResumeReview{
		State: "REVIEW_REQUIRED", ReviewID: review, ServingSHA: strings.Repeat("a", 40),
	}}
	write := func() {
		t.Helper()
		body, err := json.Marshal(progress)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, body, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write()
	send := func(token, id, reason string, want int) {
		t.Helper()
		body, err := json.Marshal(operationResumeApproval{OperationID: testReleaseOperation, ReviewID: id, Reason: reason})
		if err != nil {
			t.Fatal(err)
		}
		request := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080/v1/admin/releases/operations/resume-review", strings.NewReader(string(body)))
		request.RemoteAddr = "127.0.0.1:12345"
		request.Header.Set("Origin", "http://127.0.0.1:3000")
		request.Header.Set("Content-Type", "application/json")
		if token != "" {
			request.Header.Set("Authorization", "Bearer "+token)
		}
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("resume review got %d, want %d: %s", response.Code, want, response.Body)
		}
	}
	token := application.config.AdminCLIToken
	send("", review, "Reviewed", http.StatusForbidden)
	send(token, strings.Repeat("d", 64), "Reviewed", http.StatusConflict)
	send(token, review, "Reviewed", http.StatusAccepted)
	send(token, review, "Reviewed", http.StatusAccepted)
	send(token, review, "Different review", http.StatusConflict)
	progress.Status = "COMPLETED"
	write()
	send(token, review, "Reviewed", http.StatusConflict)
}
