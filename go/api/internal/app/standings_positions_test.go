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
			name:         "unknown competition type without knockout round",
			comp:         Competition{Name: "GFA League", Type: "UNKNOWN"},
			round:        nil,
			wantEligible: true,
			wantScope:    standingScopeLeague,
		},
		{
			name:         "unknown competition type knockout round hidden",
			comp:         Competition{Name: "Super Cup", Type: "UNKNOWN"},
			round:        strPtr("Final"),
			wantEligible: false,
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
	if got := standingLabel(1, standingScopeLeague, "", false); got != "1st in league standings" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(2, standingScopeLeague, "", true); got != "2nd in league standings at kickoff" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(3, standingScopeLeaguePhase, "", false); got != "3rd in league phase standings" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(11, standingScopeLeague, "", true); got != "11th in league standings at kickoff" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(12, standingScopeGroup, "Group A", false); got != "12th in Group A standings" {
		t.Fatalf("got %q", got)
	}
	if got := standingLabel(21, standingScopeGroup, "Group B", true); got != "21st in Group B standings at kickoff" {
		t.Fatalf("got %q", got)
	}
}

func TestSeasonMatchesStrict(t *testing.T) {
	if !seasonMatchesStrict("2026", "2026") {
		t.Fatal("exact season should match")
	}
	if !seasonMatchesStrict("2026/27", "2026") {
		t.Fatal("2026/27 should match 2026")
	}
	if seasonMatchesStrict("2026", "") || seasonMatchesStrict("", "2026") {
		t.Fatal("empty season must not match in strict mode")
	}
}

func TestStageMatchesScope(t *testing.T) {
	if !stageMatchesScope(standingScopeLeague, "", "") || !stageMatchesScope(standingScopeLeague, "LEAGUE", "") {
		t.Fatal("league scope should accept empty or LEAGUE stage")
	}
	if stageMatchesScope(standingScopeLeague, "LEAGUE_PHASE", "") {
		t.Fatal("league scope must reject LEAGUE_PHASE")
	}
	if !stageMatchesScope(standingScopeLeaguePhase, "LEAGUE_PHASE", "") {
		t.Fatal("league phase scope should accept LEAGUE_PHASE")
	}
	if stageMatchesScope(standingScopeLeaguePhase, "", "") {
		t.Fatal("league phase scope must reject empty stage")
	}
	if !stageMatchesScope(standingScopeGroup, "GROUP", "group a") || !stageMatchesScope(standingScopeGroup, "", "group a") {
		t.Fatal("group scope should accept GROUP stage or non-empty groupKey")
	}
}

