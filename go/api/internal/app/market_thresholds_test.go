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
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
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
func (s *thresholdStoreStub) UpdateRecommendedMinOdds(context.Context, UpdateRecommendedMinOddsRequest, string) (MarketThresholdsView, error) {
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

func intPtr(v int) *int { return &v }

func TestHighProbabilityOutcomeVisibilityAndPendingGates(t *testing.T) {
	now := time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)
	catalogue := map[string]MarketCatalogueEntry{
		"RESULT_1X2":      {MarketID: "RESULT_1X2", DisplayName: "Match Result (1X2)", Category: "MATCH_RESULT", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
		"TOTAL_GOALS_1_5": {MarketID: "TOTAL_GOALS_1_5", DisplayName: "Over/Under 1.5 Goals", Category: "GOALS", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
	}
	policy := ThresholdPolicy{GlobalDefaultPct: 80.0, PolicyVersion: 1}
	interp, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{
			{"market_id": "RESULT_1X2", "group": "MATCH_RESULT", "label": "Match Result", "selections": []map[string]any{
				{"key": "HOME", "label": "Home win", "probability": 0.85, "exact": true},
			}},
			{"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 1.5", "parameters": map[string]any{"line": 1.5}, "selections": []map[string]any{
				{"key": "OVER", "label": "Over 1.5", "probability": 0.88, "exact": true},
			}},
		},
	})
	forecasts := []eligibleForecastRecord{{
		FixtureID: "f1", ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", CreatedAt: now, ForecastHorizon: "24H", Interpretation: interp,
	}}

	nonFinalCases := []struct {
		name string
		ctx  fixtureSettlementContext
	}{
		{"upcoming", fixtureSettlementContext{Status: "SCHEDULED", HomeScore: nil, AwayScore: nil, ResultScoreBasis: "UNKNOWN"}},
		{"live", fixtureSettlementContext{Status: "LIVE", HomeScore: intPtr(2), AwayScore: intPtr(1), ResultScoreBasis: "REGULATION_90"}},
		{"half_time", fixtureSettlementContext{Status: "HALF_TIME", HomeScore: intPtr(1), AwayScore: intPtr(0), ResultScoreBasis: "REGULATION_90"}},
		{"postponed", fixtureSettlementContext{Status: "POSTPONED", HomeScore: nil, AwayScore: nil, ResultScoreBasis: "UNKNOWN"}},
		{"interrupted", fixtureSettlementContext{Status: "INTERRUPTED", HomeScore: intPtr(1), AwayScore: intPtr(1), ResultScoreBasis: "REGULATION_90"}},
		{"suspended", fixtureSettlementContext{Status: "SUSPENDED", HomeScore: intPtr(1), AwayScore: intPtr(1), ResultScoreBasis: "REGULATION_90"}},
		{"cancelled", fixtureSettlementContext{Status: "CANCELLED", HomeScore: nil, AwayScore: nil, ResultScoreBasis: "UNKNOWN"}},
		{"abandoned", fixtureSettlementContext{Status: "ABANDONED", HomeScore: nil, AwayScore: nil, ResultScoreBasis: "UNKNOWN"}},
		{"awarded", fixtureSettlementContext{Status: "AWARDED", HomeScore: intPtr(3), AwayScore: intPtr(0), ResultScoreBasis: "UNKNOWN"}},
		{"finished_missing_scores", fixtureSettlementContext{Status: "FINISHED", HomeScore: nil, AwayScore: nil, ResultScoreBasis: "REGULATION_90"}},
		{"finished_unknown_basis", fixtureSettlementContext{Status: "FINISHED", HomeScore: intPtr(2), AwayScore: intPtr(1), ResultScoreBasis: "UNKNOWN"}},
		{"finished_extra_time_basis", fixtureSettlementContext{Status: "FINISHED", HomeScore: intPtr(2), AwayScore: intPtr(1), ResultScoreBasis: "EXTRA_TIME"}},
		{"finished_disputed", fixtureSettlementContext{Status: "FINISHED", HomeScore: intPtr(2), AwayScore: intPtr(1), ResultScoreBasis: "REGULATION_90", Disputed: true}},
	}

	for _, tc := range nonFinalCases {
		entries, distinct, summary := evaluateAndSettleHighProbabilityMarkets(forecasts, policy, catalogue, tc.ctx)
		if distinct != 2 || len(entries) != 2 {
			t.Fatalf("%s: distinct/entries = %d/%d, want 2/2", tc.name, distinct, len(entries))
		}
		if summary != nil {
			t.Fatalf("%s: expected nil outcome summary before final settlement, got %+v", tc.name, summary)
		}
		for _, e := range entries {
			if e.Outcome != nil {
				t.Fatalf("%s: expected nil entry outcome, got %q", tc.name, *e.Outcome)
			}
		}
	}
}

