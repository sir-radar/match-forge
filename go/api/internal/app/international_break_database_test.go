package app

import (
	"context"
	"fmt"
	"maps"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// breakLeague seeds one competition with fixtures before, during and on the
// return weekend of the November 2026 men's window.
type breakLeague struct {
	name     string
	league   bool
	code     string // football_data_uk or football_data_org code; empty for none
	provider string
	official string // official-source gender for a crosswalked scope; empty for none
	before   []string
	during   []string
	weekend  []string
}

func TestServingDatabaseInternationalBreakEvidence(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	suffix := fmt.Sprintf("%d", time.Now().UnixNano())
	snapshots := map[string][2]string{}
	for _, provider := range []string{"football_data_uk", "football_data_org"} {
		providerID, snapshotID := seedBreakProvider(t, pool, provider, suffix)
		snapshots[provider] = [2]string{providerID, snapshotID}
	}
	leagues := []breakLeague{
		{name: "Men returning", league: true, provider: "football_data_uk", code: "E0",
			before: []string{"SCHEDULED", "FINISHED"}, during: []string{"POSTPONED"}, weekend: []string{"SCHEDULED", "SCHEDULED"}},
		{name: "Men official", league: true, official: "MEN",
			before: []string{"FINISHED"}, weekend: []string{"SCHEDULED"}},
		{name: "Women official", league: true, official: "WOMEN",
			before: []string{"FINISHED"}, weekend: []string{"SCHEDULED"}},
		{name: "Women unclassified", league: true,
			before: []string{"FINISHED"}, weekend: []string{"SCHEDULED"}},
		{name: "Men playing through", league: true, provider: "football_data_uk", code: "E2",
			before: []string{"FINISHED"}, during: []string{"FINISHED"}, weekend: []string{"SCHEDULED"}},
		{name: "Men postponed return", league: true, provider: "football_data_uk", code: "SP1",
			before: []string{"FINISHED"}, weekend: []string{"POSTPONED", "CANCELLED"}},
		{name: "Men off season", league: true, provider: "football_data_uk", code: "D1",
			weekend: []string{"SCHEDULED"}},
		{name: "Champions League", league: true, provider: "football_data_org", code: "CL",
			before: []string{"FINISHED"}, weekend: []string{"SCHEDULED"}},
		{name: "Men cup", league: false, provider: "football_data_uk", code: "E1",
			before: []string{"FINISHED"}, weekend: []string{"SCHEDULED"}},
	}
	ids := map[string]string{}
	for _, league := range leagues {
		ids[league.name] = seedBreakLeague(t, pool, league, snapshots, suffix)
	}

	lagos, _ := time.LoadLocation("Africa/Lagos")
	window := internationalWindow{start: civil("2026-11-09"), end: civil("2026-11-17")}
	returns, err := NewPostgresProductStore(pool).MensClubReturns(ctx, evidenceQuery(window, lagos))
	if err != nil {
		t.Fatal(err)
	}
	got := map[string]int{}
	for _, item := range returns {
		for name, id := range ids {
			if item.CompetitionID == id {
				got[name] = item.Fixtures
			}
		}
	}
	// Women's, unclassified, playing-through, postponed-only, off-season,
	// international and cup competitions are all left out.
	want := map[string]int{"Men returning": 2, "Men official": 1}
	if !maps.Equal(got, want) {
		t.Fatalf("returning leagues %v, want %v", got, want)
	}
}

func seedBreakProvider(t *testing.T, pool *pgxpool.Pool, code, suffix string) (string, string) {
	t.Helper()
	ctx := context.Background()
	var providerID, snapshotID string
	if err := pool.QueryRow(ctx, `INSERT INTO football.providers(code,name,source_type)
		VALUES($1,$1,'manual') ON CONFLICT(code) DO UPDATE SET name=football.providers.name
		RETURNING id::text`, code).Scan(&providerID); err != nil {
		t.Fatal(err)
	}
	identity := "international-break-" + code + "-" + suffix
	if err := pool.QueryRow(ctx, `INSERT INTO football.source_snapshots(
		provider_id,source_identity,source_revision,acquired_at,manifest_path,manifest_sha256,status)
		VALUES($1,$2,'1',now(),$3,repeat('a',64),'validated') RETURNING id::text`,
		providerID, identity, "international-break/"+identity+".json").Scan(&snapshotID); err != nil {
		t.Fatal(err)
	}
	return providerID, snapshotID
}

func seedBreakLeague(t *testing.T, pool *pgxpool.Pool, league breakLeague, snapshots map[string][2]string, suffix string) string {
	t.Helper()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, league.name)
	if league.league {
		if _, err := pool.Exec(context.Background(), `UPDATE football.product_competitions SET competition_type='LEAGUE' WHERE competition_id=$1`, competition); err != nil {
			t.Fatal(err)
		}
	}
	if league.code != "" {
		seedBreakMapping(t, pool, competition, league.code, snapshots[league.provider])
	}
	if league.official != "" {
		seedBreakOfficialScope(t, pool, competition, league, suffix)
	}
	for _, phase := range []struct {
		statuses []string
		kickoff  time.Time
	}{
		{league.before, time.Date(2026, 11, 1, 15, 0, 0, 0, time.UTC)},
		{league.during, time.Date(2026, 11, 14, 15, 0, 0, 0, time.UTC)},
		{league.weekend, time.Date(2026, 11, 21, 15, 0, 0, 0, time.UTC)},
	} {
		for index, status := range phase.statuses {
			seedBreakFixture(t, pool, [4]string{competition, home, away, season}, status, phase.kickoff.Add(time.Duration(index)*time.Hour))
		}
	}
	return competition
}

