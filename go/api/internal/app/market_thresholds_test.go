package app

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"math"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestThresholdPolicyResolutionAndValidation(t *testing.T) {
	policy := ThresholdPolicy{
		GlobalDefaultPct: 80.0,
		PolicyVersion:    3,
		Overrides: map[string]float64{
			"BTTS":            70.0,
			"TOTAL_GOALS_2_5": 85.0,
			"CORNERS_TOTAL":   75.5,
		},
	}

	if pct, src := policy.Resolve("BTTS", "model-a"); pct != 70.0 || src != "MARKET_OVERRIDE" {
		t.Fatalf("BTTS resolved to (%v, %q), want (70.0, MARKET_OVERRIDE)", pct, src)
	}
	if pct, src := policy.Resolve("DOUBLE_CHANCE", "model-a"); pct != 80.0 || src != "GLOBAL_DEFAULT" {
		t.Fatalf("DOUBLE_CHANCE resolved to (%v, %q), want (80.0, GLOBAL_DEFAULT)", pct, src)
	}
	if pct, src := policy.Resolve("NEW_UNKNOWN_MARKET", "model-b"); pct != 80.0 || src != "GLOBAL_DEFAULT" {
		t.Fatalf("NEW_UNKNOWN_MARKET resolved to (%v, %q), want (80.0, GLOBAL_DEFAULT)", pct, src)
	}
	fallbackPolicy := ThresholdPolicy{}
	if pct, src := fallbackPolicy.Resolve("ANY", "model-a"); pct != 80.0 || src != "FALLBACK_DEFAULT" {
		t.Fatalf("empty policy resolved to (%v, %q), want (80.0, FALLBACK_DEFAULT)", pct, src)
	}

	valid := []float64{0, 65, 79.95, 80, 100}
	for _, v := range valid {
		val := v
		got, err := validateThresholdPct(&val)
		if err != nil {
			t.Fatalf("validateThresholdPct(%v) unexpected error: %v", v, err)
		}
		if math.Abs(got-v) > 1e-9 {
			t.Fatalf("validateThresholdPct(%v) = %v, want %v", v, got, v)
		}
	}

	invalid := []float64{-0.01, 100.01, 79.999, math.NaN(), math.Inf(1)}
	for _, v := range invalid {
		val := v
		if _, err := validateThresholdPct(&val); err == nil {
			t.Fatalf("validateThresholdPct(%v) expected error, got nil", v)
		}
	}
	if _, err := validateThresholdPct(nil); err == nil {
		t.Fatal("validateThresholdPct(nil) expected error, got nil")
	}
}

