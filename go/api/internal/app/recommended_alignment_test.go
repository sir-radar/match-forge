package app

import (
	"math"
	"testing"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

func testAlignmentFixtureInput(
	fixtureID, homeName, awayName string,
	kickoff time.Time,
	markets []QualifyingMarketEntry,
) RecommendedFixtureInput {
	return RecommendedFixtureInput{
		Competition:     Competition{ID: "comp-1", Name: "Test League"},
		Fixture:         Fixture{ID: fixtureID, KickoffAt: kickoff, Status: "SCHEDULED", Home: Team{ID: fixtureID + "-h", Name: homeName}, Away: Team{ID: fixtureID + "-a", Name: awayName}},
		HomeAliases:     []string{homeName},
		AwayAliases:     []string{awayName},
		QualifyingCount: len(markets),
		Markets:         markets,
	}
}

func TestOutcomeRelationshipClassificationScenarios(t *testing.T) {
	t.Parallel()

	// Scenario A: Compatible Under and Over markets.
	if rel := ClassifyOutcomeRelationship("TOTAL_GOALS_4_5", "UNDER", "TOTAL_GOALS_3_5", "UNDER"); rel.Relationship != RelationshipReinforcing {
		t.Fatalf("expected U4.5 vs U3.5 to be REINFORCING, got %+v", rel)
	}
	if rel := ClassifyOutcomeRelationship("TOTAL_GOALS_3_5", "UNDER", "TOTAL_GOALS_1_5", "OVER"); rel.Relationship != RelationshipCompatible {
		t.Fatalf("expected U3.5 vs O1.5 to be COMPATIBLE, got %+v", rel)
	}
	if rel := ClassifyOutcomeRelationship("TOTAL_GOALS_4_5", "UNDER", "TOTAL_GOALS_1_5", "OVER"); rel.Relationship != RelationshipCompatible {
		t.Fatalf("expected U4.5 vs O1.5 to be COMPATIBLE, got %+v", rel)
	}

	// Scenario B: Genuine direct contradiction.
	if rel := ClassifyOutcomeRelationship("TOTAL_GOALS_2_5", "UNDER", "TOTAL_GOALS_2_5", "OVER"); rel.Relationship != RelationshipDirectContradiction {
		t.Fatalf("expected U2.5 vs O2.5 to be DIRECT_CONTRADICTION, got %+v", rel)
	}
	if rel := ClassifyOutcomeRelationship("TOTAL_GOALS_1_5", "UNDER", "BTTS", "YES"); rel.Relationship != RelationshipDirectContradiction {
		t.Fatalf("expected U1.5 vs BTTS YES to be DIRECT_CONTRADICTION, got %+v", rel)
	}
	if rel := ClassifyOutcomeRelationship("RESULT_1X2", "HOME", "DOUBLE_CHANCE", "AWAY_OR_DRAW"); rel.Relationship != RelationshipDirectContradiction {
		t.Fatalf("expected HOME vs X2 to be DIRECT_CONTRADICTION, got %+v", rel)
	}

	// Scenario C: Narrow compatibility (e.g. Under 2.5 + Over 1.5 wins only on exact 2 goals).
	narrow := ClassifyOutcomeRelationship("TOTAL_GOALS_2_5", "UNDER", "TOTAL_GOALS_1_5", "OVER")
	if narrow.Relationship != RelationshipNarrowCompatibility {
		t.Fatalf("expected U2.5 vs O1.5 to be NARROW_COMPATIBILITY, got %+v", narrow)
	}
	bttsNarrow := ClassifyOutcomeRelationship("TOTAL_GOALS_2_5", "UNDER", "BTTS", "YES")
	if bttsNarrow.Relationship != RelationshipNarrowCompatibility {
		t.Fatalf("expected U2.5 vs BTTS YES to be NARROW_COMPATIBILITY, got %+v", bttsNarrow)
	}

	// Reinforcing cross-market pairs.
	if rel := ClassifyOutcomeRelationship("RESULT_1X2", "HOME", "DOUBLE_CHANCE", "HOME_OR_DRAW"); rel.Relationship != RelationshipReinforcing {
		t.Fatalf("expected HOME vs 1X to be REINFORCING, got %+v", rel)
	}

	// Asian handicap settlement semantics.
	if rel := ClassifyOutcomeRelationship("ASIAN_GOAL_HANDICAP", "HOME_-0.5", "ASIAN_GOAL_HANDICAP", "AWAY_-0.5"); rel.Relationship != RelationshipDirectContradiction {
		t.Fatalf("expected AH HOME_-0.5 vs AWAY_-0.5 to be DIRECT_CONTRADICTION, got %+v", rel)
	}
	if rel := ClassifyOutcomeRelationship("ASIAN_GOAL_HANDICAP", "HOME_-0.5", "ASIAN_GOAL_HANDICAP", "HOME_-0.25"); rel.Relationship != RelationshipReinforcing {
		t.Fatalf("expected AH HOME_-0.5 vs HOME_-0.25 to be REINFORCING, got %+v", rel)
	}
	if rel := ClassifyOutcomeRelationship("ASIAN_GOAL_HANDICAP", "HOME_0", "ASIAN_GOAL_HANDICAP", "AWAY_0"); rel.Relationship != RelationshipDirectContradiction {
		t.Fatalf("expected AH HOME_0 vs AWAY_0 to be DIRECT_CONTRADICTION, got %+v", rel)
	}

	// Scenario H: Unsupported / period-specific / malformed markets must be UNRELATED.
	if rel := ClassifyOutcomeRelationship("FIRST_HALF_RESULT", "HOME", "RESULT_1X2", "AWAY"); rel.Relationship != RelationshipUnrelated {
		t.Fatalf("expected unsupported FIRST_HALF_RESULT to be UNRELATED, got %+v", rel)
	}
	if rel := ClassifyOutcomeRelationship("CORNERS_TOTAL", "OVER_9_5", "TOTAL_GOALS_2_5", "UNDER"); rel.Relationship != RelationshipUnrelated {
		t.Fatalf("expected unsupported CORNERS_TOTAL to be UNRELATED, got %+v", rel)
	}
	if rel := ClassifyOutcomeRelationship("", "HOME", "RESULT_1X2", "HOME"); rel.Relationship != RelationshipUnrelated {
		t.Fatalf("expected empty market ID to be UNRELATED, got %+v", rel)
	}
}

func TestAlignmentThreeDimensionsAndScenarioABCE(t *testing.T) {
	t.Parallel()

	// Scenario A: U4.5, U3.5, O1.5 are all compatible and eligible.
	compatEntries := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_4_5", SelectionKey: "UNDER", Probability: 0.94},
		{MarketID: "TOTAL_GOALS_3_5", SelectionKey: "UNDER", Probability: 0.86},
		{MarketID: "TOTAL_GOALS_1_5", SelectionKey: "OVER", Probability: 0.84},
	}
	compatScores := EvaluateFixtureAlignment(compatEntries)
	o15 := compatScores[alignmentSelectionKey{"TOTAL_GOALS_1_5", "OVER"}]
	if !o15.Eligible || o15.DirectContradictionCount != 0 {
		t.Fatalf("expected O1.5 to be eligible with 0 direct contradictions, got %+v", o15)
	}
	if o15.MarketCompatibilityScore <= 0.55 {
		t.Fatalf("expected high MarketCompatibilityScore for O1.5 with U3.5/U4.5, got %+v", o15)
	}

	// Scenario C: U2.5 + O1.5 has lower MarketCompatibilityScore than U3.5 + O1.5.
	narrowEntries := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_2_5", SelectionKey: "UNDER", Probability: 0.85},
		{MarketID: "TOTAL_GOALS_1_5", SelectionKey: "OVER", Probability: 0.84},
	}
	narrowScores := EvaluateFixtureAlignment(narrowEntries)
	u25Narrow := narrowScores[alignmentSelectionKey{"TOTAL_GOALS_2_5", "UNDER"}]
	if u25Narrow.NarrowConflictCount != 1 || u25Narrow.DirectContradictionCount != 0 {
		t.Fatalf("expected U2.5 vs O1.5 to record NarrowConflictCount=1, Direct=0, got %+v", u25Narrow)
	}
	broadEntries := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_3_5", SelectionKey: "UNDER", Probability: 0.85},
		{MarketID: "TOTAL_GOALS_1_5", SelectionKey: "OVER", Probability: 0.84},
	}
	broadScores := EvaluateFixtureAlignment(broadEntries)
	u35Broad := broadScores[alignmentSelectionKey{"TOTAL_GOALS_3_5", "UNDER"}]
	if u25Narrow.MarketCompatibilityScore >= u35Broad.MarketCompatibilityScore {
		t.Fatalf("expected narrow U2.5+O1.5 compat (%.4f) < broad U3.5+O1.5 compat (%.4f)",
			u25Narrow.MarketCompatibilityScore, u35Broad.MarketCompatibilityScore)
	}

	// Scenario E: Correlated total-goals variations must not inflate IndependentConsensusScore.
	singleFamilyEntries := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_1_5", SelectionKey: "UNDER", Probability: 0.82},
		{MarketID: "TOTAL_GOALS_2_5", SelectionKey: "UNDER", Probability: 0.88},
		{MarketID: "TOTAL_GOALS_3_5", SelectionKey: "UNDER", Probability: 0.93},
		{MarketID: "TOTAL_GOALS_4_5", SelectionKey: "UNDER", Probability: 0.97},
	}
	singleFamilyScores := EvaluateFixtureAlignment(singleFamilyEntries)
	u15SameFam := singleFamilyScores[alignmentSelectionKey{"TOTAL_GOALS_1_5", "UNDER"}]
	if u15SameFam.IndependentConsensusScore != 0 || u15SameFam.SupportingFamilyCount != 0 {
		t.Fatalf("expected 0 independent consensus when all peers are TOTAL_GOALS variations, got %+v", u15SameFam)
	}

	// Same-model multi-family entries: compatible across market families, but single underlying model
	// must NOT inflate IndependentConsensusScore.
	sameModelMultiFamily := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_2_5", SelectionKey: "UNDER", Probability: 0.88, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2"},
		{MarketID: "TOTAL_GOALS_3_5", SelectionKey: "UNDER", Probability: 0.93, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2"},
		{MarketID: "BTTS", SelectionKey: "NO", Probability: 0.84, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2"},
		{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_1_5", Probability: 0.87, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2"},
	}
	sameModelScores := EvaluateFixtureAlignment(sameModelMultiFamily)
	u25SameModel := sameModelScores[alignmentSelectionKey{"TOTAL_GOALS_2_5", "UNDER"}]
	if u25SameModel.SupportingFamilyCount != 2 || u25SameModel.IndependentConsensusScore != 0 || !u25SameModel.SingleSourceDominated {
		t.Fatalf("expected 0 independent consensus for single-model multi-family outputs, got %+v", u25SameModel)
	}

	// Genuine multi-model multi-family entries: distinct prediction sources increase IndependentConsensusScore.
	multiFamilyEntries := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_2_5", SelectionKey: "UNDER", Probability: 0.88, ModelID: "MODEL_A", ModelVersion: "v1"},
		{MarketID: "TOTAL_GOALS_3_5", SelectionKey: "UNDER", Probability: 0.93, ModelID: "MODEL_A", ModelVersion: "v1"},
		{MarketID: "BTTS", SelectionKey: "NO", Probability: 0.84, ModelID: "MODEL_B", ModelVersion: "v1"},
		{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_1_5", Probability: 0.87, ModelID: "MODEL_C", ModelVersion: "v1"},
	}
	multiFamilyScores := EvaluateFixtureAlignment(multiFamilyEntries)
	u25Multi := multiFamilyScores[alignmentSelectionKey{"TOTAL_GOALS_2_5", "UNDER"}]
	if u25Multi.IndependentSourceCount != 3 || u25Multi.IndependentConsensusScore <= 0.45 || u25Multi.SingleSourceDominated {
		t.Fatalf("expected 3 independent sources and strong IndependentConsensusScore, got %+v", u25Multi)
	}

	// Scenario B: Direct contradiction dimension check.
	contraEntries := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_2_5", SelectionKey: "UNDER", Probability: 0.84},
		{MarketID: "TOTAL_GOALS_2_5", SelectionKey: "OVER", Probability: 0.83},
	}
	contraScores := EvaluateFixtureAlignment(contraEntries)
	u25Contra := contraScores[alignmentSelectionKey{"TOTAL_GOALS_2_5", "UNDER"}]
	if u25Contra.Eligible || u25Contra.ContradictionStrengthScore < 0.65 || u25Contra.DirectContradictionCount != 1 {
		t.Fatalf("expected direct contradiction to fail eligibility with high ContradictionStrengthScore, got %+v", u25Contra)
	}
}

