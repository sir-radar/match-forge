package oddscompare

import (
	"testing"
	"time"

	"football-forecasting/go/api/internal/oddfeeds"
	"football-forecasting/go/api/internal/oddsrelay"
)

func pt(v float64) *float64 { return &v }

func TestBuildReportMatchingAndDistributions(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(3 * time.Hour)

	targets := []TargetFixture{
		{
			FixtureID: "fix-exact", CompetitionName: "Premier League", KickoffAtUTC: kickoff,
			HomeTeamName: "Arsenal", AwayTeamName: "Chelsea",
		},
		{
			FixtureID: "fix-alias", CompetitionName: "La Liga", KickoffAtUTC: kickoff,
			HomeTeamName: "Atletico Madrid", HomeAliases: []string{"Atl. Madrid"},
			AwayTeamName: "Sevilla", AwayAliases: []string{"Sevilla FC"},
		},
		{
			FixtureID: "fix-swap", CompetitionName: "Serie A", KickoffAtUTC: kickoff,
			HomeTeamName: "Inter", AwayTeamName: "Milan",
		},
		{
			FixtureID: "fix-ambig", CompetitionName: "Ligue 1", KickoffAtUTC: kickoff,
			HomeTeamName: "Lyon", AwayTeamName: "Nice",
		},
	}

	relaySnap := oddsrelay.DayOddsSnapshot{
		Provider: "oddsrelay",
		Events: []oddsrelay.EventOdds{
			{
				EventID: "sr-1", HomeTeam: "Arsenal", AwayTeam: "Chelsea",
				CommenceTime: kickoff, BookmakerKey: "sportybet_ng", BookmakerName: "SportyBet NG",
				LastUpdate: now.Add(-10 * time.Minute), LastRead: now,
				Markets: []oddsrelay.MarketOdds{
					{
						Key: "team_total_home", LastUpdate: now.Add(-10 * time.Minute),
						Outcomes: []oddsrelay.OutcomeOdds{
							{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.25},
							{Side: "over", Point: pt(3.5), Unit: "goals", Price: 3.60},
						},
					},
				},
			},
		},
	}

	feedsCol := oddfeeds.DayCollection{
		UnitsUsed:    4,
		RequestsSent: 4,
		OddsSeen: map[int64]oddfeeds.OddsSeenRecord{
			1: {ID: 1, Open: "2026-12-17T10:00:00", Seen: "2026-12-17T11:55:00", Closed: ""},
		},
		Snapshot: oddsrelay.DayOddsSnapshot{
			Provider: "oddfeeds",
			Events: []oddsrelay.EventOdds{
				{
					EventID: "of-1", HomeTeam: "Arsenal", AwayTeam: "Chelsea",
					CommenceTime: kickoff, BookmakerKey: "oddfeeds_7_1xbet", BookmakerName: "1xBet",
					LastUpdate: now.Add(-5 * time.Minute), LastRead: now,
					Markets: []oddsrelay.MarketOdds{
						{
							Key: "team_total_home", LastUpdate: now.Add(-5 * time.Minute),
							Outcomes: []oddsrelay.OutcomeOdds{
								{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.28},
								{Side: "under", Point: pt(4.5), Unit: "goals", Price: 1.08},
							},
						},
					},
				},
				{
					EventID: "of-2", HomeTeam: "Atl. Madrid", AwayTeam: "Sevilla FC",
					CommenceTime: kickoff, BookmakerKey: "oddfeeds_9_vbet", BookmakerName: "VBet",
					LastUpdate: now.Add(-2 * time.Minute), LastRead: now,
					Markets: []oddsrelay.MarketOdds{
						{
							Key: "team_total_away", LastUpdate: now.Add(-2 * time.Minute),
							Outcomes: []oddsrelay.OutcomeOdds{
								{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.22},
							},
						},
					},
				},
				// Swapped home/away -> REJECTED_CONFLICT
				{
					EventID: "of-3", HomeTeam: "Milan", AwayTeam: "Inter",
					CommenceTime: kickoff, BookmakerKey: "oddfeeds_7_1xbet", BookmakerName: "1xBet",
				},
				// Two distinct event IDs for Lyon vs Nice -> AMBIGUOUS
				{
					EventID: "of-4a", HomeTeam: "Lyon", AwayTeam: "Nice",
					CommenceTime: kickoff, BookmakerKey: "oddfeeds_7_1xbet", BookmakerName: "1xBet",
				},
				{
					EventID: "of-4b", HomeTeam: "Lyon", AwayTeam: "Nice",
					CommenceTime: kickoff.Add(10 * time.Minute), BookmakerKey: "oddfeeds_7_1xbet", BookmakerName: "1xBet",
				},
			},
		},
	}

	report := BuildReport(targets, now, now.Add(24*time.Hour), now, relaySnap, nil, feedsCol, nil)
	if report.Coverage.OddsRelayFound != 1 || report.Coverage.OddFeedsFound != 2 {
		t.Fatalf("unexpected coverage counts: %+v", report.Coverage)
	}
	if report.Coverage.OddFeedsRejected != 1 || report.Coverage.OddFeedsAmbiguous != 1 {
		t.Fatalf("expected 1 rejected and 1 ambiguous for OddFeeds, got %+v", report.Coverage)
	}

	// Verify overround-removed implied prob is computed ONLY when both Over & Under exist (SportyBet NG),
	// and omitted when only Under exists (1xBet).
	var foundSportyOverround, found1xBetNoOverround bool
	for _, d := range report.OddsDistributions {
		if d.BookmakerKey == "sportybet_ng" && d.SelectionKey == "HOME_UNDER_3_5" {
			if d.AvgOverroundRemovedPct == nil || d.OverroundPairedCount != 1 {
				t.Fatalf("expected overround-removed implied prob for complete pair on SportyBet NG")
			}
			foundSportyOverround = true
		}
		if d.BookmakerKey == "oddfeeds_7_1xbet" && d.SelectionKey == "HOME_UNDER_3_5" {
			if d.AvgOverroundRemovedPct != nil {
				t.Fatalf("expected nil overround-removed implied prob when opposite outcome is missing")
			}
			found1xBetNoOverround = true
		}
	}
	if !foundSportyOverround || !found1xBetNoOverround {
		t.Fatalf("missing expected distribution rows: sporty=%v 1xbet=%v", foundSportyOverround, found1xBetNoOverround)
	}
}

