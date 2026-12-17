package app

import (
	"encoding/json"
	"math"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

func shadowFloatPtr(v float64) *float64 { return &v }

func TestTeamGoalsShadowSettlementBoundaryAndExistingBehavior(t *testing.T) {
	cases := []struct {
		name     string
		sel      string
		home     int
		away     int
		expected string
	}{
		{"home_u35_0_goals", "HOME_UNDER_3_5", 0, 2, HighProbOutcomeWon},
		{"home_u35_3_goals", "HOME_UNDER_3_5", 3, 1, HighProbOutcomeWon},
		{"home_u35_4_goals_loss", "HOME_UNDER_3_5", 4, 0, HighProbOutcomeLost},
		{"home_u35_5_goals_loss", "HOME_UNDER_3_5", 5, 1, HighProbOutcomeLost},
		{"away_u35_3_goals", "AWAY_UNDER_3_5", 2, 3, HighProbOutcomeWon},
		{"away_u35_4_goals_loss", "AWAY_UNDER_3_5", 1, 4, HighProbOutcomeLost},
		{"home_u45_4_goals_win", "HOME_UNDER_4_5", 4, 0, HighProbOutcomeWon},
		{"home_u45_5_goals_loss", "HOME_UNDER_4_5", 5, 0, HighProbOutcomeLost},
		{"away_u45_4_goals_win", "AWAY_UNDER_4_5", 0, 4, HighProbOutcomeWon},
		{"away_u45_5_goals_loss", "AWAY_UNDER_4_5", 0, 5, HighProbOutcomeLost},
		{"unsupported_selection", "HOME_EXACT_3_5", 3, 0, HighProbOutcomePending},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := settleQualifyingSelection("TEAM_GOALS", tc.sel, tc.home, tc.away)
			if got != tc.expected {
				t.Fatalf("settleQualifyingSelection(TEAM_GOALS, %s, %d, %d) = %s, want %s",
					tc.sel, tc.home, tc.away, got, tc.expected)
			}
		})
	}
}

