package app

import (
	"context"
	"testing"
	"time"
)

func strPtr(s string) *string { return &s }

func TestClassifyFixtureStandingScope(t *testing.T) {
	cases := []struct {
		name         string
		comp         Competition
		round        *string
		wantEligible bool
		wantScope    string
		wantGroupKey string
		wantGroup    string
	}{
		{
			name:         "domestic league with regular round",
			comp:         Competition{Name: "Premier League", Type: "LEAGUE"},
			round:        strPtr("Regular Season - 16"),
			wantEligible: true,
			wantScope:    standingScopeLeague,
		},
		{
			name:         "domestic league without round",
			comp:         Competition{Name: "La Liga", Type: "LEAGUE"},
			round:        nil,
			wantEligible: true,
			wantScope:    standingScopeLeague,
		},
		{
			name:         "league relegation playoff is excluded",
			comp:         Competition{Name: "Bundesliga", Type: "LEAGUE"},
			round:        strPtr("Relegation Play-offs"),
			wantEligible: false,
		},
		{
			name:         "champions league group stage named group",
			comp:         Competition{Name: "UEFA Champions League", Type: "CUP"},
			round:        strPtr("Group A - Matchday 3"),
			wantEligible: true,
			wantScope:    standingScopeGroup,
			wantGroupKey: "group a",
			wantGroup:    "Group A",
		},
		{
			name:         "champions league group stage generic round",
			comp:         Competition{Name: "UEFA Champions League", Type: "CUP"},
			round:        strPtr("Group Stage - 4"),
			wantEligible: true,
			wantScope:    standingScopeGroup,
		},
		{
			name:         "champions league league phase from round",
			comp:         Competition{Name: "UEFA Champions League", Type: "CUP"},
			round:        strPtr("League Phase - 5"),
			wantEligible: true,
			wantScope:    standingScopeLeaguePhase,
		},
		{
			name:         "champions league league phase from competition name",
			comp:         Competition{Name: "AFC Champions League - League phase", Type: "CUP"},
			round:        strPtr("Round 3"),
			wantEligible: true,
			wantScope:    standingScopeLeaguePhase,
		},
		{
			name:         "champions league knockout play-offs hidden",
			comp:         Competition{Name: "UEFA Champions League", Type: "CUP"},
			round:        strPtr("Knockout Round Play-offs"),
			wantEligible: false,
		},
		{
			name:         "champions league round of 16 hidden",
			comp:         Competition{Name: "UEFA Champions League", Type: "CUP"},
			round:        strPtr("Round of 16"),
			wantEligible: false,
		},
		{
			name:         "champions league quarter-finals hidden",
			comp:         Competition{Name: "UEFA Champions League", Type: "CUP"},
			round:        strPtr("Quarter-finals"),
			wantEligible: false,
		},
		{
			name:         "champions league final hidden",
			comp:         Competition{Name: "UEFA Champions League", Type: "CUP"},
			round:        strPtr("Final"),
			wantEligible: false,
		},
		{
			name:         "domestic cup knockout nil round hidden",
			comp:         Competition{Name: "FA Cup", Type: "CUP"},
			round:        nil,
			wantEligible: false,
		},
		{
			name:         "domestic cup 3rd round hidden",
			comp:         Competition{Name: "FA Cup", Type: "CUP"},
			round:        strPtr("3rd Round"),
			wantEligible: false,
		},
		{
			name:         "cup group stage shown",
			comp:         Competition{Name: "EFL Trophy", Type: "CUP"},
			round:        strPtr("Group B - Matchday 2"),
			wantEligible: true,
			wantScope:    standingScopeGroup,
			wantGroupKey: "group b",
			wantGroup:    "Group B",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			eligible, scope, groupKey, groupDisplay := classifyFixtureStandingScope(tc.comp, tc.round)
			if eligible != tc.wantEligible || scope != tc.wantScope || groupKey != tc.wantGroupKey || groupDisplay != tc.wantGroup {
				t.Fatalf("got (%v, %q, %q, %q), want (%v, %q, %q, %q)",
					eligible, scope, groupKey, groupDisplay,
					tc.wantEligible, tc.wantScope, tc.wantGroupKey, tc.wantGroup)
			}
		})
	}
}

func TestSeasonMatches(t *testing.T) {
	if !seasonMatches("2026", "2026") {
		t.Fatal("exact season should match")
	}
	if !seasonMatches("2026/27", "2026") {
		t.Fatal("2026/27 should match 2026")
	}
	if !seasonMatches("2026", "") {
		t.Fatal("legacy empty standing season should match")
	}
	if seasonMatches("2026", "2025") {
		t.Fatal("2026 must not match 2025")
	}
}

func TestOrdinalPositionAndLabel(t *testing.T) {
	if got := standingLabel(1, standingScopeLeague, ""); got != "1st in league standings" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(2, standingScopeLeague, ""); got != "2nd in league standings" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(3, standingScopeLeaguePhase, ""); got != "3rd in league phase standings" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(11, standingScopeLeague, ""); got != "11th in league standings" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(12, standingScopeGroup, "Group A"); got != "12th in Group A standings" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(21, standingScopeLeague, ""); got != "21st in league standings" {
		t.Fatalf("got %q", got)
	}
}

