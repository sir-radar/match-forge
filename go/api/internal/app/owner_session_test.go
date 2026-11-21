package app

import (
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func ownerTestApp() *App {
	return NewWithSyncRunner(
		Config{AllowedOrigin: "http://127.0.0.1:3000", AdminCLIToken: "owner-secret"},
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		readinessStub{}, unavailableProductStore{}, &syncRunnerStub{},
	)
}

func TestOwnerSessionLifetimeAndTampering(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	session, err := issueOwnerSession("owner-secret", now)
	if err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		name   string
		secret string
		token  string
		at     time.Time
		want   bool
	}{
		{"current", "owner-secret", session.Token, now.Add(time.Minute), true},
		{"expired", "owner-secret", session.Token, now.Add(ownerSessionLifetime + time.Second), false},
		{"rotated credential", "rotated", session.Token, now, false},
		{"no configured credential", "", session.Token, now, false},
		{"tampered expiry", "owner-secret", "9" + session.Token, now, false},
		{"malformed", "owner-secret", "not-a-token", now, false},
	}
	for _, item := range cases {
		if got := validOwnerSession(item.secret, item.token, item.at); got != item.want {
			t.Errorf("%s: got %v want %v", item.name, got, item.want)
		}
	}
	if !session.ExpiresAt.Equal(now.Add(ownerSessionLifetime)) {
		t.Fatalf("session expiry %s", session.ExpiresAt)
	}
}

func TestOwnerSessionRequiresCredential(t *testing.T) {
	app := ownerTestApp()
	for _, item := range []struct {
		authorization string
		want          int
	}{{"", http.StatusForbidden}, {"Bearer wrong", http.StatusForbidden}, {"Bearer owner-secret", http.StatusCreated}} {
		request := localAdminTestRequest(http.MethodPost, "/v1/admin/owner-session", strings.NewReader(`{}`))
		if item.authorization != "" {
			request.Header.Set("Authorization", item.authorization)
		}
		response := httptest.NewRecorder()
		app.Handler().ServeHTTP(response, request)
		if response.Code != item.want {
			t.Fatalf("authorization %q returned %d", item.authorization, response.Code)
		}
		if item.want == http.StatusCreated {
			var session ownerSession
			if err := json.Unmarshal(response.Body.Bytes(), &session); err != nil || session.Token == "" {
				t.Fatalf("session response %s (%v)", response.Body, err)
			}
		}
	}
}

func TestExternalSourceOwnerSessionAuthorizesRoutineActions(t *testing.T) {
	app := ownerTestApp()
	session, err := issueOwnerSession("owner-secret", time.Now())
	if err != nil {
		t.Fatal(err)
	}
	for _, item := range []struct {
		body    string
		session string
		want    int
	}{
		{`{"action":"pause"}`, "", http.StatusForbidden},
		{`{"action":"pause"}`, "forged.token.value", http.StatusForbidden},
		// Routine actions need no reason or confirmation; the stub store is unavailable.
		{`{"action":"pause"}`, session.Token, http.StatusServiceUnavailable},
		{`{"action":"retire"}`, session.Token, http.StatusBadRequest},
		{`{"action":"retire","confirmed":true}`, session.Token, http.StatusServiceUnavailable},
		{`{"action":"approve","version":1}`, session.Token, http.StatusBadRequest},
		{`{"action":"pause","note":"` + strings.Repeat("x", 1001) + `"}`, session.Token, http.StatusBadRequest},
	} {
		request := localAdminTestRequest(http.MethodPost, "/v1/admin/external-sources/example/actions", strings.NewReader(item.body))
		if item.session != "" {
			request.Header.Set(ownerSessionHeader, item.session)
		}
		response := httptest.NewRecorder()
		app.Handler().ServeHTTP(response, request)
		if response.Code != item.want {
			t.Errorf("%s with session %t returned %d: %s", item.body, item.session != "", response.Code, response.Body)
		}
	}
}