func TestEvaluateHighProbabilityMarketsBoundariesAndMultiModel(t *testing.T) {
	now := time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)
	catalogue := map[string]MarketCatalogueEntry{
		"BTTS": {
			MarketID: "BTTS", DisplayName: "Both Teams to Score (BTTS)", Category: "GOALS", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED",
		},
		"TOTAL_GOALS_1_5": {
			MarketID: "TOTAL_GOALS_1_5", DisplayName: "Over/Under 1.5 Goals", Category: "GOALS", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED",
		},
		"DOUBLE_CHANCE": {
			MarketID: "DOUBLE_CHANCE", DisplayName: "Double Chance", Category: "MATCH_RESULT", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED",
		},
		"CORNERS_TOTAL": {
			MarketID: "CORNERS_TOTAL", DisplayName: "Corners Total", Category: "CORNERS", PredictionEnabled: false, SupportStatus: "RESEARCH_ONLY",
		},
	}
	policy := ThresholdPolicy{
		GlobalDefaultPct: 80.0,
		PolicyVersion:    1,
		Overrides:        map[string]float64{},
	}

	// Model A has BTTS YES = 0.8000 (exact 80% boundary -> qualifies),
	// TOTAL_GOALS OVER_1_5 = 0.7999 (79.99% -> excluded),
	// DOUBLE_CHANCE 1X = 0.87 (87% -> qualifies).
	interpA, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{
			{
				"market_id": "BTTS", "group": "GOALS", "label": "BTTS",
				"selections": []map[string]any{
					{"key": "YES", "label": "Yes", "probability": 0.80, "exact": true},
					{"key": "NO", "label": "No", "probability": 0.20, "exact": true},
				},
			},
			{
				"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 1.5",
				"parameters": map[string]any{"line": 1.5},
				"selections": []map[string]any{
					{"key": "OVER", "label": "Over 1.5", "probability": 0.7999, "exact": true},
				},
			},
			{
				"market_id": "DOUBLE_CHANCE", "group": "MATCH_RESULT", "label": "Double Chance",
				"selections": []map[string]any{
					{"key": "HOME_OR_DRAW", "label": "1X", "probability": 0.87, "exact": true},
				},
			},
			// Non-production and uncatalogued markets must never qualify even at 95%.
			{
				"market_id": "CORNERS_TOTAL", "group": "CORNERS", "label": "Corners Total",
				"selections": []map[string]any{
					{"key": "OVER_8_5", "label": "Over 8.5", "probability": 0.95, "exact": true},
				},
			},
			{
				"market_id": "UNCATALOGUED_MARKET", "group": "GOALS", "label": "Uncatalogued",
				"selections": []map[string]any{
					{"key": "YES", "label": "Yes", "probability": 0.95, "exact": true},
				},
			},
		},
	})
	// Model B has BTTS YES = 0.84 (qualifies independently; distinct market count for BTTS/YES stays 1)
	// and DOUBLE_CHANCE HOME_OR_DRAW = 0.72 (does NOT qualify, not averaged with Model A).
	interpB, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{
			{
				"market_id": "BTTS", "group": "GOALS", "label": "BTTS",
				"selections": []map[string]any{
					{"key": "YES", "label": "Yes", "probability": 0.84, "exact": true},
				},
			},
			{
				"market_id": "DOUBLE_CHANCE", "group": "MATCH_RESULT", "label": "Double Chance",
				"selections": []map[string]any{
					{"key": "HOME_OR_DRAW", "label": "1X", "probability": 0.72, "exact": true},
				},
			},
		},
	})

	forecasts := []eligibleForecastRecord{
		{
			FixtureID: "f1", ForecastID: "fc-a", ModelID: "model-a", ModelVersion: "v1",
			CreatedAt: now, ForecastHorizon: "24H", Interpretation: interpA,
		},
		// Duplicate record for same (model-a, v1) should be deduplicated.
		{
			FixtureID: "f1", ForecastID: "fc-a-dup", ModelID: "model-a", ModelVersion: "v1",
			CreatedAt: now, ForecastHorizon: "24H", Interpretation: interpA,
		},
		{
			FixtureID: "f1", ForecastID: "fc-b", ModelID: "model-b", ModelVersion: "v2",
			CreatedAt: now, ForecastHorizon: "6H", Interpretation: interpB,
		},
	}

	entries, distinctCount := EvaluateHighProbabilityMarkets(forecasts, policy, catalogue)
	if distinctCount != 2 {
		t.Fatalf("distinctCount = %d, want 2 (BTTS/YES and DOUBLE_CHANCE/HOME_OR_DRAW)", distinctCount)
	}
	if len(entries) != 3 {
		t.Fatalf("len(entries) = %d, want 3 (sorted highest->lowest without averaging)", len(entries))
	}
	if entries[0].MarketID != "DOUBLE_CHANCE" || entries[0].ModelID != "model-a" || entries[0].Probability != 0.87 {
		t.Fatalf("unexpected first entry: %+v", entries[0])
	}
	if entries[1].MarketID != "BTTS" || entries[1].ModelID != "model-b" || entries[1].Probability != 0.84 {
		t.Fatalf("unexpected second entry: %+v", entries[1])
	}
	if entries[2].MarketID != "BTTS" || entries[2].ModelID != "model-a" || entries[2].Probability != 0.80 {
		t.Fatalf("unexpected third entry: %+v", entries[2])
	}
	for _, entry := range entries {
		if entry.BookmakerOdds != nil {
			t.Fatalf("expected nil BookmakerOdds without blocking qualification, got %+v", entry.BookmakerOdds)
		}
	}
}