func TestServingDatabaseFixtureStandingsResolution(t *testing.T) {
	pool := servingDatabasePool(t)
	store := NewPostgresProductStore(pool)
	ctx := context.Background()

	seedFixture := func(compID, homeID, awayID, seasonID string, kickoff time.Time, status, round string) string {
		var fixtureID string
		err := pool.QueryRow(ctx, `INSERT INTO football.matches(competition_id, season_id) VALUES($1,$2) RETURNING id::text`,
			compID, seasonID).Scan(&fixtureID)
		if err != nil {
			t.Fatal(err)
		}
		var homeScore, awayScore any
		if status == "FINISHED" {
			homeScore, awayScore = 1, 0
		}
		mustExec(t, pool, `INSERT INTO football.product_fixtures(
			fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
			status, home_score, away_score, round_name, forecast_availability, updated_at, identity_status
		) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,'NOT_ENOUGH_HISTORY',now(),'VERIFIED')`,
			fixtureID, compID, homeID, awayID, kickoff, status, homeScore, awayScore, round)
		return fixtureID
	}

	insertStanding := func(compID, teamID string, pos int, provider, stage, groupName, seasonLabel string, updatedAt time.Time) {
		mustExec(t, pool, `INSERT INTO football.product_standings(
			competition_id, team_id, position, played, won, drawn, lost,
			goals_for, goals_against, goal_difference, points,
			source_provider_code, updated_at, stage, group_name, season_label
		) VALUES ($1,$2,$3,5,3,1,1,10,5,5,10,$4,$5,$6,$7,$8)`,
			compID, teamID, pos, provider, updatedAt, stage, groupName, seasonLabel)
	}

	baseDay := time.Date(2026, 11, 20, 15, 0, 0, 0, time.UTC)

	// 1. Ordinary domestic league fixture with two different positions (including postponed).
	leagueComp, leagueHome, leagueAway, leagueSeason := seedServingFixtureIdentities(t, pool, "Premier League Test")
	mustExec(t, pool, `UPDATE football.product_competitions SET competition_type = 'LEAGUE', season_label = '2026' WHERE competition_id = $1`, leagueComp)
	insertStanding(leagueComp, leagueHome, 2, "api_football", "", "", "2026", baseDay.Add(-2*time.Hour))
	insertStanding(leagueComp, leagueAway, 7, "api_football", "", "", "2026", baseDay.Add(-2*time.Hour))
	leagueFix := seedFixture(leagueComp, leagueHome, leagueAway, leagueSeason, baseDay, "POSTPONED", "Regular Season - 12")

	// 2. Group stage fixture with two groups: teams in Group A show Group A positions;
	//    cross-group or mismatched group shows nothing.
	cupComp, cupHome, cupAway, cupSeason := seedServingFixtureIdentities(t, pool, "Champions Cup Test")
	var cupOther string
	if err := pool.QueryRow(ctx, `INSERT INTO football.teams DEFAULT VALUES RETURNING id::text`).Scan(&cupOther); err != nil {
		t.Fatal(err)
	}
	mustExec(t, pool, `INSERT INTO football.product_teams(team_id,name,updated_at) VALUES($1,'Other Club',now())`, cupOther)
	insertStanding(cupComp, cupHome, 1, "api_football", "GROUP", "group a", "2026", baseDay.Add(-2*time.Hour))
	insertStanding(cupComp, cupAway, 3, "api_football", "GROUP", "group a", "2026", baseDay.Add(-2*time.Hour))
	insertStanding(cupComp, cupOther, 1, "api_football", "GROUP", "group b", "2026", baseDay.Add(-2*time.Hour))
	groupFix := seedFixture(cupComp, cupHome, cupAway, cupSeason, baseDay.Add(time.Minute), "SCHEDULED", "Group A - Matchday 4")
	knockoutFix := seedFixture(cupComp, cupHome, cupAway, cupSeason, baseDay.Add(2*time.Minute), "SCHEDULED", "Quarter-finals")
	groupMismatchFix := seedFixture(cupComp, cupHome, cupOther, cupSeason, baseDay.Add(3*time.Minute), "SCHEDULED", "Group Stage")

	// 3. Champions League league phase fixture.
	clComp, clHome, clAway, clSeason := seedServingFixtureIdentities(t, pool, "Champions League Test")
	insertStanding(clComp, clHome, 4, "api_football", "LEAGUE_PHASE", "", "2026", baseDay.Add(-2*time.Hour))
	insertStanding(clComp, clAway, 19, "api_football", "LEAGUE_PHASE", "", "2026", baseDay.Add(-2*time.Hour))
	clLeaguePhaseFix := seedFixture(clComp, clHome, clAway, clSeason, baseDay.Add(4*time.Minute), "SCHEDULED", "League Phase - 5")

	// 4. Calculated standings (matchforge_results) must NEVER be shown.
	calcComp, calcHome, calcAway, calcSeason := seedServingFixtureIdentities(t, pool, "Calculated League Test")
	mustExec(t, pool, `UPDATE football.product_competitions SET competition_type = 'LEAGUE' WHERE competition_id = $1`, calcComp)
	insertStanding(calcComp, calcHome, 1, calculatedStandingsProvider, "", "", "2026", baseDay.Add(-2*time.Hour))
	insertStanding(calcComp, calcAway, 2, calculatedStandingsProvider, "", "", "2026", baseDay.Add(-2*time.Hour))
	calcFix := seedFixture(calcComp, calcHome, calcAway, calcSeason, baseDay.Add(5*time.Minute), "SCHEDULED", "Round 3")

	// 5. Historical finished fixture: post-kickoff standings must NOT be shown as historical.
	histComp, histHome, histAway, histSeason := seedServingFixtureIdentities(t, pool, "Historical League Test")
	mustExec(t, pool, `UPDATE football.product_competitions SET competition_type = 'LEAGUE' WHERE competition_id = $1`, histComp)
	insertStanding(histComp, histHome, 1, "api_football", "", "", "2026", baseDay.Add(2*time.Hour))
	insertStanding(histComp, histAway, 4, "api_football", "", "", "2026", baseDay.Add(2*time.Hour))
	histFix := seedFixture(histComp, histHome, histAway, histSeason, baseDay.Add(6*time.Minute), "FINISHED", "Round 1")

	// 6. Season mismatch must hide positions.
	seasonComp, seasonHome, seasonAway, seasonID := seedServingFixtureIdentities(t, pool, "Season Mismatch League")
	mustExec(t, pool, `UPDATE football.product_competitions SET competition_type = 'LEAGUE', season_label = '2026' WHERE competition_id = $1`, seasonComp)
	insertStanding(seasonComp, seasonHome, 1, "api_football", "", "", "2025", baseDay.Add(-2*time.Hour))
	insertStanding(seasonComp, seasonAway, 2, "api_football", "", "", "2025", baseDay.Add(-2*time.Hour))
	seasonFix := seedFixture(seasonComp, seasonHome, seasonAway, seasonID, baseDay.Add(7*time.Minute), "SCHEDULED", "Round 1")

	groups, err := store.Fixtures(ctx, FixtureFilters{
		Start: baseDay.Add(-time.Hour),
		End:   baseDay.Add(time.Hour),
	})
	if err != nil {
		t.Fatalf("Fixtures failed: %v", err)
	}
	byID := map[string]Fixture{}
	for _, g := range groups {
		for _, f := range g.Fixtures {
			byID[f.ID] = f
		}
	}

	if got := byID[leagueFix]; got.Home.Standing == nil || got.Home.Standing.Position != 2 || got.Home.Standing.Label != "2nd in league standings" ||
		got.Away.Standing == nil || got.Away.Standing.Position != 7 || got.Away.Standing.Label != "7th in league standings" {
		t.Fatalf("league fixture standings = home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[groupFix]; got.Home.Standing == nil || got.Home.Standing.Position != 1 || got.Home.Standing.Label != "1st in Group A standings" ||
		got.Away.Standing == nil || got.Away.Standing.Position != 3 || got.Away.Standing.Group != "Group A" {
		t.Fatalf("group fixture standings = home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[knockoutFix]; got.Home.Standing != nil || got.Away.Standing != nil {
		t.Fatalf("knockout fixture must hide standings, got home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[groupMismatchFix]; got.Home.Standing != nil || got.Away.Standing != nil {
		t.Fatalf("cross-group fixture must hide standings, got home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[clLeaguePhaseFix]; got.Home.Standing == nil || got.Home.Standing.Position != 4 || got.Home.Standing.Label != "4th in league phase standings" ||
		got.Away.Standing == nil || got.Away.Standing.Position != 19 {
		t.Fatalf("CL league phase fixture standings = home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[calcFix]; got.Home.Standing != nil || got.Away.Standing != nil {
		t.Fatalf("calculated standings must be hidden, got home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[histFix]; got.Home.Standing != nil || got.Away.Standing != nil {
		t.Fatalf("post-kickoff standings must not appear on historical fixture, got home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[seasonFix]; got.Home.Standing != nil || got.Away.Standing != nil {
		t.Fatalf("season mismatch must hide standings, got home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}

	// Verify LiveFixture also attaches standings.
	live, err := store.LiveFixture(ctx, leagueFix)
	if err != nil {
		t.Fatalf("LiveFixture failed: %v", err)
	}
	if live.Home.Standing == nil || live.Home.Standing.Position != 2 || live.Away.Standing == nil || live.Away.Standing.Position != 7 {
		t.Fatalf("LiveFixture standings = home:%+v away:%+v", live.Home.Standing, live.Away.Standing)
	}
}