func TestExternalAuditReason(t *testing.T) {
	cases := map[string]externalSourceInput{
		"Owner paused collection":                {Action: "pause"},
		"Owner paused collection. Note: holiday": {Action: "pause", Note: " holiday "},
		"legacy reason":                          {Action: "pause", Reason: "legacy reason", Note: "ignored"},
		externalAccessDeclaration:                {Action: "approve"},
		"Owner action custom":                    {Action: "custom"},
	}
	for want, input := range cases {
		if got := externalAuditReason(input); got != want {
			t.Errorf("%+v: got %q want %q", input, got, want)
		}
	}
}

func TestExternalApprovalAllowed(t *testing.T) {
	one, two := 1, 2
	cases := []struct {
		name    string
		state   externalSourceSettings
		version *int
		want    bool
	}{
		{"declarative candidate", externalSourceSettings{Lifecycle: "CONFIGURING", Engine: "DECLARATIVE", Candidate: &one}, &one, true},
		{"stale revision", externalSourceSettings{Lifecycle: "CONFIGURING", Engine: "DECLARATIVE", Candidate: &two}, &one, false},
		{"unconfigured declarative", externalSourceSettings{Lifecycle: "DRAFT", Engine: "DECLARATIVE"}, nil, false},
		{"already active revision", externalSourceSettings{Lifecycle: "ACTIVE", Engine: "DECLARATIVE", Candidate: &one, Approved: &one}, &one, false},
		{"repaired candidate of active source", externalSourceSettings{Lifecycle: "ACTIVE", Engine: "DECLARATIVE", Candidate: &two, Approved: &one}, &two, true},
		{"custom adapter", externalSourceSettings{Lifecycle: "PAUSED", Engine: "CUSTOM"}, nil, true},
		{"manual source", externalSourceSettings{Lifecycle: "ACTIVE", Engine: "MANUAL"}, nil, false},
	}
	for _, item := range cases {
		if got := externalApprovalAllowed(item.state, item.version); got != item.want {
			t.Errorf("%s: got %v want %v", item.name, got, item.want)
		}
	}
}

func TestExternalSyncFailureMessage(t *testing.T) {
	summary := map[string]interface{}{"status": "FAILED", "issue": "No predictions were found for 2026-11-15"}
	if got := syncFailureMessage(summary, SyncRequest{Type: SyncExternalPredictions}); got != summary["issue"] {
		t.Fatalf("external issue: %q", got)
	}
	if got := syncFailureMessage(summary, SyncRequest{Type: SyncMVP}); strings.Contains(got, "2026") {
		t.Fatalf("non-external sync exposed a source issue: %q", got)
	}
}

func TestCheckOwnerSessionRevalidatesCookieForwarding(t *testing.T) {
	application := &App{config: Config{AdminCLIToken: "isolated-test-credential"}}
	issued, err := issueOwnerSession(application.config.AdminCLIToken, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	cases := map[string]int{issued.Token: http.StatusNoContent, "invalid": http.StatusForbidden, "": http.StatusForbidden}
	for token, want := range cases {
		request := httptest.NewRequest(http.MethodGet, "/v1/admin/owner-session", nil)
		request.Header.Set(ownerSessionHeader, token)
		response := httptest.NewRecorder()
		application.checkOwnerSession(response, request)
		if response.Code != want || response.Header().Get("Cache-Control") != "private, no-store" {
			t.Errorf("session check returned %d, want %d with no-store", response.Code, want)
		}
	}
}

func TestOwnerSessionReportsMissingCredentialAsUnavailable(t *testing.T) {
	application := &App{config: Config{}}
	start := httptest.NewRecorder()
	request := httptest.NewRequest(http.MethodPost, "/v1/admin/owner-session", strings.NewReader(`{}`))
	request.Header.Set("Authorization", "Bearer anything")
	application.startOwnerSession(start, request)
	if start.Code != http.StatusServiceUnavailable || !strings.Contains(start.Body.String(), "owner_credential_unconfigured") {
		t.Fatalf("start returned %d %s, want 503 owner_credential_unconfigured", start.Code, start.Body.String())
	}
	check := httptest.NewRecorder()
	request = httptest.NewRequest(http.MethodGet, "/v1/admin/owner-session", nil)
	request.Header.Set(ownerSessionHeader, "1.a."+strings.Repeat("0", 64))
	application.checkOwnerSession(check, request)
	if check.Code != http.StatusServiceUnavailable {
		t.Fatalf("check returned %d, want 503", check.Code)
	}
}
