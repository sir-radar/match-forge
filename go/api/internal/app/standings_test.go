package app

import (
	"context"
	"testing"
)

// A calculated table says its rules are unverified; a provider table is
// reported as published. Neither is presented as the other.
func TestDatabaseStandingsReportTheirBasis(t *testing.T) {
	pool := servingDatabasePool(t)
	store := NewPostgresProductStore(pool)
	for _, provider := range []string{calculatedStandingsProvider, "api_football"} {
		competition, home, away, _ := seedServingFixtureIdentities(t, pool, "Standings "+provider)
		for position, team := range []string{home, away} {
			mustExec(t, pool, `INSERT INTO football.product_standings (competition_id,team_id,position,played,won,drawn,lost,
				goals_for,goals_against,goal_difference,points,source_provider_code,updated_at)
				VALUES ($1,$2,$3,1,0,1,0,1,1,0,1,$4,now())`, competition, team, position+1, provider)
		}
		rows, err := store.Standings(context.Background(), competition)
		if err != nil || len(rows) != 2 {
			t.Fatalf("%s standings = %+v, %v", provider, rows, err)
		}
		basis, rules := standingMeaning(provider)
		if rows[0].SourceProvider != provider || rows[0].Basis != basis || rows[1].Rules != rules {
			t.Fatalf("%s rows = %+v", provider, rows)
		}
	}
	if basis, rules := standingMeaning(calculatedStandingsProvider); basis != "CALCULATED_FROM_RESULTS" || rules != "DEFAULT_POINTS_UNVERIFIED_RULES" {
		t.Fatalf("calculated table meaning = %s %s", basis, rules)
	}
}

// A provider table keeps the team its mapping named. It is served as the team that
// team is now: once under its survivor after a merge, as itself again after the
// merge is reversed, with the stored row unchanged throughout.
func TestDatabaseStandingsServeTheMergedTeamAndRestoreItOnReversal(t *testing.T) {
	pool := servingDatabasePool(t)
	store := NewPostgresProductStore(pool)
	ctx := context.Background()
	competition, listed, other, _ := seedServingFixtureIdentities(t, pool, "Standings merge")
	var survivor string
	if err := pool.QueryRow(ctx, `INSERT INTO football.teams DEFAULT VALUES RETURNING id::text`).Scan(&survivor); err != nil {
		t.Fatal(err)
	}
	mustExec(t, pool, `INSERT INTO football.product_teams(team_id,name,updated_at) VALUES($1,'Survivor',now())`, survivor)
	for position, team := range []string{listed, other} {
		mustExec(t, pool, `INSERT INTO football.product_standings (competition_id,team_id,position,played,won,drawn,lost,
			goals_for,goals_against,goal_difference,points,source_provider_code,updated_at)
			VALUES ($1,$2,$3,1,1,0,0,2,0,2,3,'api_football',now()-interval '1 minute')`, competition, team, position+1)
	}
	decide := func(disposition string, reverses *string) string {
		var decision string
		err := pool.QueryRow(ctx, `INSERT INTO football.product_team_merge_decisions
			(disposition,survivor_team_id,absorbed_team_id,evidence,evidence_sha256,approval_reference,reverses_decision_id)
			VALUES ($1,$2,$3,'{"contract":"ProductTeamMergeV1","gate":{"passed":true},"thresholds":{}}',
			        repeat('b',64),'test',$4) RETURNING decision_id::text`,
			disposition, survivor, listed, reverses).Scan(&decision)
		if err != nil {
			t.Fatal(err)
		}
		return decision
	}
	first := func() StandingRow {
		rows, err := store.Standings(ctx, competition)
		if err != nil || len(rows) != 2 {
			t.Fatalf("standings = %+v, %v", rows, err)
		}
		return rows[0]
	}
	merge := decide("MERGED", nil)
	if row := first(); row.TeamID != survivor || row.Team != "Survivor" || row.Points != 3 {
		t.Fatalf("merged row = %+v, want survivor %s", row, survivor)
	}
	decide("REVERSED", &merge)
	if row := first(); row.TeamID != listed || row.Points != 3 {
		t.Fatalf("reversed row = %+v, want listed team %s", row, listed)
	}
}
