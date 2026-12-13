package app

import (
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const (
	testOwnerToken = "owner-credential-0123456789abcdef0123456789abcdef"
	testAgentToken = "agent-credential-0123456789abcdef0123456789abcdef"
)

func agentTestApp(runner SyncRunner, agent string) *App {
	return NewWithSyncRunner(
		Config{AllowedOrigin: "http://127.0.0.1:3000", AdminCLIToken: testOwnerToken, AgentOperationsToken: agent},
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		readinessStub{},
		unavailableProductStore{},
		runner,
	)
}

func agentRequest(method, path, token string, origin string) *http.Request {
	request := localAdminTestRequest(method, path, strings.NewReader(`{}`))
	request.Header.Del("Origin")
	if origin != "" {
		request.Header.Set("Origin", origin)
	}
	request.Header.Set("Authorization", "Bearer "+token)
	request.Header.Set(agentOperationsHeader, "test")
	return request
}

func TestAgentCredentialReachesOnlyAllowlistedRoutes(t *testing.T) {
	runner := &syncRunnerStub{}
	application := agentTestApp(runner, testAgentToken)
	for _, test := range []struct {
		method, path string
		allowed      bool
	}{
		{http.MethodPost, "/v1/admin/sync-runs/run-one/retry", true},
		{http.MethodPost, "/v1/admin/sync/result-recovery", true},
		{http.MethodPost, "/v1/admin/sync/settle-external-predictions", true},
		{http.MethodPost, "/v1/admin/sync-runs/run-one/stop", false},
		{http.MethodPost, "/v1/admin/sync/all", false},
		{http.MethodPost, "/v1/admin/sync/pitchapi", false},
		{http.MethodPost, "/v1/admin/resolution/apply", false},
		{http.MethodPost, "/v1/admin/fixture-duplicates/submit", false},
		{http.MethodPost, "/v1/admin/fixture-duplicates/reverse", false},
		{http.MethodPost, "/v1/admin/storage/actions", false},
		{http.MethodPost, "/v1/admin/backup/retention", false},
		{http.MethodPost, "/v1/admin/releases/deployment-pause", false},
		{http.MethodPost, "/v1/admin/owner-session", false},
		{http.MethodPost, "/v1/admin/owner-confirmations", false},
		{http.MethodPost, "/v1/admin/work/a/b/retry", false},
		{http.MethodDelete, "/v1/admin/sync-runs/run-one/retry", false},
	} {
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, agentRequest(test.method, test.path, testAgentToken, ""))
		denied := response.Code == http.StatusForbidden
		if test.allowed == denied {
			t.Errorf("%s %s: status %d, allowed=%v", test.method, test.path, response.Code, test.allowed)
		}
	}
	if len(runner.retried) != 1 || runner.retried[0] != "run-one" {
		t.Fatalf("retried = %v", runner.retried)
	}
	if len(runner.stopped) != 0 {
		t.Fatalf("a refused stop reached the runner: %v", runner.stopped)
	}
}

func TestAgentCredentialCannotMintOwnerSession(t *testing.T) {
	application := agentTestApp(&syncRunnerStub{}, testAgentToken)
	// Even with a forged Admin Origin the owner session needs the owner credential.
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response,
		agentRequest(http.MethodPost, "/v1/admin/owner-session", testAgentToken, "http://127.0.0.1:3000"))
	if response.Code != http.StatusForbidden {
		t.Fatalf("owner session with agent credential = %d %s", response.Code, response.Body.String())
	}
}

func TestAgentCredentialFailsClosed(t *testing.T) {
	for name, agent := range map[string]string{
		"unset":         "",
		"short":         "short",
		"same as owner": testOwnerToken,
	} {
		t.Run(name, func(t *testing.T) {
			runner := &syncRunnerStub{}
			application := agentTestApp(runner, agent)
			token := agent
			if token == "" {
				token = testAgentToken
			}
			response := httptest.NewRecorder()
			request := agentRequest(http.MethodPost, "/v1/admin/sync-runs/run-one/retry", token, "")
			application.Handler().ServeHTTP(response, request)
			ownerAccepted := agent == testOwnerToken && response.Code != http.StatusForbidden
			if response.Code != http.StatusForbidden && !ownerAccepted {
				t.Fatalf("status = %d", response.Code)
			}
		})
	}
	// A wrong agent token is refused.
	application := agentTestApp(&syncRunnerStub{}, testAgentToken)
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response,
		agentRequest(http.MethodPost, "/v1/admin/sync-runs/run-one/retry", testAgentToken+"x", ""))
	if response.Code != http.StatusForbidden {
		t.Fatalf("wrong token status = %d", response.Code)
	}
}

func TestAgentCredentialReadsAdminButNotOwnerState(t *testing.T) {
	if !agentOperationAllowed(http.MethodGet, "/v1/admin/sync-runs") {
		t.Fatal("admin read refused")
	}
	if agentOperationAllowed(http.MethodGet, "/v1/admin/owner-session") {
		t.Fatal("owner session state readable")
	}
}