func seedBreakMapping(t *testing.T, pool *pgxpool.Pool, competition, code string, provider [2]string) {
	t.Helper()
	ctx := context.Background()
	// Earlier runs on the same database leave a mapping for the code; close it.
	if _, err := pool.Exec(ctx, `UPDATE football.competition_provider_mappings SET valid_to=now()
		WHERE provider_id=$1 AND provider_competition_id=$2 AND valid_to IS NULL`, provider[0], code); err != nil {
		t.Fatal(err)
	}
	if _, err := pool.Exec(ctx, `INSERT INTO football.competition_provider_mappings(
		competition_id,provider_id,provider_competition_id,valid_from,first_seen_at,last_seen_at,
		mapping_method,mapping_confidence,source_snapshot_id)
		VALUES($1,$2,$3,now(),now(),now(),'explicit_crosswalk',1,$4)`, competition, provider[0], code, provider[1]); err != nil {
		t.Fatal(err)
	}
}

func seedBreakOfficialScope(t *testing.T, pool *pgxpool.Pool, competition string, league breakLeague, suffix string) {
	t.Helper()
	ctx := context.Background()
	publisher := "break_" + strings.ToLower(league.official) + "_" + suffix
	if _, err := pool.Exec(ctx, `INSERT INTO football.official_source_publishers(
		publisher_code,publisher_name,region,country_code,website,canonical_domain,origin)
		VALUES($1,$1,'EUROPE','GB','https://'||$2,$2,'ADMIN')`,
		publisher, strings.ReplaceAll(publisher, "_", "-")+".example"); err != nil {
		t.Fatal(err)
	}
	if _, err := pool.Exec(ctx, `INSERT INTO football.official_source_scopes(
		publisher_code,scope_code,name,url,status,reason_code,reason,competition_type,gender,age_category,
		competition_id,origin)
		VALUES($1,'league',$2,'https://example.test/league','INSPECTION_REQUIRED','TEST','Test scope',
		'LEAGUE',$3,'SENIOR',$4,'ADMIN')`, publisher, league.name, league.official, competition); err != nil {
		t.Fatal(err)
	}
}

// seedBreakFixture inserts one fixture for identities (competition, home, away, season).
func seedBreakFixture(t *testing.T, pool *pgxpool.Pool, identities [4]string, status string, kickoff time.Time) {
	t.Helper()
	fixture := seedFixtureForSeason(t, pool, identities[0], identities[1], identities[2], identities[3], kickoff)
	if _, err := pool.Exec(context.Background(), `UPDATE football.product_fixtures SET status=$2,
		home_score=CASE WHEN $2='FINISHED' THEN 1 END, away_score=CASE WHEN $2='FINISHED' THEN 0 END
		WHERE fixture_id=$1`, fixture, status); err != nil {
		t.Fatal(err)
	}
}
