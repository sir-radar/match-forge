package app

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestServingDatabaseHonorsFixtureMerges(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	for _, scenario := range []struct{ name, date string }{
		{"Europa League", "2026-10-15"},
		{"Conference League", "2026-10-15"},
		{"Botola Pro", "2026-10-14"},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			competition, home, away, season := seedServingFixtureIdentities(t, pool, scenario.name)
			start, ids := seedServingFixtureRepresentatives(t, pool, competition, home, away, season, scenario.date)
			store := NewPostgresProductStore(pool)
			filters := FixtureFilters{Start: start, End: start.Add(24 * time.Hour), CompetitionID: competition}
			want := slices.Clone(ids[1:4])
			slices.Sort(want[:2])
			assertServingRepresentatives(t, store, filters, want)
			targeted := filters
			targeted.FixtureIDs = ids[:3]
			assertServingRepresentatives(t, store, targeted, want[:2])
			// A live update cannot return a merged member to the fixture list.
			_, err := pool.Exec(ctx, `UPDATE football.product_fixtures SET status='LIVE' WHERE fixture_id=$1`, ids[0])
			if err != nil {
				t.Fatal(err)
			}
			assertServingRepresentatives(t, store, filters, want)
			if _, err := store.LiveFixture(ctx, ids[0]); err != nil {
				t.Fatalf("historical detail lost: %v", err)
			}
		})
	}
}

// TestServingDatabaseListsUnresolvedHiddenFixtures: an accepted merge that reaches a
// served fixture stays out of the list; a quarantined copy and a merge whose chain
// ends in a quarantine are listed with the reason, never as ordinary fixtures.
func TestServingDatabaseListsUnresolvedHiddenFixtures(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Visibility reasons")
	start, ids := seedServingFixtureRepresentatives(t, pool, competition, home, away, season, "2026-10-16")
	// ids[0] merges into served ids[1] (consolidated); ids[1] is quarantined but served;
	// ids[2] is provisional with no live mapping; ids[3] merges into ids[2], which is
	// not served, so ids[3] stays listed until it is consolidated.
	mustExec(t, pool, `UPDATE football.product_fixtures SET identity_status='PROVISIONAL' WHERE fixture_id=$1`, ids[2])
	insertFixtureResolution(t, pool, ids[1], ids[1], "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED")
	insertFixtureResolution(t, pool, ids[3], ids[2], "DUPLICATE_RESOLVED")
	store := NewPostgresProductStore(pool)
	groups, err := store.Fixtures(ctx, FixtureFilters{Start: start, End: start.Add(24 * time.Hour), CompetitionID: competition})
	if err != nil {
		t.Fatal(err)
	}
	assertFixtureVisibility(t, groups, map[string]string{ids[1]: "", ids[2]: "PROVISIONAL_UNMAPPED", ids[3]: "DUPLICATE_UNCONSOLIDATED"})
	// Serving and its internal readers are unchanged.
	if served := queryInt(t, pool, `SELECT count(*) FROM football.product_serving_fixtures WHERE fixture_id = ANY($1::uuid[])`, ids[:4]); served != 1 {
		t.Fatalf("serving view changed: %d", served)
	}
	// V2 lists exactly what LEGACY lists, with the same reasons.
	mustExec(t, pool, `REFRESH MATERIALIZED VIEW football.fixture_read_model`)
	const differ = `SELECT count(*) FROM ((
		SELECT fixture_id, visibility_status FROM football.product_visible_fixtures WHERE fixture_id = ANY($1::uuid[])
		EXCEPT SELECT fixture_id, visibility_status FROM football.fixture_visible_read_model WHERE fixture_id = ANY($1::uuid[]))
		UNION ALL (
		SELECT fixture_id, visibility_status FROM football.fixture_visible_read_model WHERE fixture_id = ANY($1::uuid[])
		EXCEPT SELECT fixture_id, visibility_status FROM football.product_visible_fixtures WHERE fixture_id = ANY($1::uuid[]))) d`
	if n := queryInt(t, pool, differ, ids); n != 0 {
		t.Fatalf("V2 visibility differs from LEGACY in %d rows", n)
	}
}

func insertFixtureResolution(t *testing.T, pool *pgxpool.Pool, member, representative, status string) {
	t.Helper()
	mustExec(t, pool, `INSERT INTO football.fixture_identity_resolutions(
		canonical_real_fixture_id,member_fixture_id,representative_fixture_id,resolution_status,
		resolution_reason,evidence_json,evidence_sha256,resolution_version,created_at)
		VALUES($2,$1,$2,$3,'test','{}',repeat('b',64),'test',now())`, member, representative, status)
}

// assertFixtureVisibility requires one group listing exactly want, each once.
func assertFixtureVisibility(t *testing.T, groups []FixtureGroup, want map[string]string) {
	t.Helper()
	if len(groups) != 1 {
		t.Fatalf("expected one group, got %+v", groups)
	}
	got := map[string]string{}
	for _, fixture := range groups[0].Fixtures {
		got[fixture.ID] = fixture.Visibility
	}
	if len(got) != len(want) || len(groups[0].Fixtures) != len(want) {
		t.Fatalf("listed %v (%d rows), want %v", got, len(groups[0].Fixtures), want)
	}
	for id, visibility := range want {
		if reason, listed := got[id]; !listed || reason != visibility {
			t.Fatalf("fixture %s listed=%v visibility=%q, want %q", id, listed, reason, visibility)
		}
	}
}