func TestRecommendedSelectionScenarioDHighProbConflictRejected(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	kickoff := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)

	// Scenario D + F: Strong multi-feature home-control & low-scoring consensus,
	// plus an isolated 95% BTTS Yes candidate with higher odds (2.40) that directly
	// contradicts Home Clean Sheet, Away Under 0.5, and Scoring Teams Only Home.
	markets := []QualifyingMarketEntry{
		{MarketID: "BTTS", MarketName: "Both Teams to Score (BTTS)", SelectionKey: "YES", SelectionLabel: "Yes", Probability: 0.95, ProbabilityPct: 95, ThresholdPct: 80},
		{MarketID: "TOTAL_GOALS_2_5", MarketName: "Over/Under 2.5 Goals", SelectionKey: "UNDER", SelectionLabel: "Under 2.5", Probability: 0.84, ProbabilityPct: 84, ThresholdPct: 80},
		{MarketID: "RESULT_1X2", MarketName: "Match Result (1X2)", SelectionKey: "HOME", SelectionLabel: "Home win", Probability: 0.85, ProbabilityPct: 85, ThresholdPct: 80},
		{MarketID: "CLEAN_SHEET", MarketName: "Clean Sheet", SelectionKey: "HOME_YES", SelectionLabel: "Home clean sheet — Yes", Probability: 0.86, ProbabilityPct: 86, ThresholdPct: 80},
		{MarketID: "TEAM_GOALS", MarketName: "Team Goals", SelectionKey: "AWAY_UNDER_0_5", SelectionLabel: "Away Under 0.5", Probability: 0.86, ProbabilityPct: 86, ThresholdPct: 80},
		{MarketID: "SCORING_TEAMS", MarketName: "Scoring Teams", SelectionKey: "ONLY_HOME", SelectionLabel: "Only Home", Probability: 0.84, ProbabilityPct: 84, ThresholdPct: 80},
	}

	input := RecommendedDayInput{
		Date:          "2026-12-17",
		Timezone:      "Africa/Lagos",
		TotalFixtures: 1,
		Fixtures:      []RecommendedFixtureInput{testAlignmentFixtureInput("fix-d", "Arsenal", "Burnley", kickoff, markets)},
	}

	pt := func(v float64) *float64 { return &v }
	snap := oddsrelay.DayOddsSnapshot{
		Provider: "oddsrelay",
		Events: []oddsrelay.EventOdds{{
			EventID: "ev-d", CommenceTime: kickoff, HomeTeam: "Arsenal", AwayTeam: "Burnley", LastUpdate: now,
			Markets: []oddsrelay.MarketOdds{
				{Key: "btts", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Name: "Yes", Price: 2.40}}},
				{Key: "over_under", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{
					{Side: "under", Point: pt(2.5), Unit: "goals", Price: 1.75},
				}},
				{Key: "h2h", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "home", Price: 1.65}}},
			},
		}},
	}

	resp := BuildRecommendedDay(input, snap, nil, now, 6*time.Hour)
	if len(resp.Fixtures) != 1 {
		t.Fatalf("expected 1 fixture, got %d", len(resp.Fixtures))
	}
	sels := resp.Fixtures[0].Selections
	if len(sels) != 2 {
		t.Fatalf("expected 2 consensus-aligned selections, got %d", len(sels))
	}
	for _, s := range sels {
		if s.MarketID == "BTTS" && s.SelectionKey == "YES" {
			t.Fatalf("isolated contradictory BTTS Yes (95%%, 2.40 odds) must be rejected, got %+v", sels)
		}
		if s.Alignment == nil || !s.Alignment.Eligible {
			t.Fatalf("expected populated eligible Alignment on selection, got %+v", s.Alignment)
		}
	}
	if sels[0].MarketID != "RESULT_1X2" || sels[1].MarketID != "TOTAL_GOALS_2_5" {
		t.Fatalf("expected Home Win (85%%) and Under 2.5 (84%%) to be selected, got %+v", sels)
	}
}

