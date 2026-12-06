package app

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// Mark as Duplicate stays routed: search and preview need Admin access only,
// submissions and reversals need the owner credential or an owner session.
func TestFixtureDuplicateRoutesAndOwnerGate(t *testing.T) {
	runner := &resolutionStub{}
	application := newAdminTestApp(runner)
	application.config.AdminCLIToken = "owner-secret"
	serve := func(method, path, body string, headers map[string]string) *httptest.ResponseRecorder {
		request := localAdminTestRequest(method, path, strings.NewReader(body))
		if method == http.MethodPost {
			request.Header.Set("Content-Type", "application/json")
		}
		for key, value := range headers {
			request.Header.Set(key, value)
		}
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, request)
		return response
	}
	if response := serve("GET", "/v1/admin/fixture-duplicates/search?q=barcelona&from=2026-12-01", "", nil); response.Code != 200 ||
		runner.input.Operation != "duplicate_search" || !strings.Contains(string(runner.input.Body), `"q":"barcelona"`) {
		t.Fatalf("search: %d %s", response.Code, runner.input.Body)
	}
	if response := serve("GET", "/v1/admin/fixture-duplicates/submissions?request_id=nope", "", nil); response.Code != http.StatusBadRequest {
		t.Fatalf("invalid status filter accepted: %d", response.Code)
	}
	selection := `{"fixture_ids":["00000000-0000-4000-8000-000000000001","00000000-0000-4000-8000-000000000002"]}`
	if response := serve("POST", "/v1/admin/fixture-duplicates/preview", selection, nil); response.Code != 200 || runner.input.Operation != "duplicate_preview" || runner.input.Actor != "" {
		t.Fatalf("preview: %d", response.Code)
	}
	calls := runner.calls
	for _, path := range []string{"/v1/admin/fixture-duplicates/submit", "/v1/admin/fixture-duplicates/reverse"} {
		if response := serve("POST", path, selection, nil); response.Code != http.StatusForbidden || runner.calls != calls {
			t.Fatalf("%s accepted without the owner: %d", path, response.Code)
		}
		if response := serve("POST", path, selection, map[string]string{"Authorization": "Bearer wrong"}); response.Code != http.StatusForbidden {
			t.Fatalf("%s accepted a wrong credential: %d", path, response.Code)
		}
	}
	if response := serve("POST", "/v1/admin/fixture-duplicates/submit", selection, map[string]string{"Authorization": "Bearer owner-secret"}); response.Code != 200 ||
		runner.input.Operation != "duplicate_submit" || !strings.HasPrefix(runner.input.Actor, "owner:") || strings.Contains(runner.input.Actor, "secret") {
		t.Fatalf("owner submit: %d %q", response.Code, runner.input.Actor)
	}
	session, err := issueOwnerSession("owner-secret", time.Now())
	if err != nil {
		t.Fatal(err)
	}
	if response := serve("POST", "/v1/admin/fixture-duplicates/reverse", `{}`, map[string]string{ownerSessionHeader: session.Token}); response.Code != 200 || runner.input.Operation != "duplicate_reverse" {
		t.Fatalf("owner session reverse: %d", response.Code)
	}
	if response := serve("POST", "/v1/admin/fixture-duplicates/preview", `[1]`, nil); response.Code != http.StatusBadRequest {
		t.Fatalf("non-object body accepted: %d", response.Code)
	}
}