func TestHighProbabilityOutcomeFractionsVoidDuplicatesAndCorrections(t *testing.T) {
	now := time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)
	catalogue := map[string]MarketCatalogueEntry{
		"RESULT_1X2":      {MarketID: "RESULT_1X2", DisplayName: "Match Result (1X2)", Category: "MATCH_RESULT", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
		"DOUBLE_CHANCE":   {MarketID: "DOUBLE_CHANCE", DisplayName: "Double chance", Category: "MATCH_RESULT", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
		"TOTAL_GOALS_1_5": {MarketID: "TOTAL_GOALS_1_5", DisplayName: "Over/Under 1.5 Goals", Category: "GOALS", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
		"TOTAL_GOALS_2_5": {MarketID: "TOTAL_GOALS_2_5", DisplayName: "Over/Under 2.5 Goals", Category: "GOALS", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
		"BTTS":            {MarketID: "BTTS", DisplayName: "Team to Score", Category: "GOALS", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
		"TEAM_TO_SCORE":   {MarketID: "TEAM_TO_SCORE", DisplayName: "Team to score", Category: "GOALS", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
		"DRAW_NO_BET":     {MarketID: "DRAW_NO_BET", DisplayName: "Draw no bet", Category: "MATCH_RESULT", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED"},
	}
	policy := ThresholdPolicy{GlobalDefaultPct: 80.0, PolicyVersion: 1}

	// 6 distinct qualifying markets (+ 1 duplicate model prediction on BTTS YES + 1 DRAW_NO_BET HOME):
	// RESULT_1X2 HOME, DOUBLE_CHANCE HOME_OR_DRAW, TOTAL_GOALS_1_5 OVER, TOTAL_GOALS_2_5 OVER,
	// BTTS YES, TEAM_TO_SCORE HOME_YES.
	interp1, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{
			{"market_id": "RESULT_1X2", "group": "MATCH_RESULT", "label": "Match Result", "selections": []map[string]any{{"key": "HOME", "label": "Home win", "probability": 0.85, "exact": true}}},
			{"market_id": "DOUBLE_CHANCE", "group": "MATCH_RESULT", "label": "Double Chance", "selections": []map[string]any{{"key": "HOME_OR_DRAW", "label": "Home or Draw", "probability": 0.92, "exact": true}}},
			{"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 1.5", "parameters": map[string]any{"line": 1.5}, "selections": []map[string]any{{"key": "OVER", "label": "Over 1.5", "probability": 0.88, "exact": true}}},
			{"market_id": "TOTAL_GOALS", "group": "GOALS", "label": "Total goals 2.5", "parameters": map[string]any{"line": 2.5}, "selections": []map[string]any{{"key": "OVER", "label": "Over 2.5", "probability": 0.81, "exact": true}}},
			{"market_id": "BTTS", "group": "GOALS", "label": "Team to Score", "selections": []map[string]any{{"key": "YES", "label": "Yes", "probability": 0.83, "exact": true}}},
			{"market_id": "TEAM_TO_SCORE", "group": "GOALS", "label": "{home} to score", "parameters": map[string]any{"team": "HOME"}, "selections": []map[string]any{{"key": "YES", "label": "Yes", "probability": 0.91, "exact": true}}},
		},
	})
	interp2, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{
			{"market_id": "BTTS", "group": "GOALS", "label": "Team to Score", "selections": []map[string]any{{"key": "YES", "label": "Yes", "probability": 0.84, "exact": true}}},
		},
	})
	forecasts := []eligibleForecastRecord{
		{FixtureID: "f1", ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", CreatedAt: now, ForecastHorizon: "24H", Interpretation: interp1},
		{FixtureID: "f1", ForecastID: "fc2", ModelID: "m2", ModelVersion: "v1", CreatedAt: now, ForecastHorizon: "24H", Interpretation: interp2},
	}

	// Score 2-1 -> 6/6
	entries6, distinct6, sum6 := evaluateAndSettleHighProbabilityMarkets(forecasts, policy, catalogue, fixtureSettlementContext{
		Status: "FINISHED", HomeScore: intPtr(2), AwayScore: intPtr(1), ResultScoreBasis: "REGULATION_90", HomeTeamName: "Arsenal", AwayTeamName: "Chelsea",
	})
	if distinct6 != 6 || sum6 == nil || sum6.WonCount != 6 || sum6.EligibleCount != 6 {
		t.Fatalf("6/6 case failed: distinct=%d summary=%+v", distinct6, sum6)
	}
	// Verify BTTS naming correction and TEAM_TO_SCORE preservation.
	var sawBTTS, sawTeamToScore bool
	for _, e := range entries6 {
		if e.MarketID == "BTTS" {
			sawBTTS = true
			if e.MarketName != "Both Teams to Score (BTTS)" {
				t.Fatalf("BTTS MarketName = %q, want Both Teams to Score (BTTS)", e.MarketName)
			}
		}
		if e.MarketID == "TEAM_TO_SCORE" {
			sawTeamToScore = true
			if e.MarketName != "Team to score" || e.SelectionKey != "HOME_YES" || e.SelectionLabel != "Arsenal to score — Yes" {
				t.Fatalf("TEAM_TO_SCORE entry mutated: %+v", e)
			}
		}
	}
	if !sawBTTS || !sawTeamToScore {
		t.Fatalf("expected both BTTS and TEAM_TO_SCORE entries, got %+v", entries6)
	}

	// Score 2-0 -> 4/6 (HOME, 1X, Over 1.5, Home to score win; Over 2.5 & BTTS lose)
	_, _, sum4 := evaluateAndSettleHighProbabilityMarkets(forecasts, policy, catalogue, fixtureSettlementContext{
		Status: "FINISHED", HomeScore: intPtr(2), AwayScore: intPtr(0), ResultScoreBasis: "REGULATION_90", HomeTeamName: "Arsenal", AwayTeamName: "Chelsea",
	})
	if sum4 == nil || sum4.WonCount != 4 || sum4.EligibleCount != 6 {
		t.Fatalf("4/6 case failed: summary=%+v", sum4)
	}

	// Score 1-1 -> 2/6 (1X, Over 1.5, BTTS, Home to score -> 4/6; let's check 1-0 -> HOME, 1X, Home to score = 3/6; 0-0 -> 1X = 1/6; 0-1 -> 0/6!)
	// Check 0-1 -> 0/6
	_, _, sum0 := evaluateAndSettleHighProbabilityMarkets(forecasts, policy, catalogue, fixtureSettlementContext{
		Status: "FINISHED", HomeScore: intPtr(0), AwayScore: intPtr(1), ResultScoreBasis: "REGULATION_90", HomeTeamName: "Arsenal", AwayTeamName: "Chelsea",
	})
	if sum0 == nil || sum0.WonCount != 0 || sum0.EligibleCount != 6 {
		t.Fatalf("0/6 case failed: summary=%+v", sum0)
	}

	// Check 1-0 with corrected result back to 2-1 -> flips outcomes cleanly
	// Also test 2/6 using 1-0 without HOME_YES? Wait: 1-1 has 1X (won), Over 1.5 (won), BTTS (won), HOME_YES (won) = 4/6.
	// What about 0-2? Away win 0-2 -> Over 1.5 (won), rest lost = 1/6. What about 1-2? Over 1.5 (won), Over 2.5 (won), BTTS (won), HOME_YES (won) = 4/6.
	// Test VOID exclusion: add DRAW_NO_BET HOME on a 0-0 draw -> VOID excluded from eligible denominator.
	interpVoid, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{
			{"market_id": "DRAW_NO_BET", "group": "MATCH_RESULT", "label": "Draw no bet", "selections": []map[string]any{{"key": "HOME", "label": "Home", "probability": 0.85, "exact": true}}},
			{"market_id": "DOUBLE_CHANCE", "group": "MATCH_RESULT", "label": "Double Chance", "selections": []map[string]any{{"key": "HOME_OR_DRAW", "label": "Home or Draw", "probability": 0.90, "exact": true}}},
		},
	})
	entriesVoid, _, sumVoid := evaluateAndSettleHighProbabilityMarkets(
		[]eligibleForecastRecord{{FixtureID: "f2", ForecastID: "fc3", ModelID: "m1", ModelVersion: "v1", CreatedAt: now, ForecastHorizon: "24H", Interpretation: interpVoid}},
		policy, catalogue,
		fixtureSettlementContext{Status: "FINISHED", HomeScore: intPtr(0), AwayScore: intPtr(0), ResultScoreBasis: "REGULATION_90"},
	)
	if sumVoid == nil || sumVoid.WonCount != 1 || sumVoid.EligibleCount != 1 || sumVoid.VoidCount != 1 {
		t.Fatalf("VOID exclusion failed: summary=%+v", sumVoid)
	}
	for _, e := range entriesVoid {
		if e.MarketID == "DRAW_NO_BET" && (e.Outcome == nil || *e.Outcome != HighProbOutcomeVoid) {
			t.Fatalf("expected DRAW_NO_BET outcome VOID, got %v", e.Outcome)
		}
	}
}

func TestApplyPersistedHighProbabilitySettlementsPartialAndVoid(t *testing.T) {
	entries := []QualifyingMarketEntry{
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "RESULT_1X2", SelectionKey: "HOME"},
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "DOUBLE_CHANCE", SelectionKey: "HOME_OR_DRAW"},
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TOTAL_GOALS_1_5", SelectionKey: "OVER"},
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TOTAL_GOALS_2_5", SelectionKey: "OVER"},
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "BTTS", SelectionKey: "YES"},
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TEAM_TO_SCORE", SelectionKey: "HOME_YES"},
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "DRAW_NO_BET", SelectionKey: "HOME"},
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "CORNERS_TOTAL", SelectionKey: "OVER_8_5"},
	}
	persisted := map[persistedSettlementKey]string{
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "RESULT_1X2", SelectionKey: "HOME"}:            HighProbOutcomeWon,
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "DOUBLE_CHANCE", SelectionKey: "HOME_OR_DRAW"}: HighProbOutcomeWon,
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TOTAL_GOALS_1_5", SelectionKey: "OVER"}:       HighProbOutcomeWon,
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TOTAL_GOALS_2_5", SelectionKey: "OVER"}:       HighProbOutcomeWon,
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "BTTS", SelectionKey: "YES"}:                   HighProbOutcomeWon,
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TEAM_TO_SCORE", SelectionKey: "HOME_YES"}:     HighProbOutcomeLost,
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "DRAW_NO_BET", SelectionKey: "HOME"}:           HighProbOutcomeVoid,
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "CORNERS_TOTAL", SelectionKey: "OVER_8_5"}:     HighProbOutcomePending,
	}

	out, summary, used := applyPersistedHighProbabilitySettlements(entries, persisted)
	if !used || summary == nil {
		t.Fatalf("expected persisted settlement summary, used=%v summary=%v", used, summary)
	}
	if summary.WonCount != 5 || summary.EligibleCount != 6 || summary.VoidCount != 1 || summary.PendingCount != 1 {
		t.Fatalf("expected 5/6 with 1 void and 1 pending, got %+v", summary)
	}
	if out[7].Outcome == nil || *out[7].Outcome != HighProbOutcomePending {
		t.Fatalf("expected CORNERS_TOTAL to be PENDING, got %v", out[7].Outcome)
	}
}