func TestTeamGoalsShadowOddsMatchingAndStaleRejection(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(2 * time.Hour)

	// Verify OddsRelay normalization for home/away Under 3.5 & 4.5
	m1, s1, ok1 := oddsrelay.NormalizeMarketSelection("team_total_home", oddsrelay.OutcomeOdds{Side: "under", Point: shadowFloatPtr(3.5), Unit: "goals", Price: 1.18})
	m2, s2, ok2 := oddsrelay.NormalizeMarketSelection("team_total_away", oddsrelay.OutcomeOdds{Side: "under", Point: shadowFloatPtr(4.5), Unit: "goals", Price: 1.03})
	if !ok1 || m1 != "TEAM_GOALS" || s1 != "HOME_UNDER_3_5" {
		t.Fatalf("unexpected home u3.5 norm: (%s, %s, %v)", m1, s1, ok1)
	}
	if !ok2 || m2 != "TEAM_GOALS" || s2 != "AWAY_UNDER_4_5" {
		t.Fatalf("unexpected away u4.5 norm: (%s, %s, %v)", m2, s2, ok2)
	}

	input := RecommendedDayInput{
		Fixtures: []RecommendedFixtureInput{
			{
				Competition: Competition{Name: "Test League"},
				HomeAliases: []string{"Alpha FC"},
				AwayAliases: []string{"Beta FC"},
				Fixture: Fixture{
					ID:        "fx-1",
					Status:    "SCHEDULED",
					KickoffAt: kickoff,
					Home:      Team{Name: "Alpha FC"},
					Away:      Team{Name: "Beta FC"},
					HomeScore: intPtr(4),
					AwayScore: intPtr(2),
				},
				Markets: []QualifyingMarketEntry{
					{MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5", Probability: 0.94, ThresholdPct: 80, ModelID: "M1", ModelVersion: "v1", ForecastID: "f1"},
					// Duplicate candidate with higher probability should win deduplication
					{MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5", Probability: 0.955, ThresholdPct: 80, ModelID: "M1", ModelVersion: "v1", ForecastID: "f1b"},
					{MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_4_5", Probability: 0.992, ThresholdPct: 80, ModelID: "M1", ModelVersion: "v1", ForecastID: "f1"},
					{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_3_5", Probability: 0.975, ThresholdPct: 80, ModelID: "M1", ModelVersion: "v1", ForecastID: "f1"},
					{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5", Probability: 0.998, ThresholdPct: 80, ModelID: "M1", ModelVersion: "v1", ForecastID: "f1"},
					{MarketID: "TOTAL_GOALS_4_5", SelectionKey: "UNDER", Probability: 0.93, ThresholdPct: 80},
					{MarketID: "UNKNOWN_MARKET", SelectionKey: "FOO", Probability: 0.99, ThresholdPct: 80},
				},
			},
		},
	}

	snapshot := oddsrelay.DayOddsSnapshot{
		Events: []oddsrelay.EventOdds{
			{
				HomeTeam:     "Alpha FC",
				AwayTeam:     "Beta FC",
				CommenceTime: kickoff,
				Markets: []oddsrelay.MarketOdds{
					{
						Key:        "team_total_home",
						LastUpdate: now.Add(-15 * time.Minute),
						Outcomes: []oddsrelay.OutcomeOdds{
							{Side: "under", Point: shadowFloatPtr(3.5), Unit: "goals", Price: 1.15},
							{Side: "over", Point: shadowFloatPtr(3.5), Unit: "goals", Price: 5.20},
							{Side: "under", Point: shadowFloatPtr(4.5), Unit: "goals", Price: 1.03},
						},
					},
					{
						Key:        "team_total_away",
						LastUpdate: now.Add(-8 * time.Hour), // Stale! (> 6h maxStaleness)
						Outcomes: []oddsrelay.OutcomeOdds{
							{Side: "under", Point: shadowFloatPtr(3.5), Unit: "goals", Price: 1.12},
						},
					},
				},
			},
		},
	}

	obs := EvaluateTeamGoalsShadowDay(input, snapshot, nil, now, 6*time.Hour)
	if len(obs) != 2 {
		t.Fatalf("expected 2 observations (HOME and AWAY), got %d", len(obs))
	}

	homeObs, awayObs := obs[0], obs[1]
	if homeObs.TeamSide != "HOME" || awayObs.TeamSide != "AWAY" {
		t.Fatalf("unexpected sides: %s, %s", homeObs.TeamSide, awayObs.TeamSide)
	}
	if homeObs.Under35Prob == nil || math.Abs(*homeObs.Under35Prob-0.955) > 1e-6 {
		t.Fatalf("duplicate candidate dedup failed, got %v", homeObs.Under35Prob)
	}
	if homeObs.ProbDelta == nil || math.Abs(*homeObs.ProbDelta-(0.992-0.955)) > 1e-6 {
		t.Fatalf("unexpected prob delta: %v", homeObs.ProbDelta)
	}
	if homeObs.Under35Odds == nil || *homeObs.Under35Odds != 1.15 {
		t.Fatalf("expected home U3.5 odds 1.15, got %v", homeObs.Under35Odds)
	}
	if homeObs.Under35Outcome != HighProbOutcomeLost || homeObs.Under45Outcome != HighProbOutcomeWon {
		t.Fatalf("expected 4-goal home outcome U3.5=LOST, U4.5=WON; got %s, %s", homeObs.Under35Outcome, homeObs.Under45Outcome)
	}
	// Away isolation: stale odds rejected for Away without breaking Home
	if !awayObs.Under35StaleRejected || awayObs.Under35Odds != nil {
		t.Fatalf("expected away U3.5 stale odds rejected, got stale=%v odds=%v", awayObs.Under35StaleRejected, awayObs.Under35Odds)
	}
	if awayObs.Under35Outcome != HighProbOutcomeWon {
		t.Fatalf("expected away 2-goal outcome U3.5=WON, got %s", awayObs.Under35Outcome)
	}
	if awayObs.StrategyDecisions["E_PROB_VALUE_BALANCE"] != "ABSTAIN" {
		t.Fatalf("expected Strategy E to ABSTAIN without valid odds, got %s", awayObs.StrategyDecisions["E_PROB_VALUE_BALANCE"])
	}
	if homeObs.SameFixturePairRelationship == "DIRECT_CONTRADICTION" || homeObs.SameFixturePairRelationship == "" {
		t.Fatalf("unexpected pair relationship: %s", homeObs.SameFixturePairRelationship)
	}
}

func TestTeamGoalsShadowAppendImmutabilityAndInterruptedWriteRecovery(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "shadow.jsonl")

	// Simulate an interrupted write with one valid line followed by a truncated trailing line.
	initial := TeamGoalsShadowObservation{
		FixtureID:         "fx-1",
		TeamSide:          "HOME",
		DecisionAt:        time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC),
		Under35Prob:       shadowFloatPtr(0.95),
		Under35Odds:       shadowFloatPtr(1.16),
		StrategyDecisions: map[string]string{"B_STRICT_U35": "UNDER_3_5"},
		Under35Outcome:    HighProbOutcomePending,
		Under45Outcome:    HighProbOutcomePending,
	}
	raw, _ := json.Marshal(initial)
	corruptedFile := string(raw) + "\n{\"fixture_id\":\"fx-partial\",\"team_side\":\"AW"
	if err := os.WriteFile(path, []byte(corruptedFile), 0o644); err != nil {
		t.Fatal(err)
	}

	// Attempt to append an updated observation for fx-1|HOME (must NOT overwrite) and a new fx-1|AWAY.
	updatedHome := initial
	updatedHome.Under35Odds = shadowFloatPtr(1.25)
	newAway := TeamGoalsShadowObservation{
		FixtureID:         "fx-1",
		TeamSide:          "AWAY",
		DecisionAt:        time.Date(2026, 12, 17, 11, 0, 0, 0, time.UTC),
		Under35Prob:       shadowFloatPtr(0.97),
		StrategyDecisions: map[string]string{"B_STRICT_U35": "UNDER_3_5"},
		Under35Outcome:    HighProbOutcomePending,
		Under45Outcome:    HighProbOutcomePending,
	}

	added, err := AppendTeamGoalsShadowObservations(path, []TeamGoalsShadowObservation{updatedHome, newAway})
	if err != nil {
		t.Fatalf("AppendTeamGoalsShadowObservations failed: %v", err)
	}
	if added != 1 {
		t.Fatalf("expected 1 newly added observation, got %d", added)
	}

	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(string(data)), "\n")
	if len(lines) != 2 {
		t.Fatalf("expected 2 valid lines after recovery, got %d", len(lines))
	}
	var gotHome TeamGoalsShadowObservation
	if err := json.Unmarshal([]byte(lines[0]), &gotHome); err != nil {
		t.Fatal(err)
	}
	if gotHome.Under35Odds == nil || *gotHome.Under35Odds != 1.16 {
		t.Fatalf("original decision-time odds were overwritten: got %v, want 1.16", gotHome.Under35Odds)
	}
}