func TestServingDatabaseFixtureScoreBasis(t *testing.T) {
	pool := servingDatabasePool(t)
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Score basis")
	kickoff := time.Date(2031, time.January, 11, 12, 0, 0, 0, time.UTC)
	fixtureID := seedFixtureForSeason(t, pool, competition, home, away, season, kickoff)
	store := NewPostgresProductStore(pool)
	for _, basis := range []string{"REGULATION_90", "EXTRA_TIME", "PENALTY_SHOOTOUT", "UNKNOWN"} {
		mustExec(t, pool, `UPDATE football.product_fixtures SET status='FINISHED',home_score=0,away_score=0,result_score_basis=$2 WHERE fixture_id=$1`, fixtureID, basis)
		groups, err := store.Fixtures(context.Background(), FixtureFilters{Start: kickoff.Add(-time.Hour), End: kickoff.Add(time.Hour), CompetitionID: competition})
		if err != nil {
			t.Fatal(err)
		}
		if len(groups) != 1 || len(groups[0].Fixtures) != 1 {
			t.Fatalf("unexpected fixtures: %+v", groups)
		}
		fixture := groups[0].Fixtures[0]
		if fixture.ResultScoreBasis != basis || fixture.HomeScore == nil || *fixture.HomeScore != 0 || fixture.AwayScore == nil || *fixture.AwayScore != 0 {
			t.Fatalf("score basis or zero scores lost: %+v", fixture)
		}
	}
}

func TestServingDatabaseFixtureHTTPFiltersUnknownSeasons(t *testing.T) {
	pool := servingDatabasePool(t)
	date := "2026-10-21"
	kickoff, err := time.Parse(time.RFC3339, date+"T12:00:00Z")
	if err != nil {
		t.Fatal(err)
	}
	knownCompetition, knownHome, knownAway, knownSeason := seedServingFixtureIdentities(t, pool, "Known season")
	unknownCompetition, unknownHome, unknownAway, unknownSeason := seedServingFixtureIdentities(t, pool, "Unknown season")
	emptySeasonCompetition, emptySeasonHome, emptySeasonAway, emptySeason :=
		seedServingFixtureIdentities(t, pool, "Empty season")
	for _, competition := range []string{knownCompetition, unknownCompetition, emptySeasonCompetition} {
		setServingCompetitionGeography(t, pool, competition)
	}
	setServingCompetitionUnknownSeason(t, pool, unknownCompetition)
	mustExec(t, pool, `UPDATE football.product_competitions SET season_label='   '
		WHERE competition_id=$1`, emptySeasonCompetition)
	knownFixture := seedFixtureForSeason(t, pool, knownCompetition, knownHome, knownAway, knownSeason, kickoff)
	seedFixtureForSeason(t, pool, unknownCompetition, unknownHome, unknownAway, unknownSeason, kickoff)
	seedFixtureForSeason(t, pool, emptySeasonCompetition, emptySeasonHome, emptySeasonAway, emptySeason, kickoff)
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, NewPostgresProductStore(pool))

	assertFixtureHTTPFiltersUnknownSeason(t, application.Handler(), date, knownCompetition, knownFixture)
	assertCompetitionHTTPFiltersUnknownSeason(t, application.Handler(), knownCompetition)
}