type hpSettlementSyncStub struct {
	unavailableSyncRunner
	run      SyncRun
	conflict bool
	started  []SyncRequest
}

func (s *hpSettlementSyncStub) Start(_ context.Context, req SyncRequest) (SyncRun, error) {
	s.started = append(s.started, req)
	if s.conflict {
		return SyncRun{}, syncConflictError{ActiveRun: s.run}
	}
	return s.run, nil
}

func (s *hpSettlementSyncStub) Get(_ context.Context, id string) (SyncRun, error) {
	if id != s.run.ID {
		return SyncRun{}, errSyncRunNotFound
	}
	return s.run, nil
}

func TestHighProbabilitySettlementHandlersStartDedupAndSummary(t *testing.T) {
	now := time.Date(2026, 12, 16, 1, 0, 0, 0, time.UTC)
	stub := &hpSettlementSyncStub{
		run: SyncRun{
			ID:          "hp-run-1",
			Type:        SyncHighProbabilitySettlement,
			Status:      "SUCCEEDED",
			RequestedAt: now,
			Summary: map[string]any{
				"fixtures_scanned":    3,
				"fixtures_settled":    2,
				"fixtures_pending":    1,
				"predictions_settled": 12,
				"predictions_won":     10,
				"predictions_lost":    2,
			},
		},
	}
	application := NewWithSyncRunner(
		Config{AllowedOrigin: "http://localhost:3000"},
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		readinessStub{},
		unavailableProductStore{},
		stub,
	)

	req := httptest.NewRequest(http.MethodPost, "/v1/high-probability-settlement", bytes.NewReader([]byte("{}")))
	req.Header.Set("Content-Type", "application/json")
	rec := httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusAccepted {
		t.Fatalf("POST /v1/high-probability-settlement status = %d, want 202 (%s)", rec.Code, rec.Body.String())
	}
	if len(stub.started) != 1 || stub.started[0].Type != SyncHighProbabilitySettlement || stub.started[0].PendingOnly {
		t.Fatalf("unexpected sync request: %+v", stub.started)
	}

	// Duplicate concurrent request joins active run instead of starting another.
	stub.conflict = true
	req2 := httptest.NewRequest(http.MethodPost, "/v1/high-probability-settlement", bytes.NewReader([]byte("{}")))
	req2.Header.Set("Content-Type", "application/json")
	rec2 := httptest.NewRecorder()
	application.Handler().ServeHTTP(rec2, req2)
	if rec2.Code != http.StatusAccepted {
		t.Fatalf("dedup POST status = %d, want 202", rec2.Code)
	}
	var joined highProbSettlementStatus
	if err := json.Unmarshal(rec2.Body.Bytes(), &joined); err != nil {
		t.Fatalf("decode joined response: %v", err)
	}
	if !joined.Joined || joined.RunID != "hp-run-1" {
		t.Fatalf("expected joined=true run_id=hp-run-1, got %+v", joined)
	}

	// GET status returns parsed summary.
	req3 := httptest.NewRequest(http.MethodGet, "/v1/high-probability-settlement/hp-run-1", nil)
	rec3 := httptest.NewRecorder()
	application.Handler().ServeHTTP(rec3, req3)
	if rec3.Code != http.StatusOK {
		t.Fatalf("GET status = %d, want 200", rec3.Code)
	}
	var statusResp highProbSettlementStatus
	if err := json.Unmarshal(rec3.Body.Bytes(), &statusResp); err != nil {
		t.Fatalf("decode status response: %v", err)
	}
	if statusResp.Summary == nil || statusResp.Summary.FixturesSettled != 2 || statusResp.Summary.PredictionsWon != 10 {
		t.Fatalf("unexpected summary: %+v", statusResp.Summary)
	}
}

