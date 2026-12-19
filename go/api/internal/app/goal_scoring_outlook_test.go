package app

import (
	"math"
	"testing"
)

func baseOutlookFixture(status string, probs map[string]float64, homeXG, awayXG float64) Fixture {
	return Fixture{
		ID:                   "00000000-0000-0000-0000-000000000123",
		Status:               status,
		ForecastAvailability: "FORECAST_AVAILABLE",
		Forecast: &ForecastSummary{
			ID:                "fc-prematch-1",
			ExpectedHomeGoals: homeXG,
			ExpectedAwayGoals: awayXG,
			Probabilities:     probs,
		},
	}
}

func TestGoalScoringOutlookDirectionalThresholds(t *testing.T) {
	tests := []struct {
		name       string
		probs      map[string]float64
		wantDir    string
		wantReason string
		wantOver25 float64
		wantU25    float64
	}{
		{
			name: "over 2.5 clear lean",
			probs: map[string]float64{
				"total_over_2_5":  0.72,
				"total_under_2_5": 0.28,
				"total_under_3_5": 0.51,
			},
			wantDir:    GoalOutlookOver25,
			wantOver25: 0.72,
			wantU25:    0.28,
		},
		{
			name: "under 2.5 clear lean",
			probs: map[string]float64{
				"total_over_2_5":  0.31,
				"total_under_2_5": 0.69,
				"total_under_3_5": 0.86,
			},
			wantDir:    GoalOutlookUnder25,
			wantOver25: 0.31,
			wantU25:    0.69,
		},
		{
			name: "exact over 2.5 boundary 0.60",
			probs: map[string]float64{
				"total_over_2_5":  0.60,
				"total_under_2_5": 0.40,
			},
			wantDir:    GoalOutlookOver25,
			wantOver25: 0.60,
			wantU25:    0.40,
		},
		{
			name: "just below over 2.5 boundary 0.5999",
			probs: map[string]float64{
				"total_over_2_5":  0.5999,
				"total_under_2_5": 0.4001,
			},
			wantDir:    GoalOutlookNeutral,
			wantReason: GoalOutlookReasonInsufficientEdge,
			wantOver25: 0.5999,
			wantU25:    0.4001,
		},
		{
			name: "exact under 2.5 boundary 0.40 over / 0.60 under",
			probs: map[string]float64{
				"total_over_2_5":  0.40,
				"total_under_2_5": 0.60,
			},
			wantDir:    GoalOutlookUnder25,
			wantOver25: 0.40,
			wantU25:    0.60,
		},
		{
			name: "just above under 2.5 boundary 0.4001 over / 0.5999 under",
			probs: map[string]float64{
				"total_over_2_5":  0.4001,
				"total_under_2_5": 0.5999,
			},
			wantDir:    GoalOutlookNeutral,
			wantReason: GoalOutlookReasonInsufficientEdge,
			wantOver25: 0.4001,
			wantU25:    0.5999,
		},
		{
			name: "neutral balanced fixture 0.52 / 0.48",
			probs: map[string]float64{
				"total_over_2_5":  0.52,
				"total_under_2_5": 0.48,
			},
			wantDir:    GoalOutlookNeutral,
			wantReason: GoalOutlookReasonInsufficientEdge,
			wantOver25: 0.52,
			wantU25:    0.48,
		},
		{
			name: "derive under 2.5 complement when only total_over_2_5 present",
			probs: map[string]float64{
				"total_over_2_5": 0.67,
			},
			wantDir:    GoalOutlookOver25,
			wantOver25: 0.67,
			wantU25:    0.33,
		},
		{
			name: "derive over 2.5 complement when only total_under_2_5 present",
			probs: map[string]float64{
				"total_under_2_5": 0.64,
			},
			wantDir:    GoalOutlookUnder25,
			wantOver25: 0.36,
			wantU25:    0.64,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			fix := baseOutlookFixture("SCHEDULED", tc.probs, 1.8, 1.3)
			got := deriveFixtureGoalScoringOutlook(fix)
			if got == nil {
				t.Fatalf("expected non-nil outlook")
			}
			if got.Direction != tc.wantDir {
				t.Fatalf("direction = %q, want %q", got.Direction, tc.wantDir)
			}
			if got.UnavailableReason != tc.wantReason {
				t.Fatalf("unavailable_reason = %q, want %q", got.UnavailableReason, tc.wantReason)
			}
			if got.ThresholdGoals != 2.5 {
				t.Fatalf("threshold_goals = %v, want 2.5", got.ThresholdGoals)
			}
			if got.ConfidenceThreshold != 0.60 {
				t.Fatalf("confidence_threshold = %v, want 0.60", got.ConfidenceThreshold)
			}
			if got.Over25Probability == nil || !almostEqual(*got.Over25Probability, tc.wantOver25, 1e-9) {
				t.Fatalf("over_2_5_probability = %v, want %v", got.Over25Probability, tc.wantOver25)
			}
			if got.Under25Probability == nil || !almostEqual(*got.Under25Probability, tc.wantU25, 1e-9) {
				t.Fatalf("under_2_5_probability = %v, want %v", got.Under25Probability, tc.wantU25)
			}
			if got.ExpectedTotalGoals == nil || !almostEqual(*got.ExpectedTotalGoals, 3.1, 1e-9) {
				t.Fatalf("expected_total_goals = %v, want 3.1", got.ExpectedTotalGoals)
			}
			if got.ForecastID != "fc-prematch-1" {
				t.Fatalf("forecast_id = %q, want fc-prematch-1", got.ForecastID)
			}
		})
	}
}