func TestUnknownSeasonFixtureRepairRequiresUniqueExactProviderIdentity(t *testing.T) {
	pool := servingDatabasePool(t)
	providerID, snapshotID := seedFixtureRepairSource(t, pool)
	knownCompetition, home, away, knownSeason := seedServingFixtureIdentities(t, pool, "Known repair season")
	unknownCompetition, _, _, unknownSeason := seedServingFixtureIdentities(t, pool, "Unknown repair season")
	setServingCompetitionUnknownSeason(t, pool, unknownCompetition)
	mustExec(t, pool, `UPDATE football.product_competitions SET metadata_status='PROVISIONAL'
		WHERE competition_id=$1`, unknownCompetition)
	kickoff := time.Date(2031, time.January, 10, 12, 0, 0, 0, time.UTC)
	knownFixture := seedFixtureForSeason(t, pool, knownCompetition, home, away, knownSeason, kickoff)
	unknownFixture := seedFixtureForSeason(t, pool, unknownCompetition, home, away, unknownSeason, kickoff)
	mustExec(t, pool, `UPDATE football.product_fixtures SET identity_status='PROVISIONAL'
		WHERE fixture_id=$1`, unknownFixture)
	uniqueMatchID := "repair-unique-" + snapshotID
	seedFixtureRepairMapping(t, pool, providerID, snapshotID, uniqueMatchID, unknownFixture)
	seedFixtureRepairObservation(t, pool, snapshotID, uniqueMatchID+"-member", uniqueMatchID, "league-unknown", unknownFixture, kickoff)
	seedFixtureRepairObservation(t, pool, snapshotID, uniqueMatchID+"-target", uniqueMatchID, "league-known", knownFixture, kickoff)
	unknownServingRows := queryInt(t, pool, `SELECT count(*) FROM football.product_serving_fixtures WHERE fixture_id=$1`, unknownFixture)
	if unknownServingRows != 1 {
		t.Fatalf("test fixture did not enter the serving read model before repair: %d", unknownServingRows)
	}

	ambiguousCompetition, _, _, ambiguousSeason := seedServingFixtureIdentities(t, pool, "Unknown ambiguous season")
	setServingCompetitionUnknownSeason(t, pool, ambiguousCompetition)
	mustExec(t, pool, `UPDATE football.product_competitions SET metadata_status='PROVISIONAL'
		WHERE competition_id=$1`, ambiguousCompetition)
	ambiguousKickoff := kickoff.Add(time.Hour)
	ambiguousMember := seedFixtureForSeason(t, pool, ambiguousCompetition, home, away, ambiguousSeason, ambiguousKickoff)
	mustExec(t, pool, `UPDATE football.product_fixtures SET identity_status='PROVISIONAL'
		WHERE fixture_id=$1`, ambiguousMember)
	knownCompetitionTwo, _, _, knownSeasonTwo := seedServingFixtureIdentities(t, pool, "Known repair season two")
	knownCompetitionThree, _, _, knownSeasonThree := seedServingFixtureIdentities(t, pool, "Known repair season three")
	knownFixtureTwo := seedFixtureForSeason(t, pool, knownCompetitionTwo, home, away, knownSeasonTwo, ambiguousKickoff)
	knownFixtureThree := seedFixtureForSeason(t, pool, knownCompetitionThree, home, away, knownSeasonThree, ambiguousKickoff)
	ambiguousMatchID := "repair-ambiguous-" + snapshotID
	seedFixtureRepairMapping(t, pool, providerID, snapshotID, ambiguousMatchID, ambiguousMember)
	seedFixtureRepairObservation(t, pool, snapshotID, ambiguousMatchID+"-member", ambiguousMatchID, "league-unknown", ambiguousMember, ambiguousKickoff)
	seedFixtureRepairObservation(t, pool, snapshotID, ambiguousMatchID+"-target-one", ambiguousMatchID, "league-known-one", knownFixtureTwo, ambiguousKickoff)
	seedFixtureRepairObservation(t, pool, snapshotID, ambiguousMatchID+"-target-two", ambiguousMatchID, "league-known-two", knownFixtureThree, ambiguousKickoff)

	repaired := queryInt(t, pool, `SELECT football.reconcile_unknown_season_fixtures()`)
	if repaired != 1 {
		t.Fatalf("expected one exact unique fixture repair, got %d", repaired)
	}
	representative := queryString(t, pool, `SELECT representative_fixture_id::text
		FROM football.fixture_identity_resolutions
		WHERE member_fixture_id=$1 AND active AND resolution_version='UnknownSeasonProviderFixtureV1'`,
		unknownFixture)
	if representative != knownFixture {
		t.Fatalf("unknown-season fixture resolved to %s, want %s", representative, knownFixture)
	}
	unknownServingRows = queryInt(t, pool, `SELECT count(*) FROM football.product_serving_fixtures WHERE fixture_id=$1`, unknownFixture)
	if unknownServingRows != 0 {
		t.Fatalf("repaired unknown-season duplicate remains in serving read model: %d", unknownServingRows)
	}
	ambiguousResolutions := queryInt(t, pool, `SELECT count(*) FROM football.fixture_identity_resolutions
		WHERE member_fixture_id=$1 AND active AND resolution_version='UnknownSeasonProviderFixtureV1'`,
		ambiguousMember)
	if ambiguousResolutions != 0 {
		t.Fatalf("ambiguous unknown-season fixture was resolved %d times", ambiguousResolutions)
	}
	repaired = queryInt(t, pool, `SELECT football.reconcile_unknown_season_fixtures()`)
	if repaired != 0 {
		t.Fatalf("repair was not idempotent: second call repaired %d fixtures", repaired)
	}
}

func mustExec(t *testing.T, pool *pgxpool.Pool, query string, args ...any) {
	t.Helper()
	if _, err := pool.Exec(context.Background(), query, args...); err != nil {
		t.Fatal(err)
	}
}

func queryInt(t *testing.T, pool *pgxpool.Pool, query string, args ...any) int {
	t.Helper()
	var value int
	if err := pool.QueryRow(context.Background(), query, args...).Scan(&value); err != nil {
		t.Fatal(err)
	}
	return value
}

func queryString(t *testing.T, pool *pgxpool.Pool, query string, args ...any) string {
	t.Helper()
	var value string
	if err := pool.QueryRow(context.Background(), query, args...).Scan(&value); err != nil {
		t.Fatal(err)
	}
	return value
}