func TestRecommendedSelectionScenarioGInsufficientAlignmentAndPartialReturn(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	kickoff := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)

	// Fixture 1: All candidates directly contradict each other -> must return 0 recommendations.
	allConflict := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_2_5", MarketName: "Over/Under 2.5 Goals", SelectionKey: "OVER", SelectionLabel: "Over 2.5", Probability: 0.85, ProbabilityPct: 85},
		{MarketID: "TOTAL_GOALS_2_5", MarketName: "Over/Under 2.5 Goals", SelectionKey: "UNDER", SelectionLabel: "Under 2.5", Probability: 0.84, ProbabilityPct: 84},
	}

	// Fixture 2: Only 1 selection survives (BTTS NO is compatible with Under 1.5, while Over 2.5 contradicts Under 1.5).
	// Wait: Under 1.5 and Over 2.5 both contradict each other, so let's make 1 non-contradictory + 2 conflicting?
	// Better: Under 3.5 (compatible with BTTS NO), plus Home Win (0.85) vs Away Win (0.83) — only Under 3.5 is non-contradictory!
	oneClean := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_3_5", MarketName: "Over/Under 3.5 Goals", SelectionKey: "UNDER", SelectionLabel: "Under 3.5", Probability: 0.88, ProbabilityPct: 88},
		{MarketID: "RESULT_1X2", MarketName: "Match Result (1X2)", SelectionKey: "HOME", SelectionLabel: "Home win", Probability: 0.85, ProbabilityPct: 85},
		{MarketID: "RESULT_1X2", MarketName: "Match Result (1X2)", SelectionKey: "AWAY", SelectionLabel: "Away win", Probability: 0.83, ProbabilityPct: 83},
	}

	input := RecommendedDayInput{
		Date:          "2026-12-17",
		Timezone:      "Africa/Lagos",
		TotalFixtures: 2,
		Fixtures: []RecommendedFixtureInput{
			testAlignmentFixtureInput("fix-g1", "Team Alpha", "Team Beta", kickoff, allConflict),
			testAlignmentFixtureInput("fix-g2", "Team Gamma", "Team Delta", kickoff, oneClean),
		},
	}

	pt := func(v float64) *float64 { return &v }
	snap := oddsrelay.DayOddsSnapshot{
		Provider: "oddsrelay",
		Events: []oddsrelay.EventOdds{
			{
				EventID: "ev-g1", CommenceTime: kickoff, HomeTeam: "Team Alpha", AwayTeam: "Team Beta", LastUpdate: now,
				Markets: []oddsrelay.MarketOdds{{
					Key: "over_under", LastUpdate: now,
					Outcomes: []oddsrelay.OutcomeOdds{
						{Side: "over", Point: pt(2.5), Unit: "goals", Price: 1.90},
						{Side: "under", Point: pt(2.5), Unit: "goals", Price: 1.90},
					},
				}},
			},
			{
				EventID: "ev-g2", CommenceTime: kickoff, HomeTeam: "Team Gamma", AwayTeam: "Team Delta", LastUpdate: now,
				Markets: []oddsrelay.MarketOdds{
					{Key: "over_under", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.40}}},
					{Key: "h2h", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "home", Price: 2.00}, {Side: "away", Price: 3.10}}},
				},
			},
		},
	}

	resp := BuildRecommendedDay(input, snap, nil, now, 6*time.Hour)
	if len(resp.ProbabilityOnlyFixtures) != 1 || resp.ProbabilityOnlyFixtures[0].ReasonCode != "CONFLICTING_PREDICTIONS" {
		t.Fatalf("expected fix-g1 in ProbabilityOnlyFixtures with CONFLICTING_PREDICTIONS, got %+v", resp.ProbabilityOnlyFixtures)
	}
	if len(resp.Fixtures) != 1 || resp.Fixtures[0].Fixture.ID != "fix-g2" {
		t.Fatalf("expected only fix-g2 recommended, got %+v", resp.Fixtures)
	}
	if len(resp.Fixtures[0].Selections) != 1 || resp.Fixtures[0].Selections[0].MarketID != "TOTAL_GOALS_3_5" {
		t.Fatalf("expected 1 non-contradictory selection for fix-g2, got %+v", resp.Fixtures[0].Selections)
	}
}