func TestIdentityPreservesSquadCategories(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(2 * time.Hour)

	targets := []TargetFixture{
		{FixtureID: "fix-senior", KickoffAtUTC: kickoff, HomeTeamName: "Arsenal", AwayTeamName: "Chelsea"},
		{FixtureID: "fix-bteam", KickoffAtUTC: kickoff, HomeTeamName: "Barcelona", AwayTeamName: "Real Madrid"},
	}
	feedsCol := oddfeeds.DayCollection{
		Snapshot: oddsrelay.DayOddsSnapshot{
			Provider: "oddfeeds",
			Events: []oddsrelay.EventOdds{
				{EventID: "u21", HomeTeam: "Arsenal U21", AwayTeam: "Chelsea U21", CommenceTime: kickoff, BookmakerKey: "oddfeeds_7_1xbet", BookmakerName: "1xBet"},
				{EventID: "bteam", HomeTeam: "Barcelona B", AwayTeam: "Real Madrid B", CommenceTime: kickoff, BookmakerKey: "oddfeeds_7_1xbet", BookmakerName: "1xBet"},
				{EventID: "women", HomeTeam: "Arsenal Women", AwayTeam: "Chelsea Women", CommenceTime: kickoff, BookmakerKey: "oddfeeds_7_1xbet", BookmakerName: "1xBet"},
			},
		},
	}

	report := BuildReport(targets, now, now.Add(24*time.Hour), now, oddsrelay.DayOddsSnapshot{}, nil, feedsCol, nil)
	if report.Coverage.OddFeedsFound != 0 {
		t.Fatalf("expected 0 matches when only U21/B/Women events exist, got %d", report.Coverage.OddFeedsFound)
	}
}