func seedFixtureRepairSource(t *testing.T, pool *pgxpool.Pool) (string, string) {
	t.Helper()
	ctx := context.Background()
	var providerID, snapshotID string
	if err := pool.QueryRow(ctx, `INSERT INTO football.providers(code,name,source_type)
		VALUES('fixture_repair_test','Fixture repair test','manual')
		ON CONFLICT(code) DO UPDATE SET name=EXCLUDED.name RETURNING id::text`).Scan(&providerID); err != nil {
		t.Fatal(err)
	}
	admitTestProvider(t, pool, "fixture_repair_test")
	identity := fmt.Sprintf("unknown-season-repair-%d", time.Now().UnixNano())
	if err := pool.QueryRow(ctx, `INSERT INTO football.source_snapshots(
		provider_id,source_identity,source_revision,acquired_at,manifest_path,manifest_sha256,status)
		VALUES($1,$2,'1',now(),$3,repeat('a',64),'validated') RETURNING id::text`,
		providerID, identity, "fixture-repair/"+identity+".json").Scan(&snapshotID); err != nil {
		t.Fatal(err)
	}
	return providerID, snapshotID
}

func seedFixtureRepairMapping(t *testing.T, pool *pgxpool.Pool, providerID, snapshotID, providerMatchID, fixtureID string) {
	t.Helper()
	_, err := pool.Exec(context.Background(), `INSERT INTO football.match_provider_mappings(
		match_id,provider_id,provider_match_id,first_seen_at,last_seen_at,mapping_method,
		mapping_confidence,source_snapshot_id)
		VALUES($1,$2,$3,now(),now(),'manual',1,$4)`, fixtureID, providerID, providerMatchID, snapshotID)
	if err != nil {
		t.Fatal(err)
	}
}

func seedFixtureRepairObservation(t *testing.T, pool *pgxpool.Pool, snapshotID, semantic, providerMatchID, providerCompetitionID, fixtureID string, kickoff time.Time) {
	t.Helper()
	_, err := pool.Exec(context.Background(), `INSERT INTO football.product_provider_fixture_observations(
		semantic_sha256,provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
		source_snapshot_id,kickoff_at,canonical_status,provider_status,observed_at,stale_after,last_fetched_at)
		VALUES(encode(sha256(convert_to($1,'UTF8')),'hex'), 'fixture_repair_test', $2, $3, $4,
		$5, $6, 'SCHEDULED', 'scheduled', now(), now()+interval '3 minutes', now())`,
		semantic, providerMatchID, providerCompetitionID, fixtureID, snapshotID, kickoff)
	if err != nil {
		t.Fatal(err)
	}
}

func setServingCompetitionGeography(t *testing.T, pool *pgxpool.Pool, competition string) {
	t.Helper()
	_, err := pool.Exec(context.Background(), `UPDATE football.product_competitions
		SET country='Unknown Season Filter Test', geographic_scope='Unknown Season Filter Test'
		WHERE competition_id=$1`, competition)
	if err != nil {
		t.Fatal(err)
	}
}

func setServingCompetitionUnknownSeason(t *testing.T, pool *pgxpool.Pool, competition string) {
	t.Helper()
	_, err := pool.Exec(context.Background(), `UPDATE football.product_competitions SET season_label='  uNkNoWn  '
		WHERE competition_id=$1`, competition)
	if err != nil {
		t.Fatal(err)
	}
}

func assertFixtureHTTPFiltersUnknownSeason(t *testing.T, handler http.Handler, date, knownCompetition, knownFixture string) {
	t.Helper()
	fixtureResponse := httptest.NewRecorder()
	fixtureRequest := httptest.NewRequest(http.MethodGet, "/v1/fixtures?date="+date+"&country=Unknown%20Season%20Filter%20Test", nil)
	handler.ServeHTTP(fixtureResponse, fixtureRequest)
	if fixtureResponse.Code != http.StatusOK {
		t.Fatalf("fixtures status %d: %s", fixtureResponse.Code, fixtureResponse.Body)
	}
	var fixtures struct {
		Groups []FixtureGroup `json:"groups"`
	}
	if err := json.Unmarshal(fixtureResponse.Body.Bytes(), &fixtures); err != nil {
		t.Fatal(err)
	}
	if len(fixtures.Groups) != 1 || fixtures.Groups[0].Competition.ID != knownCompetition {
		t.Fatalf("unknown-season fixture group was returned: %+v", fixtures.Groups)
	}
	if len(fixtures.Groups[0].Fixtures) != 1 || fixtures.Groups[0].Fixtures[0].ID != knownFixture {
		t.Fatalf("unknown-season fixture was returned: %+v", fixtures.Groups[0].Fixtures)
	}
}

func assertCompetitionHTTPFiltersUnknownSeason(t *testing.T, handler http.Handler, knownCompetition string) {
	t.Helper()
	competitionResponse := httptest.NewRecorder()
	competitionRequest := httptest.NewRequest(http.MethodGet, "/v1/competitions?country=Unknown%20Season%20Filter%20Test", nil)
	handler.ServeHTTP(competitionResponse, competitionRequest)
	if competitionResponse.Code != http.StatusOK {
		t.Fatalf("competitions status %d: %s", competitionResponse.Code, competitionResponse.Body)
	}
	var competitions struct {
		Competitions []Competition `json:"competitions"`
	}
	if err := json.Unmarshal(competitionResponse.Body.Bytes(), &competitions); err != nil {
		t.Fatal(err)
	}
	if len(competitions.Competitions) != 1 || competitions.Competitions[0].ID != knownCompetition {
		t.Fatalf("unknown-season competition was returned: %+v", competitions.Competitions)
	}
}

