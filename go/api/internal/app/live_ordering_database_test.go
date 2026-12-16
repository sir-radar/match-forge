package app

import (
	"context"
	"fmt"
	"testing"
	"time"
)

func TestLiveMatchClockOrderingAndConflictsDatabase(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Live ordering")
	kickoff := time.Date(2032, 1, 10, 12, 0, 0, 0, time.UTC)
	fixture := seedFixtureForSeason(t, pool, competition, home, away, season, kickoff)
	_, snapshot := seedFixtureRepairSource(t, pool)
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='LIVE',home_score=1,away_score=0 WHERE fixture_id=$1`, fixture)
	insert := func(key string, minute, score int, observed time.Time) {
		t.Helper()
		mustExec(t, pool, `INSERT INTO football.product_provider_fixture_observations(
            semantic_sha256,provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
            source_snapshot_id,kickoff_at,canonical_status,home_score,away_score,match_minute,
            observed_at,last_fetched_at,stale_after)
            VALUES(encode(sha256(convert_to($1,'UTF8')),'hex'),'fotmob',$2::text,'league',$2::uuid,$3,$4,'LIVE',$5,0,$6,$7::timestamptz,$7::timestamptz,$7::timestamptz+interval '3 minutes')`,
			fmt.Sprintf("%s-%s", fixture, key), fixture, snapshot, kickoff, score, minute, observed)
	}
	insert("canonical", 20, 1, kickoff.Add(20*time.Minute))
	// Later HTTP data must not replace a more advanced football clock, even for the same score.
	insert("late-cache", 10, 1, kickoff.Add(22*time.Minute))
	insert("old-disagreement", 19, 0, kickoff.Add(23*time.Minute))
	store := NewPostgresProductStore(pool)
	assertLiveClock(t, store, fixture, 20, 1, false)
	groups, err := store.Fixtures(ctx, FixtureFilters{Start: kickoff.Add(-time.Hour), End: kickoff.Add(time.Hour), CompetitionID: competition})
	if err != nil || len(groups) != 1 || len(groups[0].Fixtures) != 1 || *groups[0].Fixtures[0].MatchMinute != 20 {
		t.Fatalf("list/detail drift: %+v %v", groups, err)
	}
	insert("unresolved", 20, 0, kickoff.Add(24*time.Minute))
	assertLiveClock(t, store, fixture, 20, 1, true)
	insert("progress", 21, 2, kickoff.Add(25*time.Minute))
	mustExec(t, pool, `UPDATE football.product_fixtures SET home_score=2 WHERE fixture_id=$1`, fixture)
	assertLiveClock(t, store, fixture, 21, 2, false)
	mustExec(t, pool, `UPDATE football.product_provider_fixture_observations
        SET match_minute=NULL WHERE canonical_fixture_id=$1 AND home_score=0 AND match_minute=20`, fixture)
	assertLiveClock(t, store, fixture, 21, 2, true)
}

func TestEnrichFormMatchStatsDatabase(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Form stats")
	cutoff := time.Date(2032, 2, 10, 15, 0, 0, 0, time.UTC)

	seedMatch := func(kickoff time.Time) string {
		t.Helper()
		var id string
		if err := pool.QueryRow(ctx, `INSERT INTO football.matches(competition_id,season_id) VALUES($1,$2) RETURNING id::text`, competition, season).Scan(&id); err != nil {
			t.Fatal(err)
		}
		tx, err := pool.Begin(ctx)
		if err != nil {
			t.Fatal(err)
		}
		defer tx.Rollback(ctx)
		if _, err := tx.Exec(ctx, `SET LOCAL session_replication_role = 'replica'`); err != nil {
			t.Fatal(err)
		}
		if _, err := tx.Exec(ctx, `INSERT INTO football.product_fixtures(
			fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,forecast_availability,updated_at)
			VALUES($1,$2,$3,$4,$5,'SCHEDULED','SOURCE_DATA_INCOMPLETE',now())`, id, competition, home, away, kickoff); err != nil {
			t.Fatal(err)
		}
		if err := tx.Commit(ctx); err != nil {
			t.Fatal(err)
		}
		return id
	}
	fComplete := seedMatch(cutoff.Add(-48 * time.Hour))
	fMissing := seedMatch(cutoff.Add(-72 * time.Hour))
	fDisputed := seedMatch(cutoff.Add(-96 * time.Hour))
	fConflictHT := seedMatch(cutoff.Add(-120 * time.Hour))
	_, snapshot := seedFixtureRepairSource(t, pool)

	insertHT := func(fid, key, provMatch string, h, a int, obs time.Time) {
		t.Helper()
		mustExec(t, pool, `INSERT INTO football.product_provider_fixture_observations(
			semantic_sha256,provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
			source_snapshot_id,kickoff_at,canonical_status,period,home_score,away_score,
			observed_at,last_fetched_at,stale_after)
			VALUES(encode(sha256(convert_to($1,'UTF8')),'hex'),'fotmob',$2,'league',$3::uuid,$4,$5,'FINISHED','HT',$6,$7,$8::timestamptz,$8::timestamptz,$8::timestamptz+interval '5 minutes')`,
			key, provMatch, fid, snapshot, cutoff.Add(-48*time.Hour), h, a, obs)
	}
	insertStat := func(fid, key, metric, period, disposition string, h, a *int, knownAt, decidedAt time.Time) {
		t.Helper()
		families := []string{"fotmob", "pitchapi"}
		if disposition == "SINGLE_SOURCE" {
			families = []string{"fotmob"}
		}
		mustExec(t, pool, `INSERT INTO football.fixture_statistic_decisions(
			semantic_sha256,fixture_id,metric,period,rule_version,disposition,home_value,away_value,
			provider_families,observation_ids,evidence,reason,known_at,decided_at)
			VALUES(encode(sha256(convert_to($1,'UTF8')),'hex'),$2::uuid,$3,$4,'v1',$5,$6,$7,$8,ARRAY[gen_random_uuid()],'[]'::jsonb,'test',$9,$10)`,
			key, fid, metric, period, disposition, h, a, families, knownAt, decidedAt)
	}
	intPtr := func(v int) *int { return &v }

	// 1. Complete fixture with pre-cutoff stats + post-cutoff stats that must be excluded.
	insertHT(fComplete, fComplete+"-ht-ok", "m-comp-1", 1, 0, cutoff.Add(-47*time.Hour))
	insertHT(fComplete, fComplete+"-ht-future", "m-comp-2", 2, 2, cutoff.Add(time.Hour))
	insertStat(fComplete, fComplete+"-c-ht", "corners", "FIRST_HALF", "ACCEPTED", intPtr(4), intPtr(2), cutoff.Add(-47*time.Hour), cutoff.Add(-47*time.Hour))
	insertStat(fComplete, fComplete+"-c-ft", "corners", "FULL_MATCH", "ACCEPTED", intPtr(7), intPtr(5), cutoff.Add(-46*time.Hour), cutoff.Add(-46*time.Hour))
	insertStat(fComplete, fComplete+"-c-future", "corners", "FULL_MATCH", "ACCEPTED", intPtr(9), intPtr(9), cutoff.Add(time.Hour), cutoff.Add(time.Hour))
	insertStat(fComplete, fComplete+"-yc", "yellow_cards", "FULL_MATCH", "ACCEPTED", intPtr(2), intPtr(3), cutoff.Add(-46*time.Hour), cutoff.Add(-46*time.Hour))
	insertStat(fComplete, fComplete+"-rc", "red_cards", "FULL_MATCH", "SINGLE_SOURCE", intPtr(0), intPtr(1), cutoff.Add(-46*time.Hour), cutoff.Add(-46*time.Hour))

	// 3. Disputed supersedes earlier SINGLE_SOURCE corners.
	insertStat(fDisputed, fDisputed+"-c-old", "corners", "FULL_MATCH", "SINGLE_SOURCE", intPtr(6), intPtr(3), cutoff.Add(-90*time.Hour), cutoff.Add(-90*time.Hour))
	insertStat(fDisputed, fDisputed+"-c-new", "corners", "FULL_MATCH", "DISPUTED", nil, nil, cutoff.Add(-80*time.Hour), cutoff.Add(-80*time.Hour))

	// 4. Conflicting validated HT scores -> excluded.
	insertHT(fConflictHT, fConflictHT+"-ht-1", "m-conf-1", 1, 0, cutoff.Add(-119*time.Hour))
	insertHT(fConflictHT, fConflictHT+"-ht-2", "m-conf-2", 2, 0, cutoff.Add(-118*time.Hour))

	mc := MatchContext{
		HomeForm: []FormMatch{
			{FixtureID: fComplete, Opponent: "A", Venue: "HOME", GoalsFor: 2, GoalsAgainst: 1, Result: "W"},
			{FixtureID: fMissing, Opponent: "B", Venue: "AWAY", GoalsFor: 0, GoalsAgainst: 0, Result: "D"},
		},
		AwayForm: []FormMatch{
			{FixtureID: fDisputed, Opponent: "C", Venue: "HOME", GoalsFor: 1, GoalsAgainst: 1, Result: "D"},
			{FixtureID: fConflictHT, Opponent: "D", Venue: "AWAY", GoalsFor: 1, GoalsAgainst: 2, Result: "L"},
		},
	}
	store := NewPostgresProductStore(pool)
	if err := store.enrichFormMatchStats(ctx, &mc, cutoff); err != nil {
		t.Fatal(err)
	}

	gotComplete := mc.HomeForm[0]
	if gotComplete.HTHomeGoals == nil || *gotComplete.HTHomeGoals != 1 || *gotComplete.HTAwayGoals != 0 ||
		gotComplete.HTHomeCorners == nil || *gotComplete.HTHomeCorners != 4 || *gotComplete.HTAwayCorners != 2 ||
		gotComplete.FTHomeCorners == nil || *gotComplete.FTHomeCorners != 7 || *gotComplete.FTAwayCorners != 5 ||
		gotComplete.HomeYellowCards == nil || *gotComplete.HomeYellowCards != 2 || *gotComplete.AwayYellowCards != 3 ||
		gotComplete.HomeRedCards == nil || *gotComplete.HomeRedCards != 0 || *gotComplete.AwayRedCards != 1 {
		t.Fatalf("unexpected complete stats: %+v", gotComplete)
	}
	gotMissing := mc.HomeForm[1]
	if gotMissing.HTHomeGoals != nil || gotMissing.FTHomeCorners != nil || gotMissing.HomeYellowCards != nil || gotMissing.HomeRedCards != nil {
		t.Fatalf("missing stats should remain nil: %+v", gotMissing)
	}
	gotDisputed := mc.AwayForm[0]
	if gotDisputed.FTHomeCorners != nil || gotDisputed.FTAwayCorners != nil {
		t.Fatalf("disputed decision resurrected superseded single-source corners: %+v", gotDisputed)
	}
	gotConflict := mc.AwayForm[1]
	if gotConflict.HTHomeGoals != nil || gotConflict.HTAwayGoals != nil {
		t.Fatalf("conflicting HT scores should be excluded: %+v", gotConflict)
	}
}

func assertLiveClock(t *testing.T, store *PostgresProductStore, fixture string, minute, score int, conflict bool) {
	t.Helper()
	live, err := store.LiveFixture(context.Background(), fixture)
	if err != nil {
		t.Fatal(err)
	}
	if live.MatchMinute == nil || live.HomeScore == nil || live.ScoreSource == nil {
		t.Fatalf("missing live data: %+v", live)
	}
	if *live.MatchMinute != minute || *live.HomeScore != score || live.ScoreConflict != conflict {
		t.Fatalf("unexpected live state: %+v", live)
	}
	if conflict && !live.Partial {
		t.Fatal("conflict must mark partial coverage")
	}
}

func TestLiveScoreSourceFootballEvidence(t *testing.T) {
	provider, match := "fotmob", "native"
	known := time.Date(2032, 1, 1, 12, 0, 0, 0, time.UTC)
	before, future := known.Add(-time.Minute), known.Add(time.Minute)
	minute := 20
	for _, scenario := range []struct {
		name    string
		minute  *int
		updated *time.Time
		want    string
	}{
		{"unknown", nil, nil, "UNKNOWN"},
		{"global clock", &minute, nil, "MATCH_CLOCK"},
		{"native update", nil, &before, "PROVIDER_TIMESTAMP"},
		{"future claim", nil, &future, "UNKNOWN"},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			source := liveScoreSource(&provider, &match, &known, &known, nil, scenario.updated, scenario.minute)
			if source.OrderingBasis != scenario.want {
				t.Fatalf("%+v", source)
			}
		})
	}
	if liveScoreSource(nil, &match, &known, &known, nil, nil, nil) != nil {
		t.Fatal("missing provider fabricated provenance")
	}
}