func TestAlignmentScenarioIDuplicatesStaleVoidedAndFixtureIsolation(t *testing.T) {
	t.Parallel()
	voidOutcome := HighProbOutcomeVoid

	// Duplicate BTTS NO entries, one stale, one voided, one invalid NaN probability.
	entries := []QualifyingMarketEntry{
		{MarketID: "TOTAL_GOALS_2_5", SelectionKey: "UNDER", Probability: 0.85},
		{MarketID: "BTTS", SelectionKey: "NO", Probability: 0.84, ModelID: "m1"},
		{MarketID: "BTTS", SelectionKey: "NO", Probability: 0.82, ModelID: "m2"},
		{MarketID: "TEAM_TO_SCORE", SelectionKey: "HOME_YES", Probability: 0.90, Freshness: "STALE"},
		{MarketID: "DRAW_NO_BET", SelectionKey: "HOME", Probability: 0.88, Outcome: &voidOutcome},
		{MarketID: "TOTAL_GOALS_1_5", SelectionKey: "OVER", Probability: math.NaN()},
	}
	scores := EvaluateFixtureAlignment(entries)
	u25 := scores[alignmentSelectionKey{"TOTAL_GOALS_2_5", "UNDER"}]
	if u25.ComparableOutcomeCount != 1 || u25.SupportingFamilyCount != 1 {
		t.Fatalf("expected duplicates/stale/void/NaN excluded so only 1 comparable BTTS NO remains, got %+v", u25)
	}

	// Single-prediction fixture fails safely with neutral eligible score.
	single := EvaluateFixtureAlignment([]QualifyingMarketEntry{
		{MarketID: "RESULT_1X2", SelectionKey: "HOME", Probability: 0.86},
	})
	homeSingle := single[alignmentSelectionKey{"RESULT_1X2", "HOME"}]
	if !homeSingle.Eligible || homeSingle.ComparableOutcomeCount != 0 || homeSingle.FinalAlignmentScore != 0.50 {
		t.Fatalf("expected single-prediction fixture to be neutral eligible, got %+v", homeSingle)
	}

	// Cross-fixture isolation: BuildRecommendedDay evaluates each canonical fixture independently
	// even when team names are similar.
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	kickoff1 := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)
	kickoff2 := time.Date(2026, 12, 17, 19, 0, 0, 0, time.UTC)
	pt := func(v float64) *float64 { return &v }
	input := RecommendedDayInput{
		Date:          "2026-12-17",
		Timezone:      "UTC",
		TotalFixtures: 2,
		Fixtures: []RecommendedFixtureInput{
			testAlignmentFixtureInput("fix-iso-1", "Manchester United", "Chelsea", kickoff1, []QualifyingMarketEntry{
				{MarketID: "TOTAL_GOALS_2_5", MarketName: "O/U 2.5", SelectionKey: "UNDER", SelectionLabel: "Under 2.5", Probability: 0.85, ProbabilityPct: 85},
			}),
			testAlignmentFixtureInput("fix-iso-2", "Manchester City", "Chelsea", kickoff2, []QualifyingMarketEntry{
				{MarketID: "TOTAL_GOALS_2_5", MarketName: "O/U 2.5", SelectionKey: "OVER", SelectionLabel: "Over 2.5", Probability: 0.86, ProbabilityPct: 86},
			}),
		},
	}
	snap := oddsrelay.DayOddsSnapshot{
		Provider: "oddsrelay",
		Events: []oddsrelay.EventOdds{
			{
				EventID: "ev-iso-1", CommenceTime: kickoff1, HomeTeam: "Manchester United", AwayTeam: "Chelsea", LastUpdate: now,
				Markets: []oddsrelay.MarketOdds{{Key: "over_under", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "under", Point: pt(2.5), Unit: "goals", Price: 1.80}}}},
			},
			{
				EventID: "ev-iso-2", CommenceTime: kickoff2, HomeTeam: "Manchester City", AwayTeam: "Chelsea", LastUpdate: now,
				Markets: []oddsrelay.MarketOdds{{Key: "over_under", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "over", Point: pt(2.5), Unit: "goals", Price: 1.75}}}},
			},
		},
	}
	resp := BuildRecommendedDay(input, snap, nil, now, 6*time.Hour)
	if len(resp.Fixtures) != 2 {
		t.Fatalf("expected both distinct canonical fixtures to remain isolated and eligible, got %d", len(resp.Fixtures))
	}
}