func seedFixtureForSeason(t *testing.T, pool *pgxpool.Pool, competition, home, away, season string, kickoff time.Time) string {
	t.Helper()
	ctx := context.Background()
	var fixture string
	if err := pool.QueryRow(ctx, `INSERT INTO football.matches(competition_id,season_id)
		VALUES($1,$2) RETURNING id::text`, competition, season).Scan(&fixture); err != nil {
		t.Fatal(err)
	}
	if _, err := pool.Exec(ctx, `INSERT INTO football.product_fixtures(
		fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,forecast_availability,updated_at)
		VALUES($1,$2,$3,$4,$5,'SCHEDULED','SOURCE_DATA_INCOMPLETE',now())`, fixture, competition, home, away, kickoff); err != nil {
		t.Fatal(err)
	}
	return fixture
}

func seedServingFixtureIdentities(t *testing.T, pool *pgxpool.Pool, name string) (string, string, string, string) {
	t.Helper()
	ctx := context.Background()
	var competition, home, away, season string
	err := pool.QueryRow(ctx, `WITH c AS (INSERT INTO football.competitions DEFAULT VALUES RETURNING id),
		h AS (INSERT INTO football.teams DEFAULT VALUES RETURNING id),
		a AS (INSERT INTO football.teams DEFAULT VALUES RETURNING id),
		s AS (INSERT INTO football.seasons(competition_id) SELECT id FROM c RETURNING id)
		SELECT c.id::text,h.id::text,a.id::text,s.id::text FROM c,h,a,s`).Scan(&competition, &home, &away, &season)
	if err != nil {
		t.Fatal(err)
	}
	_, err = pool.Exec(ctx, `INSERT INTO football.product_competitions(
		competition_id,name,country,continent,competition_type,season_label,
		availability_status,source_roles,updated_at,geographic_scope)
		VALUES($1,$2,'Test','Test','CUP','2026','SOURCE_DATA_INCOMPLETE','{}',now(),'Test')`, competition, name)
	if err != nil {
		t.Fatal(err)
	}
	for _, team := range []string{home, away} {
		_, err = pool.Exec(ctx, `INSERT INTO football.product_teams(team_id,name,updated_at) VALUES($1,'Club',now())`, team)
		if err != nil {
			t.Fatal(err)
		}
	}
	return competition, home, away, season
}

func seedServingFixtureRepresentatives(t *testing.T, pool *pgxpool.Pool, competition, home, away, season, date string) (time.Time, []string) {
	t.Helper()
	ctx := context.Background()
	day, err := time.Parse("2006-01-02", date)
	if err != nil {
		t.Fatal(err)
	}
	start := day.Add(-time.Hour) // Africa/Lagos midnight.
	ids := make([]string, 5)
	for index := range ids {
		err = pool.QueryRow(ctx, `INSERT INTO football.matches(competition_id,season_id) VALUES($1,$2) RETURNING id::text`, competition, season).Scan(&ids[index])
		if err != nil {
			t.Fatal(err)
		}
		_, err = pool.Exec(ctx, `INSERT INTO football.product_fixtures(
			fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,forecast_availability,updated_at)
			VALUES($1,$2,$3,$4,$5,'SCHEDULED','SOURCE_DATA_INCOMPLETE',now())`, ids[index], competition, home, away, start.Add([]time.Duration{0, 0, 0, 23 * time.Hour, 24 * time.Hour}[index]))
		if err != nil {
			t.Fatal(err)
		}
	}
	// The third row matches by teams and kickoff but has no accepted merge decision.
	_, err = pool.Exec(ctx, `INSERT INTO football.fixture_identity_resolutions(
		canonical_real_fixture_id,member_fixture_id,representative_fixture_id,resolution_status,
		resolution_reason,evidence_json,evidence_sha256,resolution_version,created_at)
		VALUES($1,$2,$1,'DUPLICATE_RESOLVED','Reviewed native fixture IDs','{}',repeat('a',64),'operator-review:test',now())`, ids[1], ids[0])
	if err != nil {
		t.Fatal(err)
	}
	return start, ids
}

func assertServingRepresentatives(t *testing.T, store *PostgresProductStore, filters FixtureFilters, ids []string) {
	t.Helper()
	groups, err := store.Fixtures(context.Background(), filters)
	if err != nil {
		t.Fatal(err)
	}
	if len(groups) != 1 || len(groups[0].Fixtures) != len(ids) {
		t.Fatalf("expected one group with %d representatives, got %+v", len(ids), groups)
	}
	for index, fixture := range groups[0].Fixtures {
		if fixture.ID != ids[index] {
			t.Fatalf("unstable representative ordering: %s", fixture.ID)
		}
	}
}

