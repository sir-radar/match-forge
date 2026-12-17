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

func TestParseClubStrengthFilterGenderAndLeagueEndpoint(t *testing.T) {
	req := httptest.NewRequest(http.MethodGet, "/v1/club-strength?provider=opta_power_rankings&gender=women&limit=25", nil)
	filter, err := parseClubStrengthFilter(req)
	if err != nil {
		t.Fatalf("unexpected filter error: %v", err)
	}
	if filter.Provider != "opta_power_rankings" || filter.Gender != "WOMEN" || filter.Limit != 25 {
		t.Fatalf("unexpected filter: %+v", filter)
	}

	badReq := httptest.NewRequest(http.MethodGet, "/v1/club-strength?gender=mixed", nil)
	if _, err := parseClubStrengthFilter(badReq); err == nil {
		t.Fatal("expected invalid gender filter to fail")
	}

	app := &App{}
	rr := httptest.NewRecorder()
	app.leagueStrengthRankings(rr, httptest.NewRequest(http.MethodGet, "/v1/league-strength?gender=WOMEN", nil))
	if rr.Code != http.StatusOK {
		t.Fatalf("expected 200 without pool, got %d", rr.Code)
	}
}
