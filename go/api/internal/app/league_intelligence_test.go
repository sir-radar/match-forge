package app

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

type intelligenceStoreStub struct {
	unavailableProductStore
	overview LeagueIntelligenceResponse
	detail   CompetitionIntelligenceResponse
	err      error
}

func (s *intelligenceStoreStub) LeagueIntelligence(_ context.Context, horizon string) (LeagueIntelligenceResponse, error) {
	if s.err != nil {
		return LeagueIntelligenceResponse{}, s.err
	}
	out := s.overview
	if horizon != "" {
		out.AnalyticsHorizon = horizon
	}
	return out, nil
}

func (s *intelligenceStoreStub) CompetitionIntelligence(_ context.Context, competitionID, horizon string) (CompetitionIntelligenceResponse, error) {
	if s.err != nil {
		return CompetitionIntelligenceResponse{}, s.err
	}
	out := s.detail
	out.League.CompetitionID = competitionID
	if horizon != "" {
		out.AnalyticsHorizon = horizon
	}
	return out, nil
}

func TestLeagueIntelligenceHTTPValidation(t *testing.T) {
	stub := &intelligenceStoreStub{
		overview: LeagueIntelligenceResponse{AnalyticsPolicyVersion: analyticsPolicyVersion, AnalyticsHorizon: "LATEST"},
		detail:   CompetitionIntelligenceResponse{AnalyticsPolicyVersion: analyticsPolicyVersion, AnalyticsHorizon: "LATEST"},
	}
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, stub)

	res := httptest.NewRecorder()
	application.Handler().ServeHTTP(res, httptest.NewRequest(http.MethodGet, "/v1/performance/intelligence?horizon=INVALID", nil))
	if res.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for invalid horizon, got %d", res.Code)
	}

	res = httptest.NewRecorder()
	application.Handler().ServeHTTP(res, httptest.NewRequest(http.MethodGet, "/v1/competitions/not-a-uuid/intelligence", nil))
	if res.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for invalid competition_id, got %d", res.Code)
	}

	res = httptest.NewRecorder()
	application.Handler().ServeHTTP(res, httptest.NewRequest(http.MethodGet, "/v1/performance/intelligence?horizon=24H", nil))
	if res.Code != http.StatusOK {
		t.Fatalf("expected 200 for valid intelligence request, got %d", res.Code)
	}
	var decoded LeagueIntelligenceResponse
	if err := json.Unmarshal(res.Body.Bytes(), &decoded); err != nil {
		t.Fatalf("decode intelligence response: %v", err)
	}
	if decoded.AnalyticsHorizon != "24H" {
		t.Fatalf("expected horizon 24H, got %s", decoded.AnalyticsHorizon)
	}

	res = httptest.NewRecorder()
	application.Handler().ServeHTTP(res, httptest.NewRequest(http.MethodGet, "/v1/competitions/31ba91ba-d228-41f7-b5fd-dd9222aa95dc/intelligence?horizon=6H", nil))
	if res.Code != http.StatusOK {
		t.Fatalf("expected 200 for valid competition intelligence request, got %d", res.Code)
	}
}