func TestServingDatabaseRequiresFixtureServingView(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	for _, view := range []string{"product_serving_fixtures", "product_visible_fixtures"} {
		if _, err := pool.Exec(ctx, `ALTER VIEW football.`+view+` RENAME TO unavailable_fixture_serving`); err != nil {
			t.Fatal(err)
		}
		readiness := NewDependencyReadiness(Config{RedisAddress: protocolListener(t, "+PONG\r\n"), DependencyTimeout: time.Second}, pool)
		missing := readiness.Ready(ctx)
		if _, err := pool.Exec(ctx, `ALTER VIEW football.unavailable_fixture_serving RENAME TO `+view); err != nil {
			t.Fatal(err)
		}
		if missing == nil {
			t.Fatalf("missing %s accepted as ready", view)
		}
	}
}

// TestServingDatabaseFixtureLifecycleAndScoreAvailability runs the fixture-list
// query with both the result-recovery and the live-score coverage joins: live,
// missing-score, overdue, finished and recovered fixtures each get one consistent
// explanation, and nothing past the in-play window carries score_availability.
func TestServingDatabaseFixtureLifecycleAndScoreAvailability(t *testing.T) {
	pool := servingDatabasePool(t)
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Lifecycle and score")
	now := time.Now().UTC().Truncate(time.Minute)
	cases := []struct {
		name      string
		after     time.Duration
		update    string
		state     string
		blocker   string
		available string
	}{
		{"live with a score", 30 * time.Minute, `status='LIVE',home_score=1,away_score=0`, "LIVE", "", ScoreAvailable},
		{"live missing its score", 40 * time.Minute, `status='HALF_TIME'`, "LIVE", "", ScoreSourceNotCovered},
		{"suspended missing its score", time.Hour, `status='SUSPENDED'`, "AWAITING_RESULT", "", ScoreSourceNotCovered},
		{"overdue LIVE", 6 * time.Hour, `status='LIVE'`, "RECOVERY_BLOCKED", "SOURCE_UNAVAILABLE", ""},
		{"finished", 2 * time.Hour, `status='FINISHED',home_score=2,away_score=2,result_score_basis='REGULATION_90'`, "FINISHED", "", ""},
		{"recovered", 30 * time.Hour, `status='FINISHED',home_score=3,away_score=1,result_score_basis='REGULATION_90'`, "FINISHED", "", ""},
		{"upcoming", -2 * time.Hour, `status='SCHEDULED'`, "UPCOMING", "", ""},
	}
	ids := map[string]int{}
	for index, item := range cases {
		fixtureID := seedFixtureForSeason(t, pool, competition, home, away, season, now.Add(-item.after))
		mustExec(t, pool, `UPDATE football.product_fixtures SET identity_status='VERIFIED',`+item.update+` WHERE fixture_id=$1`, fixtureID)
		ids[fixtureID] = index
	}
	store := NewPostgresProductStore(pool)
	groups, err := store.Fixtures(context.Background(), FixtureFilters{Start: now.Add(-31 * time.Hour), End: now.Add(3 * time.Hour), CompetitionID: competition})
	if err != nil {
		t.Fatal(err)
	}
	if len(groups) != 1 || len(groups[0].Fixtures) != len(cases) {
		t.Fatalf("unexpected fixtures: %+v", groups)
	}
	for _, fixture := range groups[0].Fixtures {
		item := cases[ids[fixture.ID]]
		if fixture.LifecycleState != item.state || fixture.RecoveryBlocker != item.blocker || fixture.ScoreAvailability != item.available {
			t.Errorf("%s: got %q/%q/%q want %q/%q/%q", item.name, fixture.LifecycleState, fixture.RecoveryBlocker,
				fixture.ScoreAvailability, item.state, item.blocker, item.available)
		}
	}
}

func TestServingDatabaseFixtureKeepsExhaustedProviderWindowReason(t *testing.T) {
	pool := servingDatabasePool(t)
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Expired provider window")
	kickoff := time.Now().UTC().Truncate(time.Minute).Add(-15 * 24 * time.Hour)
	fixtureID := seedFixtureForSeason(t, pool, competition, home, away, season, kickoff)
	mustExec(t, pool, `UPDATE football.product_fixtures SET identity_status='VERIFIED',status='LIVE' WHERE fixture_id=$1`, fixtureID)
	provider := queryString(t, pool, `INSERT INTO football.providers(code,name,source_type)
		VALUES ('api_football','API-Football','http_api')
		ON CONFLICT(code) DO UPDATE SET name=EXCLUDED.name RETURNING id::text`)
	admitTestProvider(t, pool, "api_football")
	snapshot := queryString(t, pool, `INSERT INTO football.source_snapshots(
		provider_id,source_identity,source_revision,acquired_at,manifest_path,manifest_sha256,status)
		VALUES ($1,$2,'1',now(),'window-fixture.json',repeat('a',64),'validated') RETURNING id::text`, provider, fixtureID)
	seedFixtureRepairMapping(t, pool, provider, snapshot, fixtureID, fixtureID)
	mustExec(t, pool, `INSERT INTO football.product_result_recovery_state(
		fixture_id,provider_code,purpose,outcome,first_checked_at,last_checked_at,next_check_at,detail)
		VALUES ($1,'api_football','RECOVERY','RESULT_UNAVAILABLE',now(),now(),'infinity',
		'PROVIDER_UNAVAILABLE: OUTSIDE_PROVIDER_DATE_WINDOW')`, fixtureID)

	store := NewPostgresProductStore(pool)
	groups, err := store.Fixtures(context.Background(), FixtureFilters{
		Start: kickoff.Add(-time.Minute), End: kickoff.Add(time.Minute), CompetitionID: competition,
	})
	if err != nil {
		t.Fatal(err)
	}
	if len(groups) != 1 || len(groups[0].Fixtures) != 1 {
		t.Fatalf("unexpected fixture result: %+v", groups)
	}
	fixture := groups[0].Fixtures[0]
	if fixture.LifecycleState != "RECOVERY_BLOCKED" || fixture.RecoveryBlocker != "PROVIDER_RESTRICTED" {
		t.Errorf("got %q/%q, want RECOVERY_BLOCKED/PROVIDER_RESTRICTED", fixture.LifecycleState, fixture.RecoveryBlocker)
	}
}