func TestResolveHighProbabilitySettlementsPartialFallbackAndIdempotence(t *testing.T) {
	entries := []QualifyingMarketEntry{
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5"},
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5"},
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TOTAL_GOALS_2_5", SelectionKey: "UNDER"},
	}
	persisted := map[persistedSettlementKey]string{
		{ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1", MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5"}: HighProbOutcomeWon,
	}
	ctx := fixtureSettlementContext{
		Status: "FINISHED", HomeScore: intPtr(2), AwayScore: intPtr(5), ResultScoreBasis: "REGULATION_90",
	}

	resolved1, sum1 := ResolveHighProbabilitySettlements(entries, persisted, ctx)
	resolved2, sum2 := ResolveHighProbabilitySettlements(entries, persisted, ctx)
	if !reflect.DeepEqual(resolved1, resolved2) || !reflect.DeepEqual(sum1, sum2) {
		t.Fatalf("ResolveHighProbabilitySettlements must be idempotent")
	}
	if sum1 == nil || sum1.WonCount != 1 || sum1.EligibleCount != 3 {
		t.Fatalf("expected 1/3 summary, got %+v", sum1)
	}
	if *resolved1[0].Outcome != HighProbOutcomeWon {
		t.Fatalf("expected persisted WON for HOME_UNDER_3_5, got %v", *resolved1[0].Outcome)
	}
	if *resolved1[1].Outcome != HighProbOutcomeLost {
		t.Fatalf("expected live fallback LOST for AWAY_UNDER_4_5 (5 goals), got %v", *resolved1[1].Outcome)
	}
	if *resolved1[2].Outcome != HighProbOutcomeLost {
		t.Fatalf("expected live fallback LOST for TOTAL_GOALS_2_5 UNDER (2-5), got %v", *resolved1[2].Outcome)
	}
}