func TestGoalScoringOutlookSecondary35AndDoesNotOverride25(t *testing.T) {
	// Over 2.5 is 0.72 (>=0.60 -> OVER_2_5), even though Over 3.5 is 0.49 (<0.50).
	fix := baseOutlookFixture("SCHEDULED", map[string]float64{
		"total_over_2_5":  0.72,
		"total_under_2_5": 0.28,
		"total_under_3_5": 0.51,
	}, 1.9, 1.2)
	got := deriveFixtureGoalScoringOutlook(fix)
	if got == nil {
		t.Fatalf("expected non-nil outlook")
	}
	if got.Direction != GoalOutlookOver25 {
		t.Fatalf("direction = %q, want OVER_2_5 (3.5 must not override 2.5)", got.Direction)
	}
	if got.Over35Probability == nil || !almostEqual(*got.Over35Probability, 0.49, 1e-9) {
		t.Fatalf("over_3_5_probability = %v, want 0.49", got.Over35Probability)
	}
	if got.Under35Probability == nil || !almostEqual(*got.Under35Probability, 0.51, 1e-9) {
		t.Fatalf("under_3_5_probability = %v, want 0.51", got.Under35Probability)
	}

	// Explicit total_over_3_5 only derives under_3_5 complement.
	fixOnlyOver35 := baseOutlookFixture("SCHEDULED", map[string]float64{
		"total_over_2_5":  0.65,
		"total_under_2_5": 0.35,
		"total_over_3_5":  0.42,
	}, 1.7, 1.1)
	gotOnlyOver35 := deriveFixtureGoalScoringOutlook(fixOnlyOver35)
	if gotOnlyOver35 == nil || gotOnlyOver35.Over35Probability == nil || gotOnlyOver35.Under35Probability == nil {
		t.Fatalf("expected 3.5 probabilities to be populated")
	}
	if !almostEqual(*gotOnlyOver35.Over35Probability, 0.42, 1e-9) || !almostEqual(*gotOnlyOver35.Under35Probability, 0.58, 1e-9) {
		t.Fatalf("unexpected 3.5 pair: over=%v under=%v", *gotOnlyOver35.Over35Probability, *gotOnlyOver35.Under35Probability)
	}
}