// TestServingDatabasePlacesDateOnlyFixturesOnTheirDate: a fixture known only by its
// date is stored at the end of that UTC day. It is not an instant: in a zone ahead
// of UTC it must not move to the next local day (#910).
func TestServingDatabasePlacesDateOnlyFixturesOnTheirDate(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Date-only kickoffs")
	var fixture string
	if err := pool.QueryRow(ctx, `INSERT INTO football.matches(competition_id,season_id) VALUES($1,$2) RETURNING id::text`, competition, season).Scan(&fixture); err != nil {
		t.Fatal(err)
	}
	mustExec(t, pool, `INSERT INTO football.product_fixtures(
		fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,forecast_availability,updated_at)
		VALUES($1,$2,$3,$4,'2025-08-16 23:59:59.999999+00','SCHEDULED','SOURCE_DATA_INCOMPLETE',now())`,
		fixture, competition, home, away)
	store := NewPostgresProductStore(pool)
	for _, zone := range []string{"UTC", "Africa/Lagos", "Asia/Tokyo", "Pacific/Kiritimati", "America/New_York"} {
		location, err := time.LoadLocation(zone)
		if err != nil {
			t.Fatal(err)
		}
		for date, want := range map[string]int{"2025-08-15": 0, "2025-08-16": 1, "2025-08-17": 0} {
			day, _ := time.Parse(time.DateOnly, date)
			filters := FixtureFilters{CompetitionID: competition}
			filters.setMatchday(day, location)
			groups, err := store.Fixtures(ctx, filters)
			if err != nil {
				t.Fatal(err)
			}
			got := 0
			for _, group := range groups {
				got += len(group.Fixtures)
			}
			if got != want {
				t.Errorf("%s %s: %d fixtures, want %d", zone, date, got, want)
			}
		}
	}
}