type stubProductQuerier struct {
	queries []string
	onQuery func(sql string, args ...any) pgx.Rows
	onRow   func(sql string, args ...any) pgx.Row
}

func (q *stubProductQuerier) Query(_ context.Context, sql string, args ...any) (pgx.Rows, error) {
	q.queries = append(q.queries, sql)
	return q.onQuery(sql, args...), nil
}

func (q *stubProductQuerier) QueryRow(_ context.Context, sql string, args ...any) pgx.Row {
	q.queries = append(q.queries, sql)
	return q.onRow(sql, args...)
}

type stubRow struct {
	scan func(dest ...any) error
}

func (r stubRow) Scan(dest ...any) error { return r.scan(dest...) }

type stubRows struct {
	pgx.Rows
	data [][]any
	idx  int
}

func (r *stubRows) Next() bool {
	if r.idx >= len(r.data) {
		return false
	}
	r.idx++
	return true
}

func (r *stubRows) Scan(dest ...any) error {
	row := r.data[r.idx-1]
	for i := range dest {
		reflect.ValueOf(dest[i]).Elem().Set(reflect.ValueOf(row[i]))
	}
	return nil
}

func (r *stubRows) Err() error { return nil }
func (r *stubRows) Close()     {}

func TestAttachFixtureHighProbabilitySummariesDisputeQuerySkip(t *testing.T) {
	now := time.Date(2026, 12, 15, 12, 0, 0, 0, time.UTC)
	interp, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{{
			"market_id": "BTTS", "group": "GOALS", "label": "BTTS",
			"selections": []map[string]any{
				{"key": "YES", "label": "Yes", "probability": 0.85, "exact": true},
			},
		}},
	})
	homeScore, awayScore := 2, 1

	newQuerier := func(persistedRows [][]any, disputedIDs [][]any) *stubProductQuerier {
		return &stubProductQuerier{
			onRow: func(sql string, _ ...any) pgx.Row {
				return stubRow{scan: func(dest ...any) error {
					*dest[0].(*float64) = 80.0
					*dest[1].(*int64) = 1
					*dest[2].(*time.Time) = now
					*dest[3].(*string) = "system"
					*dest[4].(**string) = nil
					return nil
				}}
			},
			onQuery: func(sql string, _ ...any) pgx.Rows {
				switch {
				case strings.Contains(sql, "football.market_catalogue"):
					return &stubRows{data: [][]any{{
						"BTTS", "BTTS", "GOALS", []byte("[]"), true, "PREDICTION_ENABLED", false, true, []byte(`["m1"]`), false, []byte("[]"),
					}}}
				case strings.Contains(sql, "football.market_threshold_overrides"):
					return &stubRows{}
				case strings.Contains(sql, "football.product_prematch_forecasts"):
					return &stubRows{data: [][]any{{
						"fix-1", "fc-1", "m1", "v1", now, "PRE_MATCH", []byte("{}"), interp,
					}}}
				case strings.Contains(sql, "football.high_probability_prediction_settlements"):
					return &stubRows{data: persistedRows}
				case strings.Contains(sql, "football.product_result_disputes"):
					return &stubRows{data: disputedIDs}
				default:
					t.Fatalf("unexpected query: %s", sql)
					return nil
				}
			},
		}
	}

	makeGroup := func() []FixtureGroup {
		return []FixtureGroup{{
			Competition: Competition{ID: "comp-1", Name: "League"},
			Fixtures: []Fixture{{
				ID:               "fix-1",
				Status:           "FINISHED",
				ResultScoreBasis: "REGULATION_90",
				HomeScore:        &homeScore,
				AwayScore:        &awayScore,
				Home:             Team{ID: "h1", Name: "Home"},
				Away:             Team{ID: "a1", Name: "Away"},
				Forecast:         &ForecastSummary{ID: "fc-1"},
			}},
		}}
	}

	store := &PostgresProductStore{}

	// When persisted settlements cover all entries, product_result_disputes is skipped.
	qCovered := newQuerier([][]any{{"fix-1", "fc-1", "m1", "v1", "BTTS", "YES", HighProbOutcomeWon}}, nil)
	groupsCovered := makeGroup()
	if err := store.attachFixtureHighProbabilitySummaries(context.Background(), qCovered, groupsCovered); err != nil {
		t.Fatalf("attachFixtureHighProbabilitySummaries(covered) error: %v", err)
	}
	for _, sql := range qCovered.queries {
		if strings.Contains(sql, "product_result_disputes") {
			t.Fatalf("expected product_result_disputes query to be skipped when persisted settlements cover all entries")
		}
	}
	if got := groupsCovered[0].Fixtures[0].HighProbabilityMarkets; got == nil || got.Outcome == nil || got.Outcome.WonCount != 1 {
		t.Fatalf("unexpected summary for covered fixture: %+v", got)
	}

	// When persisted settlements are absent, product_result_disputes is queried and applied.
	qUncovered := newQuerier(nil, [][]any{{"fix-1"}})
	groupsUncovered := makeGroup()
	if err := store.attachFixtureHighProbabilitySummaries(context.Background(), qUncovered, groupsUncovered); err != nil {
		t.Fatalf("attachFixtureHighProbabilitySummaries(uncovered) error: %v", err)
	}
	disputeQueries := 0
	for _, sql := range qUncovered.queries {
		if strings.Contains(sql, "product_result_disputes") {
			disputeQueries++
		}
	}
	if disputeQueries != 1 {
		t.Fatalf("expected 1 product_result_disputes query, got %d", disputeQueries)
	}
	if got := groupsUncovered[0].Fixtures[0].HighProbabilityMarkets; got == nil || got.Outcome != nil {
		t.Fatalf("expected nil Outcome for uncovered disputed fixture, got %+v", got)
	}

	// When persisted settlements only partially cover qualifying entries on a finished fixture,
	// product_result_disputes MUST still be queried for the unresolved entries.
	interpTwo, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{
			{
				"market_id": "BTTS", "group": "GOALS", "label": "BTTS",
				"selections": []map[string]any{
					{"key": "YES", "label": "Yes", "probability": 0.85, "exact": true},
				},
			},
			{
				"market_id": "DOUBLE_CHANCE", "group": "MATCH_RESULT", "label": "Double Chance",
				"selections": []map[string]any{
					{"key": "HOME_OR_DRAW", "label": "1X", "probability": 0.90, "exact": true},
				},
			},
		},
	})
	qPartial := newQuerier([][]any{{"fix-1", "fc-1", "m1", "v1", "BTTS", "YES", HighProbOutcomeWon}}, [][]any{{"fix-1"}})
	origOnQuery := qPartial.onQuery
	qPartial.onQuery = func(sql string, args ...any) pgx.Rows {
		switch {
		case strings.Contains(sql, "football.market_catalogue"):
			return &stubRows{data: [][]any{
				{"BTTS", "BTTS", "GOALS", []byte("[]"), true, "PREDICTION_ENABLED", false, true, []byte(`["m1"]`), false, []byte("[]")},
				{"DOUBLE_CHANCE", "Double Chance", "MATCH_RESULT", []byte("[]"), true, "PREDICTION_ENABLED", false, true, []byte(`["m1"]`), false, []byte("[]")},
			}}
		case strings.Contains(sql, "football.product_prematch_forecasts"):
			return &stubRows{data: [][]any{{
				"fix-1", "fc-1", "m1", "v1", now, "PRE_MATCH", []byte("{}"), interpTwo,
			}}}
		default:
			return origOnQuery(sql, args...)
		}
	}
	groupsPartial := makeGroup()
	if err := store.attachFixtureHighProbabilitySummaries(context.Background(), qPartial, groupsPartial); err != nil {
		t.Fatalf("attachFixtureHighProbabilitySummaries(partial) error: %v", err)
	}
	partialDisputes := 0
	for _, sql := range qPartial.queries {
		if strings.Contains(sql, "product_result_disputes") {
			partialDisputes++
		}
	}
	if partialDisputes != 1 {
		t.Fatalf("expected 1 product_result_disputes query for partial persisted settlement, got %d", partialDisputes)
	}
	if got := groupsPartial[0].Fixtures[0].HighProbabilityMarkets; got == nil || got.QualifyingCount != 2 || got.Outcome == nil || got.Outcome.WonCount != 1 || got.Outcome.EligibleCount != 1 {
		t.Fatalf("unexpected partial disputed summary: %+v", got)
	}

	// Non-finished fixtures never query product_result_disputes and attach QualifyingCount with nil Outcome.
	qScheduled := newQuerier(nil, nil)
	groupsScheduled := makeGroup()
	groupsScheduled[0].Fixtures[0].Status = "SCHEDULED"
	groupsScheduled[0].Fixtures[0].HomeScore = nil
	groupsScheduled[0].Fixtures[0].AwayScore = nil
	if err := store.attachFixtureHighProbabilitySummaries(context.Background(), qScheduled, groupsScheduled); err != nil {
		t.Fatalf("attachFixtureHighProbabilitySummaries(scheduled) error: %v", err)
	}
	for _, sql := range qScheduled.queries {
		if strings.Contains(sql, "product_result_disputes") {
			t.Fatalf("expected product_result_disputes query to be skipped for non-finished fixture")
		}
	}
	if got := groupsScheduled[0].Fixtures[0].HighProbabilityMarkets; got == nil || got.QualifyingCount != 1 || got.Outcome != nil {
		t.Fatalf("unexpected summary for scheduled fixture: %+v", got)
	}
}

