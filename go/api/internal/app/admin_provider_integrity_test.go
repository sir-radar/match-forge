package app

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestAdminProviderIntegrityAuthRequired(t *testing.T) {
	handler := newAdminTestApp(&syncRunnerStub{}).Handler()

	for _, tc := range []struct {
		method string
		path   string
		body   string
	}{
		{http.MethodGet, "/v1/admin/providers", ""},
		{http.MethodGet, "/v1/admin/providers/openfootball", ""},
		{http.MethodGet, "/v1/admin/provider-incidents", ""},
		{http.MethodGet, "/v1/admin/provider-integrity/alerts", ""},
		{http.MethodPost, "/v1/admin/providers/openfootball/actions/preview", `{}`},
		{http.MethodPost, "/v1/admin/providers/openfootball/actions", `{}`},
		{http.MethodPost, "/v1/admin/provider-incidents/00000000-0000-0000-0000-000000000001/actions", `{}`},
	} {
		req := httptest.NewRequest(tc.method, tc.path, strings.NewReader(tc.body))
		if tc.body != "" {
			req.Header.Set("Content-Type", "application/json")
		}
		res := httptest.NewRecorder()
		handler.ServeHTTP(res, req)
		if res.Code != http.StatusForbidden {
			t.Fatalf("%s %s without admin access: got %d, want 403", tc.method, tc.path, res.Code)
		}
	}
}

func TestAdminProviderIntegrityActionRequiresOwnerApproval(t *testing.T) {
	handler := newAdminTestApp(&syncRunnerStub{}).Handler()
	req := localAdminTestRequest(http.MethodPost, "/v1/admin/providers/openfootball/actions",
		strings.NewReader(`{"kind":"INTENT","state":"DISABLED","cause":"OPERATIONAL","reason":"test"}`))
	req.Header.Set("Content-Type", "application/json")
	res := httptest.NewRecorder()
	handler.ServeHTTP(res, req)
	if res.Code != http.StatusForbidden {
		t.Fatalf("without owner approval: got %d, want 403", res.Code)
	}
}