func TestServingDatabaseFixtureForecastSupersessionAndInterpretation(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Forecast supersession")
	kickoff := time.Date(2031, time.March, 10, 15, 0, 0, 0, time.UTC)
	fixtureID := seedFixtureForSeason(t, pool, competition, home, away, season, kickoff)
	mustExec(t, pool, `UPDATE football.product_fixtures SET identity_status='VERIFIED', forecast_availability='FORECAST_AVAILABLE' WHERE fixture_id=$1`, fixtureID)

	oldForecastID := "11111111-1111-4111-8111-111111111111"
	newForecastID := "22222222-2222-4222-8222-222222222222"
	oldCreated := kickoff.Add(-4 * time.Hour)
	newCreated := kickoff.Add(-2 * time.Hour)

	mustExec(t, pool, `
		INSERT INTO football.product_forecasts(
			forecast_id, semantic_sha256, fixture_id, model_label, model_algorithm_version,
			model_artifact_sha256, created_at, football_cutoff, knowledge_cutoff, knowledge_mode,
			forecast_horizon, predictive_input_snapshot_sha256, context_snapshot_sha256,
			revision_reason_codes, new_information_ids,
			expected_home_goals, expected_away_goals, probabilities, score_matrix,
			payload_sha256, publication_mode
		) VALUES (
			$1, repeat('1', 64), $2, 'MVP_FORECAST', 'v1',
			repeat('a', 64), $3, $3, $3, 'bitemporal',
			'24H', repeat('b', 64), repeat('c', 64),
			'[]'::jsonb, '[]'::jsonb,
			1.2, 1.1, '{"home":0.40,"draw":0.30,"away":0.30}'::jsonb, '[[0.1]]'::jsonb,
			repeat('d', 64), 'MVP_OWNER_AUTHORIZED'
		)`, oldForecastID, fixtureID, oldCreated)

	mustExec(t, pool, `
		INSERT INTO football.product_forecasts(
			forecast_id, semantic_sha256, fixture_id, model_label, model_algorithm_version,
			model_artifact_sha256, created_at, football_cutoff, knowledge_cutoff, knowledge_mode,
			forecast_horizon, supersedes_forecast_id, predictive_input_snapshot_sha256, context_snapshot_sha256,
			revision_reason_codes, new_information_ids,
			expected_home_goals, expected_away_goals, probabilities, score_matrix,
			payload_sha256, publication_mode
		) VALUES (
			$1, repeat('2', 64), $2, 'MVP_FORECAST', 'v1',
			repeat('a', 64), $3, $3, $3, 'bitemporal',
			'6H', $4, repeat('e', 64), repeat('f', 64),
			'[]'::jsonb, '[]'::jsonb,
			2.2, 0.6, '{"home":0.85,"draw":0.10,"away":0.05}'::jsonb, '[[0.1]]'::jsonb,
			repeat('0', 64), 'MVP_OWNER_AUTHORIZED'
		)`, newForecastID, fixtureID, newCreated, oldForecastID)

	workID := "33333333-3333-4333-8333-333333333333"
	tx, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO football.work_items(
			work_id, work_type, semantic_key, input_hash, state, priority, available_at,
			max_attempts, retry_base_seconds, retry_cap_seconds, retry_multiplier, dependencies_sealed
		) VALUES (
			$1::uuid, 'READ_MODEL_PROJECTION', $2, repeat('1', 64), 'PENDING', 1, now(),
			3, 1.0, 10.0, 2.0, false
		)`, workID, "test-interp-"+workID); err != nil {
		_ = tx.Rollback(ctx)
		t.Fatal(err)
	}
	if _, err := tx.Exec(ctx, `UPDATE football.work_items SET dependencies_sealed = true WHERE work_id = $1::uuid`, workID); err != nil {
		_ = tx.Rollback(ctx)
		t.Fatal(err)
	}
	if err := tx.Commit(ctx); err != nil {
		t.Fatal(err)
	}

	insertReport := func(fp string, registeredAt time.Time, marketsJSON string) {
		inputJSON := fmt.Sprintf(
			`{"report_kind":"INTERPRETATION","scope_id":%q,"horizon":"LATEST","source_fingerprint":%q,"policy_version":"pre-match-revisions-v2","code_commit_sha":%q,"dependency_lock_sha256":%q}`,
			newForecastID, fp, strings.Repeat("a", 40), strings.Repeat("b", 64),
		)
		mustExec(t, pool, `
			INSERT INTO football.product_read_reports(
				input_sha256, work_id, report_kind, scope_id, horizon, source_fingerprint,
				source_observed_at, input_bytes, record_bytes, record_sha256, registered_at
			) VALUES (
				encode(sha256(convert_to($1::text, 'UTF8')), 'hex'),
				$2::uuid, 'INTERPRETATION', $3::uuid, 'LATEST', $4::text,
				$5, convert_to($1::text, 'UTF8'), convert_to($6::text, 'UTF8'),
				encode(sha256(convert_to($6::text, 'UTF8')), 'hex'),
				$7
			)`, inputJSON, workID, newForecastID, fp, newCreated, marketsJSON, registeredAt)
	}
	// Insert an older and a newer INTERPRETATION/LATEST report for the newer forecast.
	insertReport(strings.Repeat("1", 64), newCreated.Add(time.Minute), `{"markets":[]}`)
	latestInterp := `{"markets":[{"market_id":"DOUBLE_CHANCE","group":"MATCH_RESULT","label":"Double Chance","selections":[{"key":"HOME_OR_DRAW","label":"1X","probability":0.95,"exact":true}]}]}`
	insertReport(strings.Repeat("2", 64), newCreated.Add(2*time.Minute), latestInterp)

	store := NewPostgresProductStore(pool)
	eligible, err := store.loadEligibleFixtureForecasts(ctx, pool, []string{fixtureID})
	if err != nil {
		t.Fatalf("loadEligibleFixtureForecasts error: %v", err)
	}
	recs := eligible[fixtureID]
	if len(recs) != 1 {
		t.Fatalf("expected 1 non-superseded forecast, got %d: %+v", len(recs), recs)
	}
	if recs[0].ForecastID != newForecastID {
		t.Fatalf("got forecast %s, want %s (non-superseded)", recs[0].ForecastID, newForecastID)
	}
	if string(recs[0].Interpretation) != latestInterp {
		t.Fatalf("got interpretation %s, want latest %s", string(recs[0].Interpretation), latestInterp)
	}

	// Verify FixtureSnapshot succeeds with SET LOCAL jit = off and attaches HighProbabilityMarkets.
	filters := FixtureFilters{CompetitionID: competition}
	filters.setMatchday(kickoff, time.UTC)
	groups, checkpoint, err := store.FixtureSnapshot(ctx, filters, []string{"fixtures:2031-03-10"})
	if err != nil {
		t.Fatalf("FixtureSnapshot error: %v", err)
	}
	if checkpoint == "" || len(groups) != 1 || len(groups[0].Fixtures) != 1 {
		t.Fatalf("unexpected FixtureSnapshot result: checkpoint=%q groups=%+v", checkpoint, groups)
	}
	fix := groups[0].Fixtures[0]
	if fix.Forecast == nil || fix.Forecast.ID != newForecastID {
		t.Fatalf("expected latest forecast %s on fixture, got %+v", newForecastID, fix.Forecast)
	}
	if fix.HighProbabilityMarkets == nil || fix.HighProbabilityMarkets.QualifyingCount != 1 {
		t.Fatalf("expected HighProbabilityMarkets QualifyingCount=1 from latest interpretation, got %+v", fix.HighProbabilityMarkets)
	}
}