type thresholdStoreStub struct {
	unavailableProductStore
	view MarketThresholdsView
	err  error
}

func (s *thresholdStoreStub) MarketThresholds(context.Context) (MarketThresholdsView, error) {
	return s.view, s.err
}
func (s *thresholdStoreStub) UpdateGlobalMarketThreshold(context.Context, UpdateGlobalThresholdRequest, string) (MarketThresholdsView, error) {
	return s.view, s.err
}
func (s *thresholdStoreStub) SetMarketThresholdOverride(context.Context, string, SetMarketThresholdRequest, string) (MarketThresholdsView, error) {
	return s.view, s.err
}

func TestTotalGoalsPerLineIndependenceAndExclusion(t *testing.T) {
	now := time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)
	catalogue := map[string]MarketCatalogueEntry{
		"TOTAL_GOALS": {
			MarketID: "TOTAL_GOALS", DisplayName: "Over/Under", Category: "GOALS",
			PredictionEnabled: false, SupportStatus: "DEPRECATED", Deprecated: true,
		},
		"TOTAL_GOALS_0_5": {
			MarketID: "TOTAL_GOALS_0_5", DisplayName: "Over/Under 0.5 Goals", Category: "GOALS",
			PredictionEnabled: false, SupportStatus: "RECOGNIZED_ONLY",
		},
		"TOTAL_GOALS_1_5": {
			MarketID: "TOTAL_GOALS_1_5", DisplayName: "Over/Under 1.5 Goals", Category: "GOALS",
			PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED",
		},
		"TOTAL_GOALS_2_5": {
			MarketID: "TOTAL_GOALS_2_5", DisplayName: "Over/Under 2.5 Goals", Category: "GOALS",
			PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED",
		},
		"TOTAL_GOALS_3_5": {
			MarketID: "TOTAL_GOALS_3_5", DisplayName: "Over/Under 3.5 Goals", Category: "GOALS",
			PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED",
		},
		"TOTAL_GOALS_4_5": {
			MarketID: "TOTAL_GOALS_4_5", DisplayName: "Over/Under 4.5 Goals", Category: "GOALS",
			PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED",
		},
		"TOTAL_GOALS_5_5": {
			MarketID: "TOTAL_GOALS_5_5", DisplayName: "Over/Under 5.5 Goals", Category: "GOALS",
			PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED",
		},
	}

	// Each line has its own independent threshold override.
	policy := ThresholdPolicy{
		GlobalDefaultPct: 80.0,
		PolicyVersion:    2,
		Overrides: map[string]float64{
			"TOTAL_GOALS_1_5": 82.0,
			"TOTAL_GOALS_2_5": 70.0,
			"TOTAL_GOALS_3_5": 75.0,
			"TOTAL_GOALS_4_5": 88.0,
			"TOTAL_GOALS_5_5": 92.0,
		},
	}

	// Interpretation report containing 0.5 (must be excluded), all 5 supported lines (both OVER & UNDER),
	// and an unsupported 6.5 line (must be excluded).
	interp, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{
			{
				"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 0.5",
				"parameters": map[string]any{"line": 0.5},
				"selections": []map[string]any{
					{"key": "OVER", "label": "Over 0.5", "probability": 0.99, "exact": true},
					{"key": "UNDER", "label": "Under 0.5", "probability": 0.01, "exact": true},
				},
			},
			{
				"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 1.5",
				"parameters": map[string]any{"line": 1.5},
				"selections": []map[string]any{
					{"key": "OVER", "label": "Over 1.5", "probability": 0.85, "exact": true},
					{"key": "UNDER", "label": "Under 1.5", "probability": 0.15, "exact": true},
				},
			},
			{
				"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 2.5",
				"parameters": map[string]any{"line": 2.5},
				"selections": []map[string]any{
					{"key": "OVER", "label": "Over 2.5", "probability": 0.72, "exact": true},
					{"key": "UNDER", "label": "Under 2.5", "probability": 0.28, "exact": true},
				},
			},
			{
				"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 3.5",
				"parameters": map[string]any{"line": 3.5},
				"selections": []map[string]any{
					{"key": "OVER", "label": "Over 3.5", "probability": 0.24, "exact": true},
					{"key": "UNDER", "label": "Under 3.5", "probability": 0.76, "exact": true},
				},
			},
			{
				"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 4.5",
				"parameters": map[string]any{"line": 4.5},
				"selections": []map[string]any{
					{"key": "OVER", "label": "Over 4.5", "probability": 0.10, "exact": true},
					{"key": "UNDER", "label": "Under 4.5", "probability": 0.90, "exact": true},
				},
			},
			{
				"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 5.5",
				"parameters": map[string]any{"line": 5.5},
				"selections": []map[string]any{
					{"key": "OVER", "label": "Over 5.5", "probability": 0.05, "exact": true},
					{"key": "UNDER", "label": "Under 5.5", "probability": 0.95, "exact": true},
				},
			},
			{
				"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 6.5",
				"parameters": map[string]any{"line": 6.5},
				"selections": []map[string]any{
					{"key": "OVER", "label": "Over 6.5", "probability": 0.01, "exact": true},
					{"key": "UNDER", "label": "Under 6.5", "probability": 0.99, "exact": true},
				},
			},
		},
	})

	entries, distinctCount := EvaluateHighProbabilityMarkets([]eligibleForecastRecord{
		{
			FixtureID: "f-goals", ForecastID: "fc-goals", ModelID: "model-a", ModelVersion: "v1",
			CreatedAt: now, ForecastHorizon: "24H", Interpretation: interp,
		},
	}, policy, catalogue)

	if distinctCount != 5 {
		t.Fatalf("distinctCount = %d, want 5 (1.5..5.5 independently qualified; 0.5 and 6.5 excluded)", distinctCount)
	}
	if len(entries) != 5 {
		t.Fatalf("len(entries) = %d, want 5", len(entries))
	}
	gotByMarket := map[string]QualifyingMarketEntry{}
	for _, entry := range entries {
		if entry.MarketID == "TOTAL_GOALS" || entry.MarketID == "TOTAL_GOALS_0_5" || entry.MarketID == "TOTAL_GOALS_6_5" {
			t.Fatalf("unexpected excluded market qualified: %+v", entry)
		}
		gotByMarket[entry.MarketID] = entry
	}

	want := map[string]struct {
		sel       string
		label     string
		threshold float64
	}{
		"TOTAL_GOALS_1_5": {"OVER", "Over 1.5", 82.0},
		"TOTAL_GOALS_2_5": {"OVER", "Over 2.5", 70.0},
		"TOTAL_GOALS_3_5": {"UNDER", "Under 3.5", 75.0},
		"TOTAL_GOALS_4_5": {"UNDER", "Under 4.5", 88.0},
		"TOTAL_GOALS_5_5": {"UNDER", "Under 5.5", 92.0},
	}
	for marketID, expected := range want {
		got, ok := gotByMarket[marketID]
		if !ok {
			t.Fatalf("missing qualifying entry for %s", marketID)
		}
		if got.SelectionKey != expected.sel || got.SelectionLabel != expected.label || got.ThresholdPct != expected.threshold {
			t.Fatalf("%s = %+v, want sel=%s label=%s threshold=%v", marketID, got, expected.sel, expected.label, expected.threshold)
		}
	}

	// Scalar probabilities fallback: supports OVER & UNDER for all 5 lines (including complement) and excludes 0.5.
	scalarJSON, _ := json.Marshal(map[string]float64{
		"total_over_0_5":  0.99,
		"total_over_1_5":  0.86,
		"total_under_2_5": 0.81,
		"total_over_3_5":  0.14, // complement UNDER 3.5 = 0.86
		"total_under_4_5": 0.91,
		"total_under_5_5": 0.96,
	})
	scalarEntries, scalarCount := EvaluateHighProbabilityMarkets([]eligibleForecastRecord{
		{
			FixtureID: "f-scalar", ForecastID: "fc-scalar", ModelID: "model-a", ModelVersion: "v1",
			CreatedAt: now, ForecastHorizon: "24H", ProbabilitiesJSON: scalarJSON,
		},
	}, policy, catalogue)
	if scalarCount != 5 || len(scalarEntries) != 5 {
		t.Fatalf("scalar count/entries = %d/%d, want 5/5: %+v", scalarCount, len(scalarEntries), scalarEntries)
	}
}

