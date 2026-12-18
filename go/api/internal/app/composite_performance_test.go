package app

import (
	"math"
	"testing"
	"time"
)

func almostEqual(a, b, tol float64) bool {
	return math.Abs(a-b) <= tol
}

func TestCompositeConstantsMatchContract(t *testing.T) {
	if CompositeMethodologyVersion != "composite-lps-v1" {
		t.Fatalf("unexpected methodology version: %s", CompositeMethodologyVersion)
	}
	if CompositeWeight1X2 != 0.30 || CompositeWeightHP != 0.70 {
		t.Fatalf("unexpected weights: 1X2=%v HP=%v", CompositeWeight1X2, CompositeWeightHP)
	}
	if CompositePriorStrengthK != 20.0 {
		t.Fatalf("unexpected prior strength k: %v", CompositePriorStrengthK)
	}
	if CompositeMin1X2Fixtures != 20 || CompositeMinHPFixtures != 20 {
		t.Fatalf("unexpected min fixture gates: 1X2=%d HP=%d", CompositeMin1X2Fixtures, CompositeMinHPFixtures)
	}
}

func TestCompositePriorsAndShrinkageFormula(t *testing.T) {
	inputs := []compositeLeagueInput{
		{TeamResultFixtures: 100, TeamResultSuccessSum: 45.0, HPFixtures: 100, HPScoreSum: 90.0},
		{TeamResultFixtures: 100, TeamResultSuccessSum: 55.0, HPFixtures: 100, HPScoreSum: 80.0},
	}
	priors := ComputeGlobalPriors(inputs)
	if priors.TeamResultPrior == nil || !almostEqual(*priors.TeamResultPrior, 0.50, 1e-9) {
		t.Fatalf("expected P_1x2 = 0.50, got %+v", priors.TeamResultPrior)
	}
	if priors.HPPrior == nil || !almostEqual(*priors.HPPrior, 0.85, 1e-9) {
		t.Fatalf("expected P_hp = 0.85, got %+v", priors.HPPrior)
	}

	res := ComputeCompositePerformance(inputs[0], priors)
	if res.Status != "QUALIFIED" || res.SampleConfidence != "HIGH" {
		t.Fatalf("expected QUALIFIED/HIGH, got %s/%s", res.Status, res.SampleConfidence)
	}
	wantT := (45.0 + 20.0*0.50) / 120.0
	wantH := (90.0 + 20.0*0.85) / 120.0
	wantLPS := 0.30*wantT + 0.70*wantH
	if res.TeamResultAdjustedRate == nil || !almostEqual(*res.TeamResultAdjustedRate, wantT, 1e-9) {
		t.Fatalf("expected T=%v, got %+v", wantT, res.TeamResultAdjustedRate)
	}
	if res.HPAdjustedRate == nil || !almostEqual(*res.HPAdjustedRate, wantH, 1e-9) {
		t.Fatalf("expected H=%v, got %+v", wantH, res.HPAdjustedRate)
	}
	if res.CompositeScore == nil || !almostEqual(*res.CompositeScore, wantLPS, 1e-9) {
		t.Fatalf("expected LPS=%v, got %+v", wantLPS, res.CompositeScore)
	}
}

func TestCompositeSmallSampleAndMissingComponentProtection(t *testing.T) {
	p1x2 := 0.4766
	pHP := 0.8746
	priors := CompositePriors{TeamResultPrior: &p1x2, TeamResultTotalFixtures: 9492, HPPrior: &pHP, HPTotalFixtures: 9473}

	small := ComputeCompositePerformance(compositeLeagueInput{
		TeamResultFixtures: 2, TeamResultSuccessSum: 2.0,
		HPFixtures: 2, HPScoreSum: 2.0,
	}, priors)
	if small.Status != "PROVISIONAL" || small.CompositeScore != nil {
		t.Fatalf("2-win league must be PROVISIONAL with nil score, got %s %v", small.Status, small.CompositeScore)
	}
	if small.TeamResultAdjustedRate == nil || *small.TeamResultAdjustedRate >= 0.55 {
		t.Fatalf("expected shrinkage on 1X2 2/2, got %+v", small.TeamResultAdjustedRate)
	}
	if small.HPAdjustedRate == nil || *small.HPAdjustedRate >= 0.90 {
		t.Fatalf("expected shrinkage on HP 2/2, got %+v", small.HPAdjustedRate)
	}

	only1x2 := ComputeCompositePerformance(compositeLeagueInput{
		TeamResultFixtures: 60, TeamResultSuccessSum: 36.0,
		HPFixtures: 0, HPScoreSum: 0.0,
	}, priors)
	if only1x2.Status != "PROVISIONAL" || only1x2.CompositeScore != nil {
		t.Fatalf("missing HP component must stay PROVISIONAL without reweighting, got %+v", only1x2)
	}
	if only1x2.HPRawRate != nil || only1x2.HPAdjustedRate != nil {
		t.Fatalf("missing HP component must remain nil, never 0%%, got raw=%v adj=%v", only1x2.HPRawRate, only1x2.HPAdjustedRate)
	}

	empty := ComputeCompositePerformance(compositeLeagueInput{}, priors)
	if empty.Status != "INSUFFICIENT" || empty.SampleConfidence != "INSUFFICIENT" || empty.CompositeScore != nil {
		t.Fatalf("empty league must be INSUFFICIENT, got %+v", empty)
	}
}

func TestCompositeRankingPrioritizesLPSOver1X2Only(t *testing.T) {
	now := time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)
	meta := []leagueMetaRow{
		{CompetitionID: "c-high-hp", League: "Strong HP League", Country: "A", Continent: "Europe", UpdatedAt: now, TotalFixtures: 50, FinishedVerified: 50},
		{CompetitionID: "c-high-1x2", League: "Strong 1X2 League", Country: "B", Continent: "Europe", UpdatedAt: now, TotalFixtures: 50, FinishedVerified: 50},
	}
	reports := map[string]Performance{
		// Lower 1X2 (44%) but very strong HP (95%) -> higher LPS!
		"c-high-hp":  {CompetitionID: "c-high-hp", ReportStatus: "READY", Rating: "WATCH", Forecasts: 50, OutcomeHitRate: floatPointer(0.44)},
		// Higher 1X2 (56%) but weaker HP (78%) -> lower LPS!
		"c-high-1x2": {CompetitionID: "c-high-1x2", ReportStatus: "READY", Rating: "STRONG", Forecasts: 50, OutcomeHitRate: floatPointer(0.56)},
	}
	hp := map[string]leagueHPSummary{
		"c-high-hp":  {CompetitionID: "c-high-hp", HPFixtures: 50, HPScoreSum: 47.5},
		"c-high-1x2": {CompetitionID: "c-high-1x2", HPFixtures: 50, HPScoreSum: 39.0},
	}
	resp := buildLeagueIntelligenceResponseWithHP("LATEST", now, meta, reports, nil, hp, nil)
	if len(resp.Rankings.PredictionPerformance) != 2 {
		t.Fatalf("expected 2 ranked leagues, got %d", len(resp.Rankings.PredictionPerformance))
	}
	if resp.Rankings.PredictionPerformance[0].CompetitionID != "c-high-hp" {
		t.Fatalf("expected c-high-hp to rank #1 under 30/70 composite scoring, got %s", resp.Rankings.PredictionPerformance[0].CompetitionID)
	}
}
