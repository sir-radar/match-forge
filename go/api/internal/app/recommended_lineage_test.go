package app

import "testing"

func TestPredictionProvenanceSameModelAndVersions(t *testing.T) {
	p1 := BuildPredictionProvenance("MVP_FORECAST", "transferable-rolling-goals-poisson-v1", "fc-1")
	p2 := BuildPredictionProvenance("MVP_FORECAST", "transferable-rolling-goals-poisson-v1-rolling10-v2", "fc-2")

	if !p1.Known || !p2.Known {
		t.Fatalf("expected known provenance for both entries")
	}
	if p1.SourceFamilyKey == p2.SourceFamilyKey {
		t.Fatalf("expected distinct model versions to remain distinguishable: %q vs %q", p1.SourceFamilyKey, p2.SourceFamilyKey)
	}

	missing := BuildPredictionProvenance("", "v1", "fc-3")
	if missing.Known || missing.ProvenanceKey != "UNKNOWN" {
		t.Fatalf("expected missing model_id to be treated conservatively as UNKNOWN, got %+v", missing)
	}
}

func TestSummarizeCandidateProvenanceDistinguishesMarketDiversityFromIndependence(t *testing.T) {
	sameModelEntries := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_4_5", SelectionKey: "UNDER", ModelID: "MVP_FORECAST", ModelVersion: "poisson-v1", ForecastID: "fc-1"},
		{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5", ModelID: "MVP_FORECAST", ModelVersion: "poisson-v1", ForecastID: "fc-1"},
		{MarketID: "BTTS", SelectionKey: "NO", ModelID: "MVP_FORECAST", ModelVersion: "poisson-v1", ForecastID: "fc-1"},
		{MarketID: "DOUBLE_CHANCE", SelectionKey: "HOME_OR_DRAW", ModelID: "MVP_FORECAST", ModelVersion: "poisson-v1", ForecastID: "fc-1"},
	}

	summary := SummarizeCandidateProvenance(sameModelEntries)
	if summary.MarketDiversityCount != 4 {
		t.Fatalf("expected 4 distinct market families, got %d", summary.MarketDiversityCount)
	}
	if summary.IndependentSourceCount != 1 {
		t.Fatalf("expected 1 independent prediction source, got %d", summary.IndependentSourceCount)
	}
	if !summary.SingleSourceDominated {
		t.Fatalf("expected SingleSourceDominated=true for 4 markets from 1 model")
	}

	withUnknown := append(sameModelEntries, QualifyingMarketEntry{
		MarketID: "ASIAN_GOAL_HANDICAP", SelectionKey: "HOME_0", ModelID: "", ModelVersion: "", ForecastID: "fc-unknown",
	})
	unknownSummary := SummarizeCandidateProvenance(withUnknown)
	if unknownSummary.IndependentSourceCount != 1 || unknownSummary.UnknownProvenanceCount != 1 {
		t.Fatalf("missing provenance must not inflate independent sources: %+v", unknownSummary)
	}
}