func TestStandardProbabilityFirstPreventsAlignmentDisplacementRegression(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	kickoff := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)

	// Reproduces the Dec 12-16 PR #1478 regression: AWAY_UNDER_4_5 (98.5%) has slightly lower
	// alignment than TOTAL_GOALS_3_5 UNDER (82.0%), which has more independent-family support.
	// Probability-first ranking must keep 98.5% ahead of 82.0%.
	markets := []QualifyingMarketEntry{
		{MarketID: "TEAM_GOALS", MarketName: "Team Goals", SelectionKey: "AWAY_UNDER_4_5", SelectionLabel: "Away Under 4.5", Probability: 0.985, ProbabilityPct: 98.5, ThresholdPct: 80},
		{MarketID: "TOTAL_GOALS_3_5", MarketName: "O/U 3.5", SelectionKey: "UNDER", SelectionLabel: "Under 3.5", Probability: 0.82, ProbabilityPct: 82.0, ThresholdPct: 80},
		{MarketID: "BTTS", MarketName: "BTTS", SelectionKey: "NO", SelectionLabel: "No", Probability: 0.81, ProbabilityPct: 81.0, ThresholdPct: 80},
	}
	input := RecommendedDayInput{
		Date: "2026-12-17", Timezone: "Africa/Lagos", TotalFixtures: 1,
		Fixtures: []RecommendedFixtureInput{testAlignmentFixtureInput("fix-reg", "Team A", "Team B", kickoff, markets)},
	}
	pt := func(v float64) *float64 { return &v }
	snap := oddsrelay.DayOddsSnapshot{
		Provider: "oddsrelay",
		Events: []oddsrelay.EventOdds{{
			EventID: "ev-reg", CommenceTime: kickoff, HomeTeam: "Team A", AwayTeam: "Team B", LastUpdate: now,
			Markets: []oddsrelay.MarketOdds{
				{Key: "team_total_away", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "under", Point: pt(4.5), Unit: "goals", Price: 1.08}}},
				{Key: "over_under", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.35}}},
				{Key: "btts", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Name: "No", Price: 1.85}}},
			},
		}},
	}
	resp := BuildRecommendedDay(input, snap, nil, now, 6*time.Hour)
	sels := resp.Fixtures[0].Selections
	if len(sels) != 2 || sels[0].SelectionKey != "AWAY_UNDER_4_5" {
		t.Fatalf("expected 98.5%% AWAY_UNDER_4_5 to rank #1 ahead of 82%% Under 3.5, got %+v", sels)
	}
}

