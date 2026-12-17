package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"slices"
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

type externalPredictionsCaptureStore struct {
	unavailableProductStore
	captured []ExternalPredictionFilters
	page     ExternalPredictionPage
}

func (store *externalPredictionsCaptureStore) ExternalPredictions(_ context.Context, filters ExternalPredictionFilters) (ExternalPredictionPage, error) {
	store.captured = append(store.captured, filters)
	return store.page, nil
}

func dedicatedPredictionsApp() (*App, *externalPredictionsCaptureStore) {
	store := &externalPredictionsCaptureStore{
		page: ExternalPredictionPage{
			Predictions: []ExternalPrediction{},
			Consensus:   []ExternalConsensus{},
			Sources:     []ExternalSourceSummary{{Code: "r2bet", Name: "R2Bet", TrackedSelections: 5}},
			Chunk:       &ExternalPredictionChunk{Size: 100, Total: 0, AsOf: time.Date(2026, 12, 10, 12, 0, 0, 0, time.UTC)},
		},
	}
	return New(Config{AllowedOrigin: "http://127.0.0.1:3000", HandlerTimeout: 5 * time.Second}, nil, readinessStub{}, store), store
}

func getExternalPredictions(t *testing.T, application *App, path string, want int) []byte {
	t.Helper()
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/external-predictions/"+path, nil))
	if response.Code != want {
		t.Fatalf("%s status = %d %s, want %d", path, response.Code, response.Body.String(), want)
	}
	return response.Body.Bytes()
}

// Overview excludes soccervital and predictz, bounds its chunk and includes sources.
func TestExternalPredictionOverviewScopeAndPagination(t *testing.T) {
	application, store := dedicatedPredictionsApp()
	body := getExternalPredictions(t, application, "overview?date=2026-12-10", http.StatusOK)
	if len(store.captured) != 1 {
		t.Fatalf("captured = %d, want 1", len(store.captured))
	}
	got := store.captured[0]
	if !got.Archive || !got.PublicRegistry || !got.IncludeSources || got.SkipConsensus {
		t.Fatalf("unexpected overview flags: %+v", got)
	}
	if got.Chunk == nil || got.Chunk.Size != defaultDedicatedChunkSize {
		t.Fatalf("overview chunk = %+v, want size %d", got.Chunk, defaultDedicatedChunkSize)
	}
	for _, code := range []string{"soccervital", "predictz", "eaglepredict", "statarea"} {
		if !slices.Contains(got.ExcludeSources, code) {
			t.Fatalf("overview ExcludeSources = %v, want %s", got.ExcludeSources, code)
		}
	}
	requireFirstChunkSources(t, body)
}

func requireFirstChunkSources(t *testing.T, body []byte) {
	t.Helper()
	var payload map[string]any
	if err := json.Unmarshal(body, &payload); err != nil {
		t.Fatalf("decode overview response: %v", err)
	}
	if _, ok := payload["sources"]; !ok {
		t.Fatalf("expected sources in first chunk overview response")
	}
}

// Provider endpoints force their own source and skip consensus.
func TestExternalPredictionProviderEndpointsScopeAndPagination(t *testing.T) {
	application, store := dedicatedPredictionsApp()
	for _, code := range []string{"soccervital", "predictz", "eaglepredict", "statarea"} {
		getExternalPredictions(t, application, code+"?date=2026-12-10&limit=50", http.StatusOK)
		got := store.captured[len(store.captured)-1]
		if got.Source != code || !got.SkipConsensus || !got.IncludeSources || got.Chunk == nil || got.Chunk.Size != 50 {
			t.Fatalf("%s filters = %+v", code, got)
		}
	}
}

func TestExternalPredictionEndpointsRejectOtherSources(t *testing.T) {
	application, _ := dedicatedPredictionsApp()
	for _, path := range []string{
		"overview?source=soccervital", "overview?source=predictz", "overview?source=eaglepredict", "overview?source=statarea",
		"soccervital?source=predictz", "predictz?source=soccervital", "eaglepredict?source=soccervital", "statarea?source=soccervital",
	} {
		getExternalPredictions(t, application, path, http.StatusBadRequest)
	}
}

func TestLightweightExternalPredictionSQLOmitsHeavyJoinsWhenUnused(t *testing.T) {
	light, _ := filteredExternalPredictionsLight(ExternalPredictionFilters{Archive: true, Source: "soccervital"})
	if strings.Contains(light, "football.external_prediction_current ") || strings.Contains(light, "current_selection") {
		t.Fatalf("archive light query must not reference external_prediction_current: %s", light)
	}
	if strings.Contains(light, "candidate_projection") {
		t.Fatalf("light query must not include candidate_projection: %s", light)
	}
	if strings.Contains(light, "fixture_rivalry") {
		t.Fatalf("light query without rivalry filter must not include fixture_rivalry: %s", light)
	}
	withRivalry, _ := filteredExternalPredictionsLight(ExternalPredictionFilters{Archive: true, Rivalry: "only"})
	if !strings.Contains(withRivalry, "fixture_rivalry") {
		t.Fatalf("light query with rivalry filter must include fixture_rivalry: %s", withRivalry)
	}
}

func TestExternalCurrentScopeIncludesDateCorrections(t *testing.T) {
	day := time.Date(2026, 12, 16, 0, 0, 0, 0, time.UTC)
	query, args := filteredExternalPredictionsLight(ExternalPredictionFilters{
		Date:   day,
		Source: "statarea",
	})
	if !strings.Contains(query, "football.external_prediction_date_corrections") {
		t.Fatalf("expected date-scoped query to include external_prediction_date_corrections, got %s", query)
	}
	if len(args) < 2 {
		t.Fatalf("expected date and source args, got %d", len(args))
	}
}