func TestValidateRecommendedMinOddsAndHandler(t *testing.T) {
	t.Parallel()
	valid := func(v float64) *float64 { return &v }
	for _, bad := range []*float64{nil, valid(0), valid(-1.05), valid(1.00), valid(100.01), valid(1.085), valid(math.NaN()), valid(math.Inf(1))} {
		if _, err := validateRecommendedMinOdds(bad); err == nil {
			t.Fatalf("expected error for invalid min odds %v", bad)
		}
	}
	for _, good := range []float64{1.01, 1.08, 1.25, 100.0} {
		got, err := validateRecommendedMinOdds(valid(good))
		if err != nil || got != good {
			t.Fatalf("expected %v, got %v (err=%v)", good, got, err)
		}
	}

	stub := &thresholdStoreStub{
		view: MarketThresholdsView{
			Global: GlobalThresholdSetting{DefaultThresholdPct: 80, MinRecommendedOdds: 1.12, Version: 2, UpdatedBy: "owner-token"},
		},
	}
	application := &App{
		config:  Config{AdminCLIToken: "secret-owner-token"},
		product: stub,
	}
	reqUnauth := httptest.NewRequest(http.MethodPost, "/v1/admin/market-thresholds/recommended-min-odds", bytes.NewBufferString(`{"min_odds":1.12,"expected_version":1}`))
	recUnauth := httptest.NewRecorder()
	application.updateRecommendedMinOdds(recUnauth, reqUnauth)
	if recUnauth.Code != http.StatusForbidden {
		t.Fatalf("expected 403 without owner auth, got %d", recUnauth.Code)
	}

	reqAuth := httptest.NewRequest(http.MethodPost, "/v1/admin/market-thresholds/recommended-min-odds", bytes.NewBufferString(`{"min_odds":1.12,"expected_version":1}`))
	reqAuth.Header.Set("Authorization", "Bearer secret-owner-token")
	recAuth := httptest.NewRecorder()
	application.updateRecommendedMinOdds(recAuth, reqAuth)
	if recAuth.Code != http.StatusOK {
		t.Fatalf("expected 200 with owner auth, got %d: %s", recAuth.Code, recAuth.Body.String())
	}
}
