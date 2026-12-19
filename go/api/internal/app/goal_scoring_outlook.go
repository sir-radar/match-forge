package app

import "math"

const (
	goalScoringOutlookThresholdGoals         = 2.5
	goalScoringOutlookConfidenceThreshold    = 0.60
	goalScoringProbabilityConsistencyEpsilon = 0.02

	GoalOutlookOver25  = "OVER_2_5"
	GoalOutlookUnder25 = "UNDER_2_5"
	GoalOutlookNeutral = "NEUTRAL"

	GoalOutlookReasonNoForecast           = "NO_FORECAST"
	GoalOutlookReasonFixtureInactive      = "FIXTURE_INACTIVE"
	GoalOutlookReasonInvalidProbabilities = "INVALID_PROBABILITIES"
	GoalOutlookReasonInsufficientEdge     = "INSUFFICIENT_EDGE"
)

// FixtureGoalScoringOutlook is the model-derived Over/Under 2.5 goal-scoring
// outlook computed strictly from the fixture's canonical pre-match forecast.
type FixtureGoalScoringOutlook struct {
	Direction           string   `json:"direction"`
	ThresholdGoals      float64  `json:"threshold_goals"`
	ConfidenceThreshold float64  `json:"confidence_threshold"`
	Over25Probability   *float64 `json:"over_2_5_probability,omitempty"`
	Under25Probability  *float64 `json:"under_2_5_probability,omitempty"`
	Over35Probability   *float64 `json:"over_3_5_probability,omitempty"`
	Under35Probability  *float64 `json:"under_3_5_probability,omitempty"`
	ExpectedTotalGoals  *float64 `json:"expected_total_goals,omitempty"`
	ForecastID          string   `json:"forecast_id,omitempty"`
	UnavailableReason   string   `json:"unavailable_reason,omitempty"`
}

func neutralGoalScoringOutlook(reason string) *FixtureGoalScoringOutlook {
	return &FixtureGoalScoringOutlook{
		Direction:           GoalOutlookNeutral,
		ThresholdGoals:      goalScoringOutlookThresholdGoals,
		ConfidenceThreshold: goalScoringOutlookConfidenceThreshold,
		UnavailableReason:   reason,
	}
}

func isInactiveGoalOutlookStatus(status string) bool {
	switch status {
	case "POSTPONED", "CANCELLED", "ABANDONED", "AWARDED":
		return true
	default:
		return false
	}
}

func floatPtr(v float64) *float64 {
	out := v
	return &out
}

func resolveComplementaryPair(probs map[string]float64, overKey, underKey string) (*float64, *float64, bool) {
	overRaw, hasOver := probs[overKey]
	underRaw, hasUnder := probs[underKey]

	overValid := hasOver && validProbability(overRaw)
	underValid := hasUnder && validProbability(underRaw)

	if hasOver && !overValid {
		return nil, nil, false
	}
	if hasUnder && !underValid {
		return nil, nil, false
	}

	switch {
	case overValid && underValid:
		if math.Abs((overRaw+underRaw)-1.0) > goalScoringProbabilityConsistencyEpsilon {
			return nil, nil, false
		}
		return floatPtr(overRaw), floatPtr(underRaw), true
	case overValid:
		comp := 1.0 - overRaw
		if !validProbability(comp) {
			return nil, nil, false
		}
		return floatPtr(overRaw), floatPtr(comp), true
	case underValid:
		comp := 1.0 - underRaw
		if !validProbability(comp) {
			return nil, nil, false
		}
		return floatPtr(comp), floatPtr(underRaw), true
	default:
		return nil, nil, false
	}
}

// deriveFixtureGoalScoringOutlook derives a pre-match Over/Under 2.5 outlook
// from the fixture's already-loaded canonical ForecastSummary. It never reads
// match scores or in-play events, and returns nil for unserved duplicate or
// provisional records.
func deriveFixtureGoalScoringOutlook(fixture Fixture) *FixtureGoalScoringOutlook {
	if fixture.Visibility != "" {
		return nil
	}
	if isInactiveGoalOutlookStatus(fixture.Status) {
		return neutralGoalScoringOutlook(GoalOutlookReasonFixtureInactive)
	}
	if fixture.Forecast == nil || fixture.ForecastAvailability != "FORECAST_AVAILABLE" {
		return neutralGoalScoringOutlook(GoalOutlookReasonNoForecast)
	}

	over25, under25, ok := resolveComplementaryPair(
		fixture.Forecast.Probabilities,
		"total_over_2_5",
		"total_under_2_5",
	)
	if !ok {
		out := neutralGoalScoringOutlook(GoalOutlookReasonInvalidProbabilities)
		out.ForecastID = fixture.Forecast.ID
		return out
	}

	out := &FixtureGoalScoringOutlook{
		ThresholdGoals:      goalScoringOutlookThresholdGoals,
		ConfidenceThreshold: goalScoringOutlookConfidenceThreshold,
		Over25Probability:   over25,
		Under25Probability:  under25,
		ForecastID:          fixture.Forecast.ID,
	}

	if over35, under35, ok35 := resolveComplementaryPair(
		fixture.Forecast.Probabilities,
		"total_over_3_5",
		"total_under_3_5",
	); ok35 {
		out.Over35Probability = over35
		out.Under35Probability = under35
	}

	homeXG := fixture.Forecast.ExpectedHomeGoals
	awayXG := fixture.Forecast.ExpectedAwayGoals
	if !math.IsNaN(homeXG) && !math.IsInf(homeXG, 0) && homeXG >= 0 &&
		!math.IsNaN(awayXG) && !math.IsInf(awayXG, 0) && awayXG >= 0 {
		out.ExpectedTotalGoals = floatPtr(homeXG + awayXG)
	}

	switch {
	case *over25 >= goalScoringOutlookConfidenceThreshold:
		out.Direction = GoalOutlookOver25
	case *under25 >= goalScoringOutlookConfidenceThreshold:
		out.Direction = GoalOutlookUnder25
	default:
		out.Direction = GoalOutlookNeutral
		out.UnavailableReason = GoalOutlookReasonInsufficientEdge
	}

	return out
}
