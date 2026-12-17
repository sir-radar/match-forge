package app

import (
	"testing"
	"time"
)

func TestBuildRecommendedDecisionSnapshotsPreKickoffSelectedAndRejected(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC)
	preKickoff := now.Add(2 * time.Hour)
	postKickoff := now.Add(-15 * time.Minute)
	oddsTime := now.Add(-10 * time.Minute)

	input := RecommendedDayInput{
		Date:     "2026-12-17",
		Timezone: "Africa/Lagos",
		Fixtures: []RecommendedFixtureInput{
			{
				PolicyVersion: 3,
				Fixture:       Fixture{ID: "fx-pre", KickoffAt: preKickoff},
				Markets: []QualifyingMarketEntry{
					{
						MarketID: "TEAM_GOALS", Category: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5",
						Probability: 0.985, ThresholdPct: 80, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "fc-1",
					},
					{
						MarketID: "TOTAL_GOALS_4_5", Category: "TOTAL_GOALS", SelectionKey: "UNDER",
						Probability: 0.94, ThresholdPct: 80, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "fc-1",
					},
				},
			},
			{
				PolicyVersion: 3,
				Fixture:       Fixture{ID: "fx-post", KickoffAt: postKickoff},
				Markets: []QualifyingMarketEntry{
					{
						MarketID: "RESULT_1X2", Category: "MATCH_RESULT", SelectionKey: "HOME",
						Probability: 0.90, ThresholdPct: 80, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "fc-2",
					},
				},
			},
			{
				PolicyVersion: 3,
				Fixture:       Fixture{ID: "fx-no-odds", KickoffAt: preKickoff},
				Markets: []QualifyingMarketEntry{
					{
						MarketID: "DOUBLE_CHANCE", Category: "MATCH_RESULT", SelectionKey: "HOME_OR_DRAW",
						Probability: 0.88, ThresholdPct: 80, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "fc-3",
					},
				},
			},
		},
	}

	resp := RecommendedDayResponse{
		Fixtures: []RecommendedFixtureCard{
			{
				Fixture: Fixture{ID: "fx-pre", KickoffAt: preKickoff},
				Selections: []RecommendedSelection{
					{
						MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5",
						RankPosition: 1, DecimalOdds: 1.08, BookmakerKey: "sportybet_ng", OddsUpdatedAt: oddsTime,
					},
				},
			},
		},
		ProbabilityOnlyFixtures: []ProbabilityOnlyFixture{
			{
				Fixture:    Fixture{ID: "fx-no-odds", KickoffAt: preKickoff},
				ReasonCode: "FIXTURE_NOT_COVERED",
			},
		},
	}

	snaps := BuildRecommendedDecisionSnapshots(input, resp, now)
	if len(snaps) != 3 {
		t.Fatalf("expected 3 pre-kickoff snapshots (excluding post-kickoff fx-post), got %d", len(snaps))
	}

	if snaps[0].DecisionStatus != decisionStatusSelected || snaps[0].DecimalOdds == nil || *snaps[0].DecimalOdds != 1.08 {
		t.Fatalf("expected first snapshot selected with odds 1.08, got %+v", snaps[0])
	}
	if snaps[1].DecisionStatus != decisionStatusRejected || snaps[1].RejectionReason == nil || *snaps[1].RejectionReason != "NOT_SELECTED_IN_TOP_TWO" {
		t.Fatalf("expected second snapshot rejected as NOT_SELECTED_IN_TOP_TWO, got %+v", snaps[1])
	}
	if snaps[2].DecisionStatus != decisionStatusRejected || snaps[2].DecimalOdds != nil || *snaps[2].RejectionReason != "FIXTURE_NOT_COVERED" {
		t.Fatalf("expected third snapshot rejected with nil odds and FIXTURE_NOT_COVERED, got %+v", snaps[2])
	}

	// New forecast ID produces a distinct provenance/dedup identity rather than overwriting.
	input.Fixtures[0].Markets[0].ForecastID = "fc-1-updated"
	snaps2 := BuildRecommendedDecisionSnapshots(input, resp, now)
	if snaps2[0].ProvenanceKey == snaps[0].ProvenanceKey {
		t.Fatalf("expected updated forecast_id to produce distinct provenance key")
	}
}