func TestOnePickPerFeatureIndependentSelection(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	kickoff1 := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)
	kickoff2 := time.Date(2026, 12, 17, 18, 0, 0, 0, time.UTC)

	// Fixture 1: Has strong TEAM_GOALS (97%, 96%) which dominate Standard top-2, PLUS BTTS NO (89%)
	// which is NOT in Fixture 1's Standard top-2, and a conflicting Over 2.5 (95%) vs Under 2.5 (85%) pair.
	// Fixture 2: Has TOTAL_GOALS_3_5 UNDER (91%) and MATCH_RESULT HOME (88%), plus weaker BTTS NO (82%).
	// Expected FeaturePicks:
	// - MATCH_RESULT -> Fixture 2 HOME (88%)
	// - TOTAL_GOALS -> Fixture 2 Under 3.5 (91%) (since Fixture 1's Under 2.5/Over 2.5 are rejected as contradictory!)
	// - BTTS -> Fixture 1 BTTS NO (89%) — proves independence from Standard tab's top-2!
	// - TEAM_GOALS -> Fixture 1 AWAY_UNDER_4_5 (97%)
	input := RecommendedDayInput{
		Date: "2026-12-17", Timezone: "Africa/Lagos", TotalFixtures: 2,
		Fixtures: []RecommendedFixtureInput{
			testAlignmentFixtureInput("fix-f1", "Arsenal", "Burnley", kickoff1, []QualifyingMarketEntry{
				{MarketID: "TEAM_GOALS", MarketName: "Team Goals", SelectionKey: "AWAY_UNDER_4_5", SelectionLabel: "Away Under 4.5", Probability: 0.97, ProbabilityPct: 97},
				{MarketID: "TEAM_GOALS", MarketName: "Team Goals", SelectionKey: "HOME_UNDER_4_5", SelectionLabel: "Home Under 4.5", Probability: 0.96, ProbabilityPct: 96},
				{MarketID: "BTTS", MarketName: "BTTS", SelectionKey: "NO", SelectionLabel: "No", Probability: 0.89, ProbabilityPct: 89},
				{MarketID: "TOTAL_GOALS_2_5", MarketName: "O/U 2.5", SelectionKey: "OVER", SelectionLabel: "Over 2.5", Probability: 0.95, ProbabilityPct: 95},
				{MarketID: "TOTAL_GOALS_2_5", MarketName: "O/U 2.5", SelectionKey: "UNDER", SelectionLabel: "Under 2.5", Probability: 0.85, ProbabilityPct: 85},
			}),
			testAlignmentFixtureInput("fix-f2", "Liverpool", "Wolves", kickoff2, []QualifyingMarketEntry{
				{MarketID: "TOTAL_GOALS_3_5", MarketName: "O/U 3.5", SelectionKey: "UNDER", SelectionLabel: "Under 3.5", Probability: 0.91, ProbabilityPct: 91},
				{MarketID: "RESULT_1X2", MarketName: "1X2", SelectionKey: "HOME", SelectionLabel: "Home win", Probability: 0.88, ProbabilityPct: 88},
				{MarketID: "BTTS", MarketName: "BTTS", SelectionKey: "NO", SelectionLabel: "No", Probability: 0.82, ProbabilityPct: 82},
			}),
		},
	}

	pt := func(v float64) *float64 { return &v }
	snap := oddsrelay.DayOddsSnapshot{
		Provider: "oddsrelay",
		Events: []oddsrelay.EventOdds{
			{
				EventID: "ev-f1", CommenceTime: kickoff1, HomeTeam: "Arsenal", AwayTeam: "Burnley", LastUpdate: now,
				Markets: []oddsrelay.MarketOdds{
					{Key: "team_total_away", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "under", Point: pt(4.5), Unit: "goals", Price: 1.08}}},
					{Key: "team_total_home", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "under", Point: pt(4.5), Unit: "goals", Price: 1.10}}},
					{Key: "btts", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Name: "No", Price: 1.70}}},
					{Key: "over_under", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{
						{Side: "over", Point: pt(2.5), Unit: "goals", Price: 2.10},
						{Side: "under", Point: pt(2.5), Unit: "goals", Price: 1.75},
					}},
				},
			},
			{
				EventID: "ev-f2", CommenceTime: kickoff2, HomeTeam: "Liverpool", AwayTeam: "Wolves", LastUpdate: now,
				Markets: []oddsrelay.MarketOdds{
					{Key: "over_under", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.45}}},
					{Key: "h2h", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "home", Price: 1.40}}},
					{Key: "btts", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Name: "No", Price: 1.80}}},
				},
			},
		},
	}

	resp := BuildRecommendedDay(input, snap, nil, now, 6*time.Hour)
	if len(resp.FeaturePicks) != 4 {
		t.Fatalf("expected 4 feature picks (1 per non-empty feature), got %d: %+v", len(resp.FeaturePicks), resp.FeaturePicks)
	}
	byFeat := map[string]RecommendedFeaturePick{}
	for _, fp := range resp.FeaturePicks {
		if _, dup := byFeat[fp.FeatureKey]; dup {
			t.Fatalf("duplicate feature pick for %s", fp.FeatureKey)
		}
		byFeat[fp.FeatureKey] = fp
	}
	if byFeat["MATCH_RESULT"].Fixture.ID != "fix-f2" || byFeat["MATCH_RESULT"].Selection.SelectionKey != "HOME" {
		t.Fatalf("unexpected MATCH_RESULT pick: %+v", byFeat["MATCH_RESULT"])
	}
	if byFeat["TOTAL_GOALS"].Fixture.ID != "fix-f2" || byFeat["TOTAL_GOALS"].Selection.MarketID != "TOTAL_GOALS_3_5" {
		t.Fatalf("expected TOTAL_GOALS to skip contradictory fix-f1 and pick fix-f2 Under 3.5, got %+v", byFeat["TOTAL_GOALS"])
	}
	if byFeat["BTTS"].Fixture.ID != "fix-f1" || byFeat["BTTS"].Selection.ProbabilityPct != 89 {
		t.Fatalf("expected BTTS to independently pick fix-f1 BTTS NO (89%%) even though it was #3 in fix-f1 Standard tab, got %+v", byFeat["BTTS"])
	}
	if byFeat["TEAM_GOALS"].Fixture.ID != "fix-f1" || byFeat["TEAM_GOALS"].Selection.SelectionKey != "AWAY_UNDER_4_5" {
		t.Fatalf("unexpected TEAM_GOALS pick: %+v", byFeat["TEAM_GOALS"])
	}
}