func TestGoalScoringOutlookEdgeCasesAndIntegrity(t *testing.T) {
	t.Run("missing forecast", func(t *testing.T) {
		fix := Fixture{Status: "SCHEDULED", ForecastAvailability: "NOT_ENOUGH_HISTORY"}
		got := deriveFixtureGoalScoringOutlook(fix)
		if got == nil || got.Direction != GoalOutlookNeutral || got.UnavailableReason != GoalOutlookReasonNoForecast {
			t.Fatalf("unexpected outlook: %+v", got)
		}
		if got.Over25Probability != nil || got.Under25Probability != nil {
			t.Fatalf("expected nil probabilities for missing forecast")
		}
	})

	t.Run("forecast present but availability not FORECAST_AVAILABLE", func(t *testing.T) {
		fix := baseOutlookFixture("SCHEDULED", map[string]float64{"total_over_2_5": 0.75}, 2.0, 1.5)
		fix.ForecastAvailability = "SOURCE_DATA_INCOMPLETE"
		got := deriveFixtureGoalScoringOutlook(fix)
		if got == nil || got.Direction != GoalOutlookNeutral || got.UnavailableReason != GoalOutlookReasonNoForecast {
			t.Fatalf("unexpected outlook: %+v", got)
		}
	})

	t.Run("invalid probabilities NaN Inf out-of-range and inconsistent sum", func(t *testing.T) {
		badCases := []map[string]float64{
			{},
			{"total_over_2_5": math.NaN()},
			{"total_over_2_5": math.Inf(1)},
			{"total_over_2_5": -0.1},
			{"total_over_2_5": 1.2},
			{"total_over_2_5": 0.70, "total_under_2_5": 0.50},
		}
		for i, probs := range badCases {
			fix := baseOutlookFixture("SCHEDULED", probs, 1.5, 1.5)
			got := deriveFixtureGoalScoringOutlook(fix)
			if got == nil || got.Direction != GoalOutlookNeutral || got.UnavailableReason != GoalOutlookReasonInvalidProbabilities {
				t.Fatalf("case %d: unexpected outlook: %+v", i, got)
			}
			if got.ForecastID != "fc-prematch-1" {
				t.Fatalf("case %d: expected forecast_id preserved", i)
			}
		}
	})

	t.Run("inactive fixture statuses return neutral without directional signal", func(t *testing.T) {
		for _, status := range []string{"POSTPONED", "CANCELLED", "ABANDONED", "AWARDED"} {
			fix := baseOutlookFixture(status, map[string]float64{"total_over_2_5": 0.80, "total_under_2_5": 0.20}, 2.1, 1.5)
			got := deriveFixtureGoalScoringOutlook(fix)
			if got == nil || got.Direction != GoalOutlookNeutral || got.UnavailableReason != GoalOutlookReasonFixtureInactive {
				t.Fatalf("status %s: unexpected outlook: %+v", status, got)
			}
		}
	})

	t.Run("finished and live fixtures preserve pre-match outlook without score leakage", func(t *testing.T) {
		zero := 0
		five := 5
		finished := baseOutlookFixture("FINISHED", map[string]float64{
			"total_over_2_5":  0.72,
			"total_under_2_5": 0.28,
		}, 1.9, 1.3)
		finished.HomeScore = &zero
		finished.AwayScore = &zero
		gotFin := deriveFixtureGoalScoringOutlook(finished)
		if gotFin == nil || gotFin.Direction != GoalOutlookOver25 {
			t.Fatalf("finished 0-0 must keep pre-match OVER_2_5 outlook, got %+v", gotFin)
		}

		live := baseOutlookFixture("LIVE", map[string]float64{
			"total_over_2_5":  0.30,
			"total_under_2_5": 0.70,
		}, 0.9, 0.8)
		live.HomeScore = &five
		live.AwayScore = &five
		gotLive := deriveFixtureGoalScoringOutlook(live)
		if gotLive == nil || gotLive.Direction != GoalOutlookUnder25 {
			t.Fatalf("live 5-5 must keep pre-match UNDER_2_5 outlook, got %+v", gotLive)
		}
	})

	t.Run("duplicate or provisional visibility returns nil", func(t *testing.T) {
		for _, vis := range []string{"DUPLICATE_UNCONSOLIDATED", "PROVISIONAL_UNMAPPED"} {
			fix := baseOutlookFixture("SCHEDULED", map[string]float64{"total_over_2_5": 0.75}, 1.9, 1.4)
			fix.Visibility = vis
			if got := deriveFixtureGoalScoringOutlook(fix); got != nil {
				t.Fatalf("visibility %s: expected nil outlook, got %+v", vis, got)
			}
		}
	})

	t.Run("invalid expected goals omitted without failing outlook", func(t *testing.T) {
		fix := baseOutlookFixture("SCHEDULED", map[string]float64{"total_over_2_5": 0.68}, math.NaN(), 1.2)
		got := deriveFixtureGoalScoringOutlook(fix)
		if got == nil || got.Direction != GoalOutlookOver25 {
			t.Fatalf("expected OVER_2_5 even with NaN xG, got %+v", got)
		}
		if got.ExpectedTotalGoals != nil {
			t.Fatalf("expected nil expected_total_goals for NaN xG, got %v", *got.ExpectedTotalGoals)
		}
	})
}