func TestLeagueIntelligenceRankingsAndSampleThresholds(t *testing.T) {
	now := time.Date(2026, 12, 15, 12, 0, 0, 0, time.UTC)
	meta := []leagueMetaRow{
		{
			CompetitionID: "c-strong", League: "Premier League", Country: "England", Continent: "Europe",
			CompetitionType: "LEAGUE", SeasonLabel: "2026/27", AvailabilityStatus: "FORECAST_AVAILABLE",
			FixturesAvailable: true, ResultsAvailable: true, StandingsAvailable: true, H2HAvailable: true,
			ForecastAvailable: true, TeamStatsAvailable: true, UpdatedAt: now.Add(-24 * time.Hour),
			TotalFixtures: 120, FinishedVerified: 100, TotalGoalsSum: 290, Over15Count: 80, Over25Count: 58, Over35Count: 30, BTTSCount: 55, DrawCount: 24, HomeWinCount: 46, AwayWinCount: 30,
		},
		{
			CompetitionID: "c-small-sample", League: "Small Sample Cup", Country: "Austria", Continent: "Europe",
			CompetitionType: "LEAGUE", SeasonLabel: "2026/27", AvailabilityStatus: "FORECAST_AVAILABLE",
			FixturesAvailable: true, ResultsAvailable: true, ForecastAvailable: true, UpdatedAt: now.Add(-48 * time.Hour),
			TotalFixtures: 25, FinishedVerified: 22, TotalGoalsSum: 88, Over15Count: 20, Over25Count: 18, Over35Count: 12, BTTSCount: 16,
		},
		{
			CompetitionID: "c-zero", League: "Empty League", Country: "Nowhere", Continent: "Other",
			CompetitionType: "LEAGUE", SeasonLabel: "2026/27", AvailabilityStatus: "NO_FIXTURES",
			UpdatedAt: now.Add(-30 * 24 * time.Hour),
			TotalFixtures: 0, FinishedVerified: 0, PostponedFixtures: 2, UnresolvedFixtures: 3,
		},
	}

	reports := map[string]Performance{
		"c-strong": {
			CompetitionID: "c-strong", ReportStatus: "READY", Rating: "STRONG", Forecasts: 100,
			OutcomeHitRate: floatPointer(0.56), Brier: floatPointer(0.54), LogLoss: floatPointer(0.90),
			BaselineBrier: floatPointer(0.62), BaselineLogLoss: floatPointer(1.01),
			TotalsHitRate: floatPointer(0.58), BTTSHitRate: floatPointer(0.57),
			LatestFiftyBrier: floatPointer(0.51), LatestFiftyLog: floatPointer(0.87),
		},
		"c-small-sample": {
			CompetitionID: "c-small-sample", ReportStatus: "READY", Rating: "UNRATED", Forecasts: 22,
			OutcomeHitRate: floatPointer(0.70), Brier: floatPointer(0.45), LogLoss: floatPointer(0.75),
			BaselineBrier: floatPointer(0.63), BaselineLogLoss: floatPointer(1.02),
			TotalsHitRate: floatPointer(0.65), BTTSHitRate: floatPointer(0.64),
			LatestFiftyBrier: floatPointer(0.45),
		},
		"c-zero": {
			CompetitionID: "c-zero", ReportStatus: "EMPTY", Rating: "UNRATED", Forecasts: 0,
		},
	}

	hp := map[string]leagueHPSummary{
		"c-strong": {
			CompetitionID: "c-strong", HPFixtures: 100, HPScoreSum: 88.0,
			WonSelections: 264, LostSelections: 36, VoidSelections: 2, PendingSelections: 1,
		},
		"c-small-sample": {
			CompetitionID: "c-small-sample", HPFixtures: 12, HPScoreSum: 11.5,
			WonSelections: 23, LostSelections: 1,
		},
	}

	resp := buildLeagueIntelligenceResponseWithHP("LATEST", now, meta, reports, map[string]marketReliabilityPayload{}, hp, nil)

	// Small sample (22 1X2 / 12 HP fixtures) MUST NOT appear in Prediction Performance Top 10 because HP < 20.
	if len(resp.Rankings.PredictionPerformance) != 1 || resp.Rankings.PredictionPerformance[0].CompetitionID != "c-strong" {
		t.Fatalf("expected only c-strong in prediction ranking, got %+v", resp.Rankings.PredictionPerformance)
	}
	if resp.Summary.QualifiedCompositeLeagues != 1 || resp.Summary.ProvisionalCompositeLeagues != 1 {
		t.Fatalf("expected 1 qualified / 1 provisional league, got qualified=%d provisional=%d", resp.Summary.QualifiedCompositeLeagues, resp.Summary.ProvisionalCompositeLeagues)
	}
	if resp.Summary.BestPerformingLeague == nil || resp.Summary.BestPerformingLeague.MetricLabel != "Composite score" {
		t.Fatalf("expected best league highlight to use Composite score, got %+v", resp.Summary.BestPerformingLeague)
	}
	// Entertainment Top 10 (>= 20 verified matches) should rank c-small-sample (4.00 goals/match) above c-strong (2.90 goals/match).
	if len(resp.Rankings.Entertainment) != 2 || resp.Rankings.Entertainment[0].CompetitionID != "c-small-sample" {
		t.Fatalf("expected c-small-sample first in entertainment ranking, got %+v", resp.Rankings.Entertainment)
	}
	// Zero-fixture league must have nil entertainment averages (not 0) and be excluded from coverage ranking (< 10 fixtures).
	zeroRow := resp.Leagues[2]
	if zeroRow.Entertainment.AvgGoals != nil || zeroRow.Coverage.SettledForecastCoverage != nil {
		t.Fatalf("expected nil rates for zero-denominator league, got %+v", zeroRow)
	}
	if len(resp.Rankings.DataCoverage) != 2 {
		t.Fatalf("expected 2 leagues in coverage ranking, got %d", len(resp.Rankings.DataCoverage))
	}
	if len(resp.UnavailableMetrics) < 3 {
		t.Fatalf("expected explicit unavailable metrics for ROI and 1H/2H, got %d", len(resp.UnavailableMetrics))
	}
	if resp.Summary.TotalSettledPredictions != 122 {
		t.Fatalf("expected 122 total settled predictions, got %d", resp.Summary.TotalSettledPredictions)
	}
}

func TestComputeBreakdownMonthlyAndSeason(t *testing.T) {
	baseTime := time.Date(2026, 8, 10, 15, 0, 0, 0, time.UTC)
	var rows []performanceBreakdownRow
	for i := 0; i < 12; i++ {
		monthOffset := 0
		if i >= 6 {
			monthOffset = 32
		}
		ko := baseTime.AddDate(0, 0, monthOffset+i)
		known := ko.Add(2 * time.Hour)
		rows = append(rows, performanceBreakdownRow{
			KickoffAt:       ko,
			HomeScore:       2,
			AwayScore:       1,
			OutcomeKnownAt:  &known,
			KnowledgeCutoff: ko.Add(-1 * time.Hour),
			Probabilities:   map[string]float64{"home": 0.6, "draw": 0.2, "away": 0.2, "total_over_2_5": 0.65, "btts_yes": 0.55},
		})
	}
	series, dist, seasons := computeBreakdown(rows)
	if len(series) != 2 {
		t.Fatalf("expected 2 monthly periods, got %d", len(series))
	}
	if dist == nil || dist.Periods != 2 {
		t.Fatalf("expected distribution across 2 qualifying periods, got %+v", dist)
	}
	if len(seasons) != 1 || seasons[0].Season != "2026/27" {
		t.Fatalf("expected single 2026/27 season, got %+v", seasons)
	}
}
