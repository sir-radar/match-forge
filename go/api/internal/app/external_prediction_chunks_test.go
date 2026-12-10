package app

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestExternalArchiveChunkParameters(t *testing.T) {
	cursor := encodeExternalCursor(ExternalPrediction{ID: "019a8a6e-0000-7000-8000-000000000001",
		PredictionDate: "2026-11-16", CollectedAt: time.Date(2026, 11, 16, 7, 1, 2, 3000, time.UTC)})
	asOf := "2026-11-16T08:00:00Z"
	for query, valid := range map[string]bool{
		"":                        true,
		"limit=200":               true,
		"limit=200&as_of=" + asOf: true,
		"limit=200&as_of=" + asOf + "&cursor=" + cursor: true,
		"limit=9":                                 false,
		"limit=501":                               false,
		"cursor=" + cursor:                        false,
		"limit=200&cursor=" + cursor:              false,
		"limit=200&as_of=2999-01-01T00:00:00Z":    false,
		"limit=200&as_of=" + asOf + "&cursor=bad": false,
	} {
		_, err := parseExternalChunk(httptest.NewRequest(http.MethodGet, "/v1/external-predictions/archive?"+query, nil))
		if (err == nil) != valid {
			t.Errorf("%q: error %v, want valid %v", query, err, valid)
		}
	}
	decoded, err := decodeExternalCursor(cursor)
	if err != nil || decoded.PredictionDate != "2026-11-16" || decoded.CollectedAt.Nanosecond() != 3000 {
		t.Fatalf("cursor round trip = %+v, %v", decoded, err)
	}
}

func TestExternalArchiveRejectsInvalidChunkBeforeQuerying(t *testing.T) {
	response := httptest.NewRecorder()
	newAdminTestApp(&syncRunnerStub{}).Handler().ServeHTTP(response,
		httptest.NewRequest(http.MethodGet, "/v1/external-predictions/archive?limit=5000", nil))
	if response.Code != http.StatusBadRequest {
		t.Fatalf("status = %d %s", response.Code, response.Body)
	}
}

func TestExternalMinProbabilityFilterValidation(t *testing.T) {
	for query, wantValid := range map[string]bool{
		"":                     true,
		"min_probability=0":    true,
		"min_probability=0.7":  true,
		"min_probability=1":    true,
		"min_probability=-0.1": false,
		"min_probability=1.01": false,
		"min_probability=NaN":  false,
		"min_probability=Inf":  false,
		"min_probability=abc":  false,
	} {
		filters, err := externalFilters(httptest.NewRequest(http.MethodGet, "/v1/external-predictions/archive?"+query, nil))
		if (err == nil) != wantValid {
			t.Errorf("%q: err=%v wantValid=%v", query, err, wantValid)
			continue
		}
		if err == nil && query == "" && filters.MinProbability != nil {
			t.Fatalf("empty query should leave MinProbability nil, got %v", *filters.MinProbability)
		}
	}
}

func TestExternalMinProbabilityFilterSQL(t *testing.T) {
	filters, err := externalFilters(httptest.NewRequest(http.MethodGet, "/v1/external-predictions/archive?min_probability=0.7", nil))
	if err != nil || filters.MinProbability == nil || *filters.MinProbability != 0.7 {
		t.Fatalf("expected MinProbability=0.7, got %v (err=%v)", filters.MinProbability, err)
	}
	sql, args := filteredExternalPredictions(filters)
	if !strings.Contains(sql, externalProbabilitySQL+">=$1") || len(args) != 1 || args[0] != 0.7 {
		t.Fatalf("unexpected probability SQL/args: %s %v", sql, args)
	}
	if !strings.Contains(externalPredictionCountScope(sql, filters), "comparison.record_bytes") {
		t.Fatalf("expected count scope to retain comparison join when min_probability is set")
	}
}

func TestExternalExcludeSourcesFilter(t *testing.T) {
	filters, err := externalFilters(httptest.NewRequest(http.MethodGet, "/v1/external-predictions/archive?exclude_sources=soccervital,predictz,soccervital,%20", nil))
	if err != nil {
		t.Fatalf("externalFilters() error = %v", err)
	}
	if len(filters.ExcludeSources) != 2 || filters.ExcludeSources[0] != "predictz" || filters.ExcludeSources[1] != "soccervital" {
		t.Fatalf("ExcludeSources = %v, want [predictz soccervital]", filters.ExcludeSources)
	}
	sql, args := filteredExternalPredictions(filters)
	if !strings.Contains(sql, "AND NOT (ep.source_code=ANY($1::text[]))") {
		t.Fatalf("expected NOT (ep.source_code=ANY($1::text[])) in SQL, got: %s", sql)
	}
	if len(args) != 1 {
		t.Fatalf("args = %v, want 1 arg", args)
	}
}