func TestMarketThresholdAdminAuthAndValidation(t *testing.T) {
	stub := &thresholdStoreStub{
		view: MarketThresholdsView{
			Global: GlobalThresholdSetting{DefaultThresholdPct: 80, Version: 1, UpdatedBy: "system"},
		},
	}
	application := New(
		Config{Address: "127.0.0.1:8080", AllowedOrigin: "http://127.0.0.1:3000", AdminCLIToken: "secret-owner-token"},
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		readinessStub{},
		stub,
	)

	// Unauthorized POSTs without owner credential -> 403 across all mutation endpoints
	for _, tc := range []struct {
		path string
		body string
	}{
		{"/v1/admin/market-thresholds/global", `{"threshold_pct":75,"expected_version":1}`},
		{"/v1/admin/market-thresholds/markets/BTTS", `{"threshold_pct":70,"expected_version":0}`},
		{"/v1/admin/market-thresholds/markets/BTTS/reset", `{"expected_version":1}`},
		{"/v1/admin/market-thresholds/reset-all", `{"expected_global_version":1}`},
		{"/v1/admin/market-thresholds/restore", `{"event_id":"11111111-1111-4111-8111-111111111111","expected_version":1}`},
	} {
		req := httptest.NewRequest(http.MethodPost, tc.path, bytes.NewBufferString(tc.body))
		req.Host = "127.0.0.1:8080"
		req.RemoteAddr = "127.0.0.1:54321"
		req.Header.Set("Origin", "http://127.0.0.1:3000")
		req.Header.Set("Content-Type", "application/json")
		rec := httptest.NewRecorder()
		application.Handler().ServeHTTP(rec, req)
		if rec.Code != http.StatusForbidden {
			t.Fatalf("unauthorized POST %s status = %d, want 403", tc.path, rec.Code)
		}
	}

	// Authorized POST with owner credential -> 200
	reqAuth := httptest.NewRequest(http.MethodPost, "/v1/admin/market-thresholds/global", bytes.NewBufferString(`{"threshold_pct":75,"expected_version":1}`))
	reqAuth.Host = "127.0.0.1:8080"
	reqAuth.RemoteAddr = "127.0.0.1:54321"
	reqAuth.Header.Set("Origin", "http://127.0.0.1:3000")
	reqAuth.Header.Set("Content-Type", "application/json")
	reqAuth.Header.Set("Authorization", "Bearer secret-owner-token")
	recAuth := httptest.NewRecorder()
	application.Handler().ServeHTTP(recAuth, reqAuth)
	if recAuth.Code != http.StatusOK {
		t.Fatalf("authorized POST status = %d, want 200: %s", recAuth.Code, recAuth.Body.String())
	}

	// Stale version conflict -> 409
	stub.err = errConflict
	reqConflict := httptest.NewRequest(http.MethodPost, "/v1/admin/market-thresholds/markets/BTTS", bytes.NewBufferString(`{"threshold_pct":70,"expected_version":1}`))
	reqConflict.Host = "127.0.0.1:8080"
	reqConflict.RemoteAddr = "127.0.0.1:54321"
	reqConflict.Header.Set("Origin", "http://127.0.0.1:3000")
	reqConflict.Header.Set("Content-Type", "application/json")
	reqConflict.Header.Set("Authorization", "Bearer secret-owner-token")
	recConflict := httptest.NewRecorder()
	application.Handler().ServeHTTP(recConflict, reqConflict)
	if recConflict.Code != http.StatusConflict {
		t.Fatalf("conflict POST status = %d, want 409", recConflict.Code)
	}
}
