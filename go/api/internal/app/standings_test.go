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