func TestStandingSnapshotEligible(t *testing.T) {
	now := time.Date(2026, 12, 16, 18, 0, 0, 0, time.UTC)
	kickoffPast := now.Add(-48 * time.Hour)
	kickoffFuture := now.Add(48 * time.Hour)

	// Historical finished fixture: strictly pre-kickoff within 14d is eligible; post-kickoff is rejected.
	fin := Fixture{KickoffAt: kickoffPast, Status: "FINISHED"}
	if !standingSnapshotEligible(fin, kickoffPast.Add(-time.Hour), now) {
		t.Fatal("pre-kickoff snapshot should be eligible for finished fixture")
	}
	if standingSnapshotEligible(fin, kickoffPast, now) {
		t.Fatal("snapshot at exact kickoff must be rejected")
	}
	if standingSnapshotEligible(fin, kickoffPast.Add(time.Minute), now) {
		t.Fatal("post-kickoff snapshot must be rejected for finished fixture")
	}
	if standingSnapshotEligible(fin, kickoffPast.Add(-15*24*time.Hour), now) {
		t.Fatal("stale >14d snapshot must be rejected")
	}

	// Live fixture: post-kickoff snapshot must be rejected.
	live := Fixture{KickoffAt: now.Add(-30 * time.Minute), Status: "LIVE"}
	if !standingSnapshotEligible(live, now.Add(-2*time.Hour), now) {
		t.Fatal("pre-kickoff snapshot should be eligible for live fixture")
	}
	if standingSnapshotEligible(live, now.Add(-10*time.Minute), now) {
		t.Fatal("post-kickoff snapshot must be rejected for live fixture")
	}

	// Upcoming scheduled fixture: fresh relative to now is eligible; >14d old is rejected.
	sched := Fixture{KickoffAt: kickoffFuture, Status: "SCHEDULED"}
	if !standingSnapshotEligible(sched, now.Add(-2*time.Hour), now) {
		t.Fatal("fresh snapshot should be eligible for upcoming fixture")
	}
	if standingSnapshotEligible(sched, now.Add(-15*24*time.Hour), now) {
		t.Fatal("stale >14d snapshot must be rejected for upcoming fixture")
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

func TestServingDatabaseHistoricalStandingsSnapshots(t *testing.T) {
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
			homeScore, awayScore = 2, 1
		}
		mustExec(t, pool, `INSERT INTO football.product_fixtures(
			fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
			status, home_score, away_score, round_name, forecast_availability, updated_at, identity_status
		) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,'NOT_ENOUGH_HISTORY',now(),'VERIFIED')`,
			fixtureID, compID, homeID, awayID, kickoff, status, homeScore, awayScore, round)
		return fixtureID
	}

	insertSnapshot := func(compID, season, stage, groupName, provider, sourceKind, validationStatus string, capturedAt time.Time, entries map[string]int) {
		var snapID string
		digest := "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
		err := pool.QueryRow(ctx, `INSERT INTO football.product_standings_snapshots(
			competition_id, season_label, stage, group_name, source_provider_code,
			source_kind, captured_at, validation_status, team_count, content_sha256
		) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) RETURNING snapshot_id::text`,
			compID, season, stage, groupName, provider, sourceKind, capturedAt, validationStatus, len(entries), digest).Scan(&snapID)
		if err != nil {
			t.Fatal(err)
		}
		for teamID, pos := range entries {
			mustExec(t, pool, `INSERT INTO football.product_standings_snapshot_entries(
				snapshot_id, team_id, position, played, won, drawn, lost,
				goals_for, goals_against, goal_difference, points
			) VALUES ($1,$2,$3,5,3,1,1,10,5,5,10)`, snapID, teamID, pos)
		}
	}

	now := time.Now().UTC().Truncate(time.Second)
	day := now.Add(-24 * time.Hour)

	// 1. Historical finished fixtures on the same matchday with two different kickoff times:
	//    early kickoff sees snapshot 1; later kickoff sees snapshot 2; post-kickoff snapshot 3 is ignored.
	leagueComp, homeA, awayB, leagueSeason := seedServingFixtureIdentities(t, pool, "Snapshot League Test")
	mustExec(t, pool, `UPDATE football.product_competitions SET competition_type = 'LEAGUE', season_label = '2026' WHERE competition_id = $1`, leagueComp)
	var teamC string
	if err := pool.QueryRow(ctx, `INSERT INTO football.teams DEFAULT VALUES RETURNING id::text`).Scan(&teamC); err != nil {
		t.Fatal(err)
	}
	mustExec(t, pool, `INSERT INTO football.product_teams(team_id,name,updated_at) VALUES($1,'Team C',now())`, teamC)

	// Canonical merge: mergedAlias -> homeA
	var mergedAlias string
	if err := pool.QueryRow(ctx, `INSERT INTO football.teams DEFAULT VALUES RETURNING id::text`).Scan(&mergedAlias); err != nil {
		t.Fatal(err)
	}
	mustExec(t, pool, `INSERT INTO football.product_teams(team_id,name,updated_at) VALUES($1,'Alias A',now())`, mergedAlias)
	mustExec(t, pool, `INSERT INTO football.product_team_merge_decisions(
		disposition, survivor_team_id, absorbed_team_id, evidence, evidence_sha256, approval_reference
	) VALUES ('MERGED', $1, $2, '{"contract":"ProductTeamMergeV1","gate":{"passed":true},"thresholds":{}}', repeat('a', 64), 'test-merge')`, homeA, mergedAlias)

	earlyKickoff := day.Add(12 * time.Hour)
	lateKickoff := day.Add(17 * time.Hour)
	// Snapshot 1 before early kickoff (uses mergedAlias for homeA)
	insertSnapshot(leagueComp, "2026", "", "", "api_football", "PROVIDER_OBSERVED", "COMPLETE",
		earlyKickoff.Add(-2*time.Hour), map[string]int{mergedAlias: 4, awayB: 9, teamC: 1})
	// Snapshot 2 between early and late kickoff
	insertSnapshot(leagueComp, "2026", "", "", "api_football", "PROVIDER_OBSERVED", "COMPLETE",
		earlyKickoff.Add(3*time.Hour), map[string]int{homeA: 2, awayB: 6, teamC: 3})
	// Snapshot 3 post-late-kickoff (today's standings) must NOT leak into either historical fixture
	insertSnapshot(leagueComp, "2026", "", "", "api_football", "PROVIDER_OBSERVED", "COMPLETE",
		lateKickoff.Add(3*time.Hour), map[string]int{homeA: 1, awayB: 18, teamC: 5})

	earlyFix := seedFixture(leagueComp, homeA, awayB, leagueSeason, earlyKickoff, "FINISHED", "Regular Season - 10")
	lateFix := seedFixture(leagueComp, homeA, teamC, leagueSeason, lateKickoff, "FINISHED", "Regular Season - 10")

	// Live fixture: retains pre-kickoff snapshot, ignores post-kickoff snapshot
	liveKickoff := now.Add(-30 * time.Minute)
	insertSnapshot(leagueComp, "2026", "", "", "api_football", "PROVIDER_OBSERVED", "COMPLETE",
		liveKickoff.Add(-time.Hour), map[string]int{homeA: 5, awayB: 8})
	insertSnapshot(leagueComp, "2026", "", "", "api_football", "PROVIDER_OBSERVED", "COMPLETE",
		liveKickoff.Add(10*time.Minute), map[string]int{homeA: 1, awayB: 12})
	liveFix := seedFixture(leagueComp, homeA, awayB, leagueSeason, liveKickoff, "LIVE", "Regular Season - 11")

	// 2. Reconstructed and incomplete snapshots must NEVER be shown.
	reconComp, reconHome, reconAway, reconSeason := seedServingFixtureIdentities(t, pool, "Reconstructed Only League")
	mustExec(t, pool, `UPDATE football.product_competitions SET competition_type = 'LEAGUE', season_label = '2026' WHERE competition_id = $1`, reconComp)
	insertSnapshot(reconComp, "2026", "", "", "matchforge_results", "RECONSTRUCTED", "COMPLETE",
		day.Add(-2*time.Hour), map[string]int{reconHome: 1, reconAway: 2})
	insertSnapshot(reconComp, "2026", "", "", "api_football", "PROVIDER_OBSERVED", "INCOMPLETE",
		day.Add(-time.Hour), map[string]int{reconHome: 3, reconAway: 4})
	reconFix := seedFixture(reconComp, reconHome, reconAway, reconSeason, day, "FINISHED", "Round 5")

	// 3. Stale snapshot (>14 days before kickoff) must be hidden.
	staleComp, staleHome, staleAway, staleSeason := seedServingFixtureIdentities(t, pool, "Stale Snapshot League")
	mustExec(t, pool, `UPDATE football.product_competitions SET competition_type = 'LEAGUE', season_label = '2026' WHERE competition_id = $1`, staleComp)
	insertSnapshot(staleComp, "2026", "", "", "api_football", "PROVIDER_OBSERVED", "COMPLETE",
		day.Add(-15*24*time.Hour), map[string]int{staleHome: 1, staleAway: 2})
	staleFix := seedFixture(staleComp, staleHome, staleAway, staleSeason, day, "FINISHED", "Round 5")

	// 4. Provider disagreement at identical captured_at hides contested position.
	disagreeComp, disHome, disAway, disSeason := seedServingFixtureIdentities(t, pool, "Disagree League")
	mustExec(t, pool, `UPDATE football.product_competitions SET competition_type = 'LEAGUE', season_label = '2026' WHERE competition_id = $1`, disagreeComp)
	sameTime := day.Add(-time.Hour)
	insertSnapshot(disagreeComp, "2026", "", "", "api_football", "PROVIDER_OBSERVED", "COMPLETE",
		sameTime, map[string]int{disHome: 2, disAway: 5})
	insertSnapshot(disagreeComp, "2026", "", "", "football_data_org", "PROVIDER_OBSERVED", "COMPLETE",
		sameTime, map[string]int{disHome: 3, disAway: 5})
	disagreeFix := seedFixture(disagreeComp, disHome, disAway, disSeason, day, "FINISHED", "Round 5")

	// 5. Multi-group generic "Group Stage" resolution from historical snapshots.
	cupComp, cupHome, cupAway, cupSeason := seedServingFixtureIdentities(t, pool, "Snapshot Cup")
	insertSnapshot(cupComp, "2026", "GROUP", "group b", "api_football", "PROVIDER_OBSERVED", "COMPLETE",
		day.Add(-time.Hour), map[string]int{cupHome: 2, cupAway: 4})
	cupFix := seedFixture(cupComp, cupHome, cupAway, cupSeason, day, "FINISHED", "Group Stage - 3")

	// 6. Prior-season snapshot in product_standings_snapshots must not block current-season fallback in product_standings.
	crossComp, crossHome, crossAway, crossSeason := seedServingFixtureIdentities(t, pool, "Cross Season Fallback League")
	mustExec(t, pool, `UPDATE football.product_competitions SET competition_type = 'LEAGUE', season_label = '2026' WHERE competition_id = $1`, crossComp)
	insertSnapshot(crossComp, "2024", "", "", "api_football", "PROVIDER_OBSERVED", "COMPLETE",
		day.Add(-3*time.Hour), map[string]int{crossHome: 10, crossAway: 11})
	mustExec(t, pool, `
		INSERT INTO football.product_standings (
			competition_id, team_id, position, played, won, drawn, lost,
			goals_for, goals_against, goal_difference, points,
			source_provider_code, updated_at, stage, group_name, season_label
		) VALUES
			($1, $2, 3, 10, 6, 2, 2, 18, 9, 9, 20, 'football_data_org', $4, '', '', '2026'),
			($1, $3, 7, 10, 4, 3, 3, 14, 12, 2, 15, 'football_data_org', $4, '', '', '2026')
	`, crossComp, crossHome, crossAway, now.Add(-time.Hour))
	crossFix := seedFixture(crossComp, crossHome, crossAway, crossSeason, now.Add(24*time.Hour), "SCHEDULED", "Round 11")

	groups, err := store.Fixtures(ctx, FixtureFilters{
		Start: day.Add(-2 * time.Hour),
		End:   now.Add(48 * time.Hour),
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

	if got := byID[crossFix]; got.Home.Standing == nil || got.Home.Standing.Position != 3 ||
		got.Away.Standing == nil || got.Away.Standing.Position != 7 {
		t.Fatalf("crossFix standings = home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}

	if got := byID[earlyFix]; got.Home.Standing == nil || got.Home.Standing.Position != 4 ||
		got.Home.Standing.Label != "4th in league standings at kickoff" ||
		got.Away.Standing == nil || got.Away.Standing.Position != 9 {
		t.Fatalf("earlyFix standings = home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[lateFix]; got.Home.Standing == nil || got.Home.Standing.Position != 2 ||
		got.Away.Standing == nil || got.Away.Standing.Position != 3 {
		t.Fatalf("lateFix standings = home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[liveFix]; got.Home.Standing == nil || got.Home.Standing.Position != 5 ||
		got.Home.Standing.Label != "5th in league standings at kickoff" ||
		got.Away.Standing == nil || got.Away.Standing.Position != 8 {
		t.Fatalf("liveFix standings = home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[reconFix]; got.Home.Standing != nil || got.Away.Standing != nil {
		t.Fatalf("reconstructed/incomplete must be hidden, got home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[staleFix]; got.Home.Standing != nil || got.Away.Standing != nil {
		t.Fatalf("stale >14d snapshot must be hidden, got home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[disagreeFix]; got.Home.Standing != nil || got.Away.Standing == nil || got.Away.Standing.Position != 5 {
		t.Fatalf("disagreed home must be hidden while agreed away=5, got home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
	if got := byID[cupFix]; got.Home.Standing == nil || got.Home.Standing.Position != 2 ||
		got.Home.Standing.Group != "Group B" || got.Home.Standing.Label != "2nd in Group B standings at kickoff" {
		t.Fatalf("cupFix standings = home:%+v away:%+v", got.Home.Standing, got.Away.Standing)
	}
}

func TestResolveLeaguePhaseAndSplitGroupSnapshots(t *testing.T) {
	now := time.Now().UTC()
	fix := Fixture{
		ID:        "fix-1",
		Status:    "SCHEDULED",
		KickoffAt: now.Add(2 * time.Hour),
		Home:      Team{ID: "h1", Name: "East A"},
		Away:      Team{ID: "a1", Name: "East B"},
	}
	eastSnap := newStandingSnapshot("s1", "c1", "2026", "LEAGUE_PHASE", "east", now.Add(-time.Hour))
	eastSnap.addEntry("h1", 2)
	eastSnap.addEntry("a1", 5)
	westSnap := newStandingSnapshot("s2", "c1", "2026", "LEAGUE_PHASE", "west", now.Add(-time.Hour))
	westSnap.addEntry("other1", 1)
	westSnap.addEntry("other2", 2)
	snaps := []*standingSnapshot{eastSnap, westSnap}

	if !hasEligibleSnapshot(snaps, standingScopeLeaguePhase, "", "2026", fix, now) {
		t.Fatalf("expected LEAGUE_PHASE with east/west groups to be eligible")
	}
	_, homePos, awayPos := resolveFromSnapshots(snaps, standingScopeLeaguePhase, "", "2026", fix, now)
	if homePos != 2 || awayPos != 5 {
		t.Fatalf("got (%d, %d), want (2, 5)", homePos, awayPos)
	}

	// Split league (e.g. FAW Championship Cymru North / Cymru South)
	northSnap := newStandingSnapshot("s3", "c2", "2026", "GROUP", "cymru north", now.Add(-time.Hour))
	northSnap.addEntry("h1", 1)
	northSnap.addEntry("a1", 4)
	southSnap := newStandingSnapshot("s4", "c2", "2026", "GROUP", "cymru south", now.Add(-time.Hour))
	southSnap.addEntry("other1", 1)
	southSnap.addEntry("other2", 2)
	splitSnaps := []*standingSnapshot{northSnap, southSnap}
	if !hasEligibleSnapshot(splitSnaps, standingScopeLeague, "", "2026", fix, now) {
		t.Fatalf("expected split-group LEAGUE snapshots to be eligible")
	}
	_, sh, sa := resolveFromSnapshots(splitSnaps, standingScopeLeague, "", "2026", fix, now)
	if sh != 1 || sa != 4 {
		t.Fatalf("got (%d, %d), want (1, 4)", sh, sa)
	}
}

func TestResolveFromSnapshotsGroupFallbackEdgeCases(t *testing.T) {
	now := time.Date(2026, 12, 17, 1, 40, 0, 0, time.UTC)
	northFix := Fixture{
		ID:        "fix-north",
		Status:    "SCHEDULED",
		KickoffAt: now.Add(4 * time.Hour),
		Home:      Team{ID: "north-h", Name: "Airbus UK"},
		Away:      Team{ID: "north-a", Name: "Colwyn Bay"},
	}
	southFix := Fixture{
		ID:        "fix-south",
		Status:    "SCHEDULED",
		KickoffAt: now.Add(4 * time.Hour),
		Home:      Team{ID: "south-h", Name: "Llanelli"},
		Away:      Team{ID: "south-a", Name: "Cambrian"},
	}

	makeSplitSnaps := func(legacy *standingSnapshot) []*standingSnapshot {
		north := newStandingSnapshot("s-north", "faw", "2026", "GROUP", "cymru north", now.Add(-10*time.Minute))
		north.addEntry("north-h", 2)
		north.addEntry("north-a", 7)
		south := newStandingSnapshot("s-south", "faw", "2026", "GROUP", "cymru south", now.Add(-8*time.Minute))
		south.addEntry("south-h", 3)
		south.addEntry("south-a", 9)
		if legacy != nil {
			return []*standingSnapshot{legacy, north, south}
		}
		return []*standingSnapshot{north, south}
	}

	t.Run("legacy empty-group snapshot with no positions falls through to group-specific snapshot", func(t *testing.T) {
		legacy := newStandingSnapshot("s-legacy", "faw", "2026", "", "", now.Add(-70*time.Minute))
		legacy.addEntry("south-h", 3)
		legacy.addEntry("south-a", 9)
		snaps := makeSplitSnaps(legacy)

		key, h, a := resolveFromSnapshots(snaps, standingScopeLeague, "", "2026", northFix, now)
		if key != "cymru north" || h != 2 || a != 7 {
			t.Fatalf("north got (%q, %d, %d), want (cymru north, 2, 7)", key, h, a)
		}
		keyS, hS, aS := resolveFromSnapshots(snaps, standingScopeLeague, "", "2026", southFix, now)
		if keyS != "cymru south" || hS != 3 || aS != 9 {
			t.Fatalf("south got (%q, %d, %d), want (cymru south, 3, 9)", keyS, hS, aS)
		}
	})

	t.Run("legacy snapshot with one position missing falls through to group-specific snapshot", func(t *testing.T) {
		legacy := newStandingSnapshot("s-legacy-partial", "faw", "2026", "", "", now.Add(-5*time.Minute))
		legacy.addEntry("north-h", 5)
		snaps := makeSplitSnaps(legacy)

		key, h, a := resolveFromSnapshots(snaps, standingScopeLeague, "", "2026", northFix, now)
		if key != "cymru north" || h != 2 || a != 7 {
			t.Fatalf("got (%q, %d, %d), want (cymru north, 2, 7)", key, h, a)
		}
	})

	t.Run("valid legacy snapshot without newer group snapshot is still used", func(t *testing.T) {
		legacy := newStandingSnapshot("s-legacy-ok", "faw", "2026", "", "", now.Add(-2*time.Minute))
		legacy.addEntry("north-h", 1)
		legacy.addEntry("north-a", 6)
		snaps := []*standingSnapshot{legacy}

		key, h, a := resolveFromSnapshots(snaps, standingScopeLeague, "", "2026", northFix, now)
		if key != "" || h != 1 || a != 6 {
			t.Fatalf("got (%q, %d, %d), want (\"\", 1, 6)", key, h, a)
		}
	})

	t.Run("stale legacy ungrouped snapshot is superseded by newer group-specific snapshot", func(t *testing.T) {
		legacy := newStandingSnapshot("s-legacy-stale", "faw", "2026", "", "", now.Add(-2*time.Hour))
		legacy.addEntry("north-h", 4)
		legacy.addEntry("north-a", 8)
		snaps := makeSplitSnaps(legacy)

		key, h, a := resolveFromSnapshots(snaps, standingScopeLeague, "", "2026", northFix, now)
		if key != "cymru north" || h != 2 || a != 7 {
			t.Fatalf("got (%q, %d, %d), want (cymru north, 2, 7)", key, h, a)
		}
	})

	t.Run("wrong-group snapshot does not borrow positions across groups", func(t *testing.T) {
		mixedFix := Fixture{
			ID:        "fix-mixed",
			Status:    "SCHEDULED",
			KickoffAt: now.Add(4 * time.Hour),
			Home:      Team{ID: "north-h", Name: "Airbus UK"},
			Away:      Team{ID: "south-a", Name: "Cambrian"},
		}
		snaps := makeSplitSnaps(nil)
		key, h, a := resolveFromSnapshots(snaps, standingScopeLeague, "", "2026", mixedFix, now)
		if key != "" || h != 0 || a != 0 {
			t.Fatalf("cross-group must return 0, got (%q, %d, %d)", key, h, a)
		}
		// Explicit groupKey must not fall back to another group.
		keyE, hE, aE := resolveFromSnapshots(snaps, standingScopeGroup, "cymru south", "2026", northFix, now)
		if keyE != "cymru south" || hE != 0 || aE != 0 {
			t.Fatalf("explicit wrong group must return 0, got (%q, %d, %d)", keyE, hE, aE)
		}
	})

	t.Run("wrong-stage snapshot is rejected", func(t *testing.T) {
		lp := newStandingSnapshot("s-lp", "faw", "2026", "LEAGUE_PHASE", "cymru north", now.Add(-10*time.Minute))
		lp.addEntry("north-h", 2)
		lp.addEntry("north-a", 7)
		key, h, a := resolveFromSnapshots([]*standingSnapshot{lp}, standingScopeLeague, "", "2026", northFix, now)
		if key != "" || h != 0 || a != 0 {
			t.Fatalf("LEAGUE_PHASE must not match LEAGUE scope, got (%q, %d, %d)", key, h, a)
		}
	})

	t.Run("stale >14d group snapshot is rejected", func(t *testing.T) {
		stale := newStandingSnapshot("s-old", "faw", "2026", "GROUP", "cymru north", now.Add(-15*24*time.Hour))
		stale.addEntry("north-h", 2)
		stale.addEntry("north-a", 7)
		key, h, a := resolveFromSnapshots([]*standingSnapshot{stale}, standingScopeLeague, "", "2026", northFix, now)
		if key != "" || h != 0 || a != 0 {
			t.Fatalf("stale snapshot must be rejected, got (%q, %d, %d)", key, h, a)
		}
	})

	t.Run("missing group-specific snapshot returns zero", func(t *testing.T) {
		southOnly := newStandingSnapshot("s-south-only", "faw", "2026", "GROUP", "cymru south", now.Add(-10*time.Minute))
		southOnly.addEntry("south-h", 3)
		southOnly.addEntry("south-a", 9)
		key, h, a := resolveFromSnapshots([]*standingSnapshot{southOnly}, standingScopeLeague, "", "2026", northFix, now)
		if key != "" || h != 0 || a != 0 {
			t.Fatalf("missing group must return 0, got (%q, %d, %d)", key, h, a)
		}
	})

	t.Run("conflicting valid group-specific snapshots are not arbitrarily selected", func(t *testing.T) {
		g1 := newStandingSnapshot("s-g1", "c", "2026", "GROUP", "group a", now.Add(-10*time.Minute))
		g1.addEntry("north-h", 1)
		g1.addEntry("north-a", 2)
		g2 := newStandingSnapshot("s-g2", "c", "2026", "GROUP", "group b", now.Add(-10*time.Minute))
		g2.addEntry("north-h", 3)
		g2.addEntry("north-a", 4)
		key, h, a := resolveFromSnapshots([]*standingSnapshot{g1, g2}, standingScopeLeague, "", "2026", northFix, now)
		if key != "" || h != 0 || a != 0 {
			t.Fatalf("conflicting groups must return 0, got (%q, %d, %d)", key, h, a)
		}
	})
}

func TestClassifyFixtureStandingScopeSingleGroupFallback(t *testing.T) {
	now := time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)

	t.Run("single-group competition with matching round group allows ungrouped fallback", func(t *testing.T) {
		cases := []struct {
			compName string
			round    string
			wantKey  string
			wantDisp string
		}{
			{"Tercera División RFEF - Group 3", "Group 3 - 16", "group 3", "Group 3"},
			{"Primera División RFEF - Group 2", "Group 2 - 16", "group 2", "Group 2"},
			{"Serie C - Girone B", "Girone B - 18", "group b", "Group B"},
		}
		for _, tc := range cases {
			comp := Competition{ID: "comp-1", Name: tc.compName, Type: "LEAGUE", Season: "2026"}
			eligible, scope, gKey, gDisp, allowFallback := classifyFixtureStandingScopeWithFallback(comp, strPtr(tc.round))
			if !eligible || scope != standingScopeGroup || gKey != tc.wantKey || gDisp != tc.wantDisp || !allowFallback {
				t.Fatalf("%s / %s: got (%v, %q, %q, %q, %v)", tc.compName, tc.round, eligible, scope, gKey, gDisp, allowFallback)
			}

			// Verify ungrouped snapshot resolves when group-specific snapshot is absent.
			ungrouped := newStandingSnapshot("s-1", comp.ID, "2026", "", "", now.Add(-1*time.Hour))
			ungrouped.addEntry("t1", 3)
			ungrouped.addEntry("t2", 11)
			fix := Fixture{
				ID:        "f1",
				Status:    "SCHEDULED",
				KickoffAt: now.Add(2 * time.Hour),
				Home:      Team{ID: "t1", Name: "Team 1"},
				Away:      Team{ID: "t2", Name: "Team 2"},
			}
			snaps := []*standingSnapshot{ungrouped}
			if hasEligibleSnapshot(snaps, scope, gKey, comp.Season, fix, now) {
				t.Fatal("expected exact groupKey lookup to miss ungrouped snapshot")
			}
			if !hasEligibleSnapshot(snaps, standingScopeLeague, "", comp.Season, fix, now) {
				t.Fatal("expected ungrouped league fallback to find snapshot")
			}
			_, h, a := resolveFromSnapshots(snaps, standingScopeLeague, "", comp.Season, fix, now)
			if h != 3 || a != 11 {
				t.Fatalf("expected (3, 11), got (%d, %d)", h, a)
			}
		}
	})

	t.Run("multi-group competition never allows ungrouped fallback", func(t *testing.T) {
		comp := Competition{ID: "ucl", Name: "UEFA Champions League", Type: "CUP", Season: "2026"}
		eligible, scope, gKey, _, allowFallback := classifyFixtureStandingScopeWithFallback(comp, strPtr("Group A - Matchday 3"))
		if !eligible || scope != standingScopeGroup || gKey != "group a" || allowFallback {
			t.Fatalf("multi-group must not allow ungrouped fallback: got (%v, %q, %q, %v)", eligible, scope, gKey, allowFallback)
		}
	})

	t.Run("single-group competition with mismatched round group does not allow ungrouped fallback", func(t *testing.T) {
		comp := Competition{ID: "rfef-1", Name: "Primera División RFEF - Group 1", Type: "LEAGUE", Season: "2026"}
		_, _, _, _, allowFallback := classifyFixtureStandingScopeWithFallback(comp, strPtr("Group 2 - 16"))
		if allowFallback {
			t.Fatal("mismatched group must not allow ungrouped fallback")
		}
	})
}

func TestServingDatabaseFixtureDayRevisionIncludesProductStandingsUpdatedAt(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	store := NewPostgresProductStore(pool)

	before, err := store.FixtureDayRevision(ctx, nil)
	if err != nil {
		t.Fatalf("FixtureDayRevision before: %v", err)
	}

	var compID, teamID string
	err = pool.QueryRow(ctx, `
		WITH comp_root AS (
			INSERT INTO football.competitions (id) VALUES (gen_random_uuid()) RETURNING id
		),
		team_root AS (
			INSERT INTO football.teams (id) VALUES (gen_random_uuid()) RETURNING id
		),
		c AS (
			INSERT INTO football.product_competitions (competition_id, name, country, continent, season_label, competition_type, availability_status, source_roles, updated_at)
			SELECT id, 'Rev Test League', 'England', 'Europe', '2026', 'LEAGUE', 'NO_STANDINGS', '{}'::jsonb, now() FROM comp_root
			RETURNING competition_id
		),
		tm AS (
			INSERT INTO football.product_teams (team_id, name, country, updated_at)
			SELECT id, 'Rev Test Team', 'England', now() FROM team_root
			RETURNING team_id
		)
		SELECT c.competition_id::text, tm.team_id::text FROM c, tm
	`).Scan(&compID, &teamID)
	if err != nil {
		t.Fatalf("seed competition/team: %v", err)
	}

	_, err = pool.Exec(ctx, `
		INSERT INTO football.product_standings (
			competition_id, team_id, position, played, won, drawn, lost,
			goals_for, goals_against, goal_difference, points,
			source_provider_code, updated_at
		) VALUES ($1::uuid, $2::uuid, 1, 1, 1, 0, 0, 1, 0, 1, 3, 'matchforge_results', now() + interval '1 hour')
	`, compID, teamID)
	if err != nil {
		t.Fatalf("insert product_standings: %v", err)
	}

	after, err := store.FixtureDayRevision(ctx, nil)
	if err != nil {
		t.Fatalf("FixtureDayRevision after: %v", err)
	}
	if after == before {
		t.Fatalf("expected FixtureDayRevision to change after product_standings update; got %q", after)
	}
}
