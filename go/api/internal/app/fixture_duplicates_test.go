package app

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type duplicateRouteCase struct {
	name, method, path, body string
	headers                  map[string]string
	code                     int
	operation                string
}

// Mark as Duplicate stays routed: authenticated Admin sessions can submit and
// reverse without a manual CLI token prompt, while invalid explicit credentials
// are still rejected and lock_busy responses fall back to a queued operation.
func TestFixtureDuplicateRoutesAndOwnerGate(t *testing.T) {
	runner := &resolutionStub{}
	application := newAdminTestApp(runner)
	application.config.AdminCLIToken = "owner-secret"
	session, err := issueOwnerSession("owner-secret", time.Now())
	if err != nil {
		t.Fatal(err)
	}
	selection := `{"fixture_ids":["00000000-0000-4000-8000-000000000001","00000000-0000-4000-8000-000000000002"]}`
	owner := map[string]string{"Authorization": "Bearer owner-secret"}
	wrong := map[string]string{"Authorization": "Bearer wrong"}
	cases := []duplicateRouteCase{
		{"search", "GET", "/v1/admin/fixture-duplicates/search?q=barcelona&from=2026-12-01", "", nil, 200, "duplicate_search"},
		{"bad status filter", "GET", "/v1/admin/fixture-duplicates/submissions?request_id=nope", "", nil, http.StatusBadRequest, ""},
		{"preview", "POST", "/v1/admin/fixture-duplicates/preview", selection, nil, 200, "duplicate_preview"},
		{"submit via admin session", "POST", "/v1/admin/fixture-duplicates/submit", selection, nil, 200, "duplicate_submit"},
		{"submit wrong credential", "POST", "/v1/admin/fixture-duplicates/submit", selection, wrong, http.StatusForbidden, ""},
		{"reverse via admin session", "POST", "/v1/admin/fixture-duplicates/reverse", `{}`, nil, 200, "duplicate_reverse"},
		{"reverse wrong credential", "POST", "/v1/admin/fixture-duplicates/reverse", selection, wrong, http.StatusForbidden, ""},
		{"owner submit", "POST", "/v1/admin/fixture-duplicates/submit", selection, owner, 200, "duplicate_submit"},
		{"owner session reverse", "POST", "/v1/admin/fixture-duplicates/reverse", `{}`, map[string]string{ownerSessionHeader: session.Token}, 200, "duplicate_reverse"},
		{"non-object body", "POST", "/v1/admin/fixture-duplicates/preview", `[1]`, nil, http.StatusBadRequest, ""},
	}
	for _, item := range cases {
		calls := runner.calls
		response := serveDuplicateRoute(application, item)
		if response.Code != item.code {
			t.Fatalf("%s: %d %s", item.name, response.Code, response.Body.String())
		}
		if item.operation == "" && item.code == http.StatusForbidden && runner.calls != calls {
			t.Fatalf("%s reached the worker", item.name)
		}
		if item.operation != "" && runner.input.Operation != item.operation {
			t.Fatalf("%s: operation %q", item.name, runner.input.Operation)
		}
	}
	if !strings.Contains(string(runner.input.Body), "{}") {
		t.Fatalf("reverse body not forwarded: %s", runner.input.Body)
	}
	assertOwnerActor(t, application, runner, selection)
	assertDuplicateLockBusyQueues(t, application, runner, selection)
}

func assertDuplicateLockBusyQueues(t *testing.T, application *App, runner *resolutionStub, selection string) {
	t.Helper()
	prev := runner.result
	busy := resolutionResult{StatusCode: http.StatusServiceUnavailable, Code: "lock_busy", Error: "Waiting for active background operation (matchforge-worker, running 2m 5s).", Retryable: true}
	runner.result = &busy
	defer func() { runner.result = prev }()
	response := serveDuplicateRoute(application, duplicateRouteCase{method: "POST", path: "/v1/admin/fixture-duplicates/submit", body: selection})
	if response.Code != http.StatusAccepted {
		t.Fatalf("lock_busy expected 202 queued, got %d %s", response.Code, response.Body.String())
	}
	body := response.Body.String()
	if !strings.Contains(body, `"status":"QUEUED"`) || !strings.Contains(body, `"operation_state":"QUEUED"`) || !strings.Contains(body, "matchforge-worker") {
		t.Fatalf("unexpected queued response: %s", body)
	}
}

func serveDuplicateRoute(application *App, item duplicateRouteCase) *httptest.ResponseRecorder {
	request := localAdminTestRequest(item.method, item.path, strings.NewReader(item.body))
	if item.method == http.MethodPost {
		request.Header.Set("Content-Type", "application/json")
	}
	for key, value := range item.headers {
		request.Header.Set(key, value)
	}
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	return response
}

// The worker sees a hashed owner identity, never the credential, and reads only Admin search terms.
func assertOwnerActor(t *testing.T, application *App, runner *resolutionStub, selection string) {
	t.Helper()
	serveDuplicateRoute(application, duplicateRouteCase{method: "POST", path: "/v1/admin/fixture-duplicates/submit", body: selection,
		headers: map[string]string{"Authorization": "Bearer owner-secret"}})
	if !strings.HasPrefix(runner.input.Actor, "owner:") || strings.Contains(runner.input.Actor, "secret") {
		t.Fatalf("owner actor %q", runner.input.Actor)
	}
	serveDuplicateRoute(application, duplicateRouteCase{method: "GET", path: "/v1/admin/fixture-duplicates/search?q=barcelona"})
	if runner.input.Actor != "" || !strings.Contains(string(runner.input.Body), `"q":"barcelona"`) {
		t.Fatalf("search forwarded %q %s", runner.input.Actor, runner.input.Body)
	}
}
