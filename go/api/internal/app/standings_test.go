package app

import (
	"context"
	"testing"
	"time"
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

func TestDatabaseStandingsAtFallsBackToSnapshotAndResolvesCompetitionRoot(t *testing.T) {
	pool := servingDatabasePool(t)
	store := NewPostgresProductStore(pool)
	ctx := context.Background()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Standings snapshot fallback")

	var redirected string
	if err := pool.QueryRow(ctx, `INSERT INTO football.competitions DEFAULT VALUES RETURNING id::text`).Scan(&redirected); err != nil {
		t.Fatal(err)
	}
	mustExec(t, pool, `INSERT INTO football.product_competitions(competition_id,name,country,continent,division,competition_type,season_label,availability_status,source_roles,updated_at)
		VALUES($1,'Redirected','England','Europe','1','LEAGUE','2026','SOURCE_DATA_INCOMPLETE','{}'::jsonb,now())`, redirected)
	mustExec(t, pool, `INSERT INTO football.competition_identity_redirects(competition_id,root_competition_id,rule,evidence,evidence_sha256)
		VALUES($1,$2,'crosswalk_successor_v1','{}',repeat('c',64))`, redirected, competition)

	kickoff := time.Now().UTC().Add(-2 * time.Hour)
	for position, team := range []string{home, away} {
		mustExec(t, pool, `INSERT INTO football.product_standings (competition_id,team_id,position,played,won,drawn,lost,
			goals_for,goals_against,goal_difference,points,source_provider_code,updated_at)
			VALUES ($1,$2,$3,5,3,1,1,9,4,5,10,'soccerway',$4)`, competition, team, position+1, kickoff.Add(time.Hour))
	}

	var snapshotID string
	err := pool.QueryRow(ctx, `INSERT INTO football.product_standings_snapshots
		(competition_id,season_label,stage,group_name,source_provider_code,source_kind,captured_at,validation_status,team_count,content_sha256)
		VALUES ($1,'2026','','','soccerway','PROVIDER_OBSERVED',$2,'COMPLETE',2,repeat('d',64))
		RETURNING snapshot_id::text`, competition, kickoff.Add(-30*time.Minute)).Scan(&snapshotID)
	if err != nil {
		t.Fatal(err)
	}
	for position, team := range []string{home, away} {
		mustExec(t, pool, `INSERT INTO football.product_standings_snapshot_entries
			(snapshot_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,goal_difference,points)
			VALUES ($1,$2,$3,4,2,1,1,7,4,3,7)`, snapshotID, team, position+1)
	}

	rows, err := store.standingsAt(ctx, redirected, kickoff)
	if err != nil || len(rows) != 2 {
		t.Fatalf("standingsAt(redirected, kickoff) = %+v, %v", rows, err)
	}
	if rows[0].Played != 4 || rows[0].Points != 7 {
		t.Fatalf("expected pre-kickoff snapshot row (played=4, points=7), got %+v", rows[0])
	}

	// A snapshot captured AFTER kickoff must not be served for kickoff.
	var postSnapID string
	err = pool.QueryRow(ctx, `INSERT INTO football.product_standings_snapshots
		(competition_id,season_label,stage,group_name,source_provider_code,source_kind,captured_at,validation_status,team_count,content_sha256)
		VALUES ($1,'2026','','','soccerway','PROVIDER_OBSERVED',$2,'COMPLETE',2,repeat('e',64))
		RETURNING snapshot_id::text`, competition, kickoff.Add(30*time.Minute)).Scan(&postSnapID)
	if err != nil {
		t.Fatal(err)
	}
	for position, team := range []string{home, away} {
		mustExec(t, pool, `INSERT INTO football.product_standings_snapshot_entries
			(snapshot_id,team_id,position,played,won,drawn,lost,goals_for,goals_against,goal_difference,points)
			VALUES ($1,$2,$3,6,4,1,1,11,4,7,13)`, postSnapID, team, position+1)
	}
	rowsAfter, err := store.standingsAt(ctx, redirected, kickoff)
	if err != nil || len(rowsAfter) != 2 || rowsAfter[0].Played != 4 {
		t.Fatalf("post-kickoff snapshot leaked into kickoff standings: %+v, %v", rowsAfter, err)
	}

	// Scheduled fixture (cutoff in future relative to product_standings.updated_at) uses product_standings directly.
	futureRows, err := store.standingsAt(ctx, redirected, kickoff.Add(2*time.Hour))
	if err != nil || len(futureRows) != 2 || futureRows[0].Played != 5 || futureRows[0].Points != 10 {
		t.Fatalf("expected live product_standings (played=5, points=10), got %+v, %v", futureRows, err)
	}

	// Tombstoned deleted_fixtures ID resolves to canonical successor_fixture_id in FixtureContext SQL.
	var deletedID, survivorID string
	if err := pool.QueryRow(ctx, `INSERT INTO football.matches(competition_id,season_id) VALUES($1,$2) RETURNING id::text`, competition, season).Scan(&survivorID); err != nil {
		t.Fatal(err)
	}
	if err := pool.QueryRow(ctx, `INSERT INTO football.matches(competition_id,season_id) VALUES($1,$2) RETURNING id::text`, competition, season).Scan(&deletedID); err != nil {
		t.Fatal(err)
	}
	mustExec(t, pool, `SELECT football.authorize_worker_publication()`)
	mustExec(t, pool, `INSERT INTO football.deleted_fixtures(fixture_id,successor_fixture_id,case_key,manifest_sha256,disposition_id)
		VALUES($1,$2,'test-tombstone',repeat('f',64),gen_random_uuid())`, deletedID, survivorID)
	var resolved string
	err = pool.QueryRow(ctx, `SELECT COALESCE(
		(SELECT s.successor_fixture_id FROM football.product_fixture_successors s WHERE s.member_fixture_id = $1::uuid),
		(SELECT d.successor_fixture_id FROM football.deleted_fixtures d WHERE d.fixture_id = $1::uuid),
		$1::uuid
	)::text`, deletedID).Scan(&resolved)
	if err != nil || resolved != survivorID {
		t.Fatalf("deleted_fixtures tombstone resolution = %q, %v; want %q", resolved, err, survivorID)
	}
}
