package app

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestAdminMarketCoverageRejectsInvalidSource(t *testing.T) {
	handler := newAdminTestApp(&syncRunnerStub{}).Handler()
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, localAdminTestRequest(http.MethodGet, "/v1/admin/external-sources/market-coverage?source=Invalid%20Source", nil))
	if response.Code != http.StatusBadRequest {
		t.Fatalf("status = %d, want 400: %s", response.Code, response.Body.String())
	}
}

func TestAdminMarketRectificationRequiresOwnerSessionAndValidPayload(t *testing.T) {
	app := newAdminTestApp(&syncRunnerStub{})
	app.config.AdminCLIToken = "owner-secret"
	handler := app.Handler()

	unauth := httptest.NewRecorder()
	handler.ServeHTTP(unauth, localAdminTestRequest(http.MethodPost, "/v1/admin/external-sources/market-rectification", strings.NewReader(`{}`)))
	if unauth.Code != http.StatusForbidden {
		t.Fatalf("unauth status = %d, want 403", unauth.Code)
	}

	session, err := issueOwnerSession(app.config.AdminCLIToken, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	req := localAdminTestRequest(http.MethodPost, "/v1/admin/external-sources/market-rectification", strings.NewReader(`{"raw_label":""}`))
	req.Header.Set(ownerSessionHeader, session.Token)
	badPayload := httptest.NewRecorder()
	handler.ServeHTTP(badPayload, req)
	if badPayload.Code != http.StatusBadRequest {
		t.Fatalf("badPayload status = %d, want 400", badPayload.Code)
	}

	badProvReq := localAdminTestRequest(http.MethodPost, "/v1/admin/external-sources/market-rectification", strings.NewReader(`{"raw_label":"DNB 1","provider_code":"Bad Provider","canonical_market_id":"DRAW_NO_BET","canonical_selection":"HOME","reason":"test"}`))
	badProvReq.Header.Set(ownerSessionHeader, session.Token)
	badProv := httptest.NewRecorder()
	handler.ServeHTTP(badProv, badProvReq)
	if badProv.Code != http.StatusBadRequest {
		t.Fatalf("badProv status = %d, want 400", badProv.Code)
	}
}

func TestNormalizeMarketAliasKey(t *testing.T) {
	if got := normalizeMarketAliasKey("  DNB\u20131  "); got != "dnb-1" {
		t.Fatalf("normalizeMarketAliasKey = %q, want dnb-1", got)
	}
}
