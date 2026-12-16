package app

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestClubStrengthEndpointValidationAndDefaults(t *testing.T) {
	application := &App{}

	req := httptest.NewRequest(http.MethodGet, "/v1/club-strength?date=bad-date", nil)
	rec := httptest.NewRecorder()
	application.clubStrengthRankings(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("status = %d, want %d", rec.Code, http.StatusBadRequest)
	}

	req = httptest.NewRequest(http.MethodGet, "/v1/club-strength?limit=9999", nil)
	rec = httptest.NewRecorder()
	application.clubStrengthRankings(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("status = %d, want %d", rec.Code, http.StatusBadRequest)
	}

	req = httptest.NewRequest(http.MethodGet, "/v1/club-strength?provider=statsultra&limit=25", nil)
	rec = httptest.NewRecorder()
	application.clubStrengthRankings(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want %d", rec.Code, http.StatusOK)
	}
}
