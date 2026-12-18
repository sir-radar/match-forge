package app

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"time"
)

// RecommendedFixtureInput holds one canonical fixture and its existing High Probability Markets
// outputs, plus canonical/alias team names for exact bookmaker event matching.
type RecommendedFixtureInput struct {
	Competition               Competition
	Fixture                   Fixture
	HomeAliases               []string
	AwayAliases               []string
	QualifyingCount           int
	GlobalDefaultThresholdPct float64
	PolicyVersion             int64
	Markets                   []QualifyingMarketEntry
	Disputed                  bool
	PersistedSettlements      map[persistedSettlementKey]string
}

// RecommendedDayInput is the store-assembled day payload consumed by the Recommended selection engine.
type RecommendedDayInput struct {
	Date                      string
	Timezone                  string
	WindowStartUTC            time.Time
	WindowEndUTC              time.Time
	GlobalDefaultThresholdPct float64
	MinRecommendedOdds        float64
	PolicyVersion             int64
	TotalFixtures             int
	Fixtures                  []RecommendedFixtureInput
	SelectedSnapshots         []RecommendationDecisionSnapshot
}

type recommendedFixtureRow struct {
	competition Competition
	fixture     Fixture
}

// RecommendedDayData loads fixtures for the requested match day and evaluates their
// existing High Probability Markets using the single shared qualification engine.
func (store *PostgresProductStore) RecommendedDayData(
	ctx context.Context,
	filters FixtureFilters,
) (RecommendedDayInput, error) {
	phaseACtx, cancelPhaseA := context.WithCancel(ctx)
	defer cancelPhaseA()

	var (
		rows         []recommendedFixtureRow
		rowsErr      error
		policy       ThresholdPolicy
		catalogueMap map[string]MarketCatalogueEntry
		policyErr    error
	)

	var wgA sync.WaitGroup
	wgA.Add(2)
	go func() {
		defer wgA.Done()
		rows, rowsErr = store.loadRecommendedDayFixtures(phaseACtx, filters)
		if rowsErr != nil {
			cancelPhaseA()
		}
	}()
	go func() {
		defer wgA.Done()
		policy, _, catalogueMap, _, policyErr = store.loadThresholdPolicyAndCatalogue(phaseACtx, store.pool)
		if policyErr != nil {
			cancelPhaseA()
		}
	}()
	wgA.Wait()

	if rowsErr != nil {
		return RecommendedDayInput{}, rowsErr
	}
	if policyErr != nil {
		return RecommendedDayInput{}, policyErr
	}

	fixtureIDs := make([]string, 0, len(rows))
	finishedIDs := make([]string, 0)
	teamIDSet := make(map[string]struct{}, len(rows)*2)
	totalFixtures := len(rows)
	for _, row := range rows {
		fix := row.fixture
		if fix.Forecast == nil {
			continue
		}
		fixtureIDs = append(fixtureIDs, fix.ID)
		if fix.Status == "FINISHED" &&
			fix.ResultScoreBasis == "REGULATION_90" &&
			fix.HomeScore != nil &&
			fix.AwayScore != nil {
			finishedIDs = append(finishedIDs, fix.ID)
		}
		if fix.Home.ID != "" {
			teamIDSet[fix.Home.ID] = struct{}{}
		}
		if fix.Away.ID != "" {
			teamIDSet[fix.Away.ID] = struct{}{}
		}
	}

	out := RecommendedDayInput{
		WindowStartUTC:            filters.Start.UTC(),
		WindowEndUTC:              filters.End.UTC(),
		GlobalDefaultThresholdPct: policy.GlobalDefaultPct,
		MinRecommendedOdds:        policy.MinRecommendedOdds,
		PolicyVersion:             policy.PolicyVersion,
		TotalFixtures:             totalFixtures,
		Fixtures:                  []RecommendedFixtureInput{},
	}
	if len(fixtureIDs) == 0 {
		return out, nil
	}

	teamIDs := make([]string, 0, len(teamIDSet))
	for id := range teamIDSet {
		teamIDs = append(teamIDs, id)
	}

	phaseBCtx, cancelPhaseB := context.WithCancel(ctx)
	defer cancelPhaseB()

	var (
		forecastsByFixture map[string][]eligibleForecastRecord
		forecastsErr       error
		disputedByID       map[string]bool
		disputedErr        error
		persistedByFixture map[string]map[persistedSettlementKey]string
		persistedErr       error
		aliasesByTeam      map[string][]string
		aliasesErr         error
		selectedSnapshots  []RecommendationDecisionSnapshot
		snapshotsErr       error
	)

	var wgB sync.WaitGroup
	wgB.Add(5)
	go func() {
		defer wgB.Done()
		forecastsByFixture, forecastsErr = store.loadEligibleFixtureForecasts(phaseBCtx, store.pool, fixtureIDs)
		if forecastsErr != nil {
			cancelPhaseB()
		}
	}()
	go func() {
		defer wgB.Done()
		disputedByID, disputedErr = store.loadDisputedFixtureIDs(phaseBCtx, store.pool, finishedIDs)
		if disputedErr != nil {
			cancelPhaseB()
		}
	}()
	go func() {
		defer wgB.Done()
		persistedByFixture, persistedErr = store.loadPersistedHighProbabilitySettlements(phaseBCtx, store.pool, fixtureIDs)
		if persistedErr != nil {
			cancelPhaseB()
		}
	}()
	go func() {
		defer wgB.Done()
		aliasesByTeam, aliasesErr = store.loadCanonicalTeamAliases(phaseBCtx, teamIDs)
		if aliasesErr != nil {
			cancelPhaseB()
		}
	}()
	go func() {
		defer wgB.Done()
		selectedSnapshots, snapshotsErr = store.loadSelectedDecisionSnapshots(phaseBCtx, fixtureIDs)
		if snapshotsErr != nil {
			cancelPhaseB()
		}
	}()
	wgB.Wait()

	if forecastsErr != nil {
		return RecommendedDayInput{}, forecastsErr
	}
	if disputedErr != nil {
		return RecommendedDayInput{}, disputedErr
	}
	if persistedErr != nil {
		return RecommendedDayInput{}, persistedErr
	}
	if aliasesErr != nil {
		return RecommendedDayInput{}, aliasesErr
	}
	if snapshotsErr != nil {
		return RecommendedDayInput{}, snapshotsErr
	}

	for _, row := range rows {
		fix := row.fixture
		if fix.Forecast == nil {
			continue
		}
		recs := forecastsByFixture[fix.ID]
		if len(recs) == 0 {
			continue
		}
		entries, distinctCount := evaluateHighProbabilityMarkets(
			recs, policy, catalogueMap, fix.Home.Name, fix.Away.Name,
		)
		if distinctCount == 0 || len(entries) == 0 {
			continue
		}
		entries, _ = ResolveHighProbabilitySettlements(
			entries,
			persistedByFixture[fix.ID],
			fixtureSettlementContext{
				Status:           fix.Status,
				HomeScore:        fix.HomeScore,
				AwayScore:        fix.AwayScore,
				ResultScoreBasis: fix.ResultScoreBasis,
				Disputed:         disputedByID[fix.ID],
				HomeTeamName:     fix.Home.Name,
				AwayTeamName:     fix.Away.Name,
			},
		)

		homeAliases := append([]string{fix.Home.Name}, aliasesByTeam[fix.Home.ID]...)
		awayAliases := append([]string{fix.Away.Name}, aliasesByTeam[fix.Away.ID]...)
		out.Fixtures = append(out.Fixtures, RecommendedFixtureInput{
			Competition:               row.competition,
			Fixture:                   fix,
			HomeAliases:               homeAliases,
			AwayAliases:               awayAliases,
			QualifyingCount:           distinctCount,
			GlobalDefaultThresholdPct: policy.GlobalDefaultPct,
			PolicyVersion:             policy.PolicyVersion,
			Markets:                   entries,
			Disputed:                  disputedByID[fix.ID],
			PersistedSettlements:      persistedByFixture[fix.ID],
		})
	}
	out.SelectedSnapshots = selectedSnapshots

	return out, nil
}

func (store *PostgresProductStore) loadRecommendedDayFixtures(
	ctx context.Context,
	filters FixtureFilters,
) ([]recommendedFixtureRow, error) {
	relation, err := fixtureServingRelation(ctx, store.pool)
	if err != nil {
		return nil, err
	}
	query := `
		SELECT pc.competition_id::text, pc.name, COALESCE(pc.geographic_scope, pc.country), pc.continent, pc.division,
		       pc.competition_type, pc.season_label, pc.fixtures_available,
		       pc.results_available, pc.standings_available, pc.h2h_available,
		       pc.forecast_available, pc.xg_available, pc.team_stats_available,
		       pc.availability_status, pc.source_roles,
		       pf.fixture_id::text, pf.kickoff_at, pf.status,
		       ht.team_id::text, ht.name, ht.crest_url,
		       at.team_id::text, at.name, at.crest_url,
		       pf.home_score, pf.away_score, pf.result_score_basis, pf.venue, pf.round_name,
		       CASE WHEN forecast.forecast_id IS NULL AND pf.forecast_availability = 'FORECAST_AVAILABLE'
		            THEN 'SOURCE_DATA_INCOMPLETE'
		            ELSE pf.forecast_availability
		       END AS forecast_availability,
		       forecast.forecast_id::text, forecast.expected_home_goals,
		       forecast.expected_away_goals, forecast.probabilities
		FROM ` + relation + ` pf
		JOIN football.product_competitions pc ON pc.competition_id = pf.competition_id
		JOIN football.product_teams ht ON ht.team_id = pf.home_team_id
		JOIN football.product_teams at ON at.team_id = pf.away_team_id
		LEFT JOIN LATERAL (
			SELECT f.forecast_id, f.expected_home_goals, f.expected_away_goals, f.probabilities
			FROM football.product_prematch_forecasts f
			WHERE f.fixture_id = pf.fixture_id
			ORDER BY f.created_at DESC, f.forecast_id DESC
			LIMIT 1
		) forecast ON true
		WHERE ((pf.kickoff_at >= $1 AND pf.kickoff_at < $2
		        AND to_char(pf.kickoff_at AT TIME ZONE 'UTC','HH24:MI:SS.US') <> '23:59:59.999999'
		        /*DAY_WINDOWS*/)
		       OR pf.kickoff_at = $3::timestamptz)
		  AND NULLIF(lower(btrim(pc.season_label)), '') <> 'unknown'
		  AND pf.visibility_status = 'SERVED'
		ORDER BY pc.continent, COALESCE(pc.geographic_scope, pc.country), pc.name, pf.kickoff_at, pf.fixture_id
	`
	args, windowClause := fixtureDayArgs(filters)
	query = strings.Replace(query, "/*DAY_WINDOWS*/", windowClause, 1)

	rows, err := store.pool.Query(ctx, query, args...)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	result := make([]recommendedFixtureRow, 0)
	now := time.Now()
	for rows.Next() {
		row, err := scanRecommendedFixtureRow(rows, now)
		if err != nil {
			return nil, err
		}
		result = append(result, row)
	}
	if err := validateFixtureRoute(ctx, store.pool, relation, rows.Err()); err != nil {
		return nil, err
	}
	if len(result) > 0 {
		groupIdxByComp := make(map[string]int, len(result))
		groups := make([]FixtureGroup, 0)
		rowToGroup := make([]struct{ g, f int }, len(result))
		for i, item := range result {
			gi, ok := groupIdxByComp[item.competition.ID]
			if !ok {
				gi = len(groups)
				groupIdxByComp[item.competition.ID] = gi
				groups = append(groups, FixtureGroup{Competition: item.competition})
			}
			fi := len(groups[gi].Fixtures)
			groups[gi].Fixtures = append(groups[gi].Fixtures, item.fixture)
			rowToGroup[i] = struct{ g, f int }{g: gi, f: fi}
		}
		if err := store.attachFixtureStandings(ctx, store.pool, groups); err != nil {
			return nil, err
		}
		for i, loc := range rowToGroup {
			result[i].fixture.Home = groups[loc.g].Fixtures[loc.f].Home
			result[i].fixture.Away = groups[loc.g].Fixtures[loc.f].Away
		}
	}
	return result, nil
}

func scanRecommendedFixtureRow(row interface{ Scan(...any) error }, now time.Time) (recommendedFixtureRow, error) {
	var comp Competition
	var fix Fixture
	var sourceJSON, probabilities []byte
	var forecastID *string
	var homeMean, awayMean *float64
	if err := row.Scan(
		&comp.ID, &comp.Name, &comp.Country, &comp.Continent,
		&comp.Division, &comp.Type, &comp.Season,
		&comp.Availability.Fixtures, &comp.Availability.Results,
		&comp.Availability.Standings, &comp.Availability.H2H,
		&comp.Availability.Forecast, &comp.Availability.XG,
		&comp.Availability.TeamStats, &comp.AvailabilityStatus, &sourceJSON,
		&fix.ID, &fix.KickoffAt, &fix.Status,
		&fix.Home.ID, &fix.Home.Name, &fix.Home.CrestURL,
		&fix.Away.ID, &fix.Away.Name, &fix.Away.CrestURL,
		&fix.HomeScore, &fix.AwayScore, &fix.ResultScoreBasis, &fix.Venue, &fix.Round,
		&fix.ForecastAvailability, &forecastID, &homeMean, &awayMean, &probabilities,
	); err != nil {
		return recommendedFixtureRow{}, err
	}
	if err := json.Unmarshal(sourceJSON, &comp.Sources); err != nil {
		return recommendedFixtureRow{}, err
	}
	if comp.Sources == nil {
		comp.Sources = map[string][]string{}
	}
	if forecastID != nil && homeMean != nil && awayMean != nil {
		forecast := &ForecastSummary{
			ID:                *forecastID,
			ExpectedHomeGoals: *homeMean,
			ExpectedAwayGoals: *awayMean,
		}
		if err := json.Unmarshal(probabilities, &forecast.Probabilities); err != nil {
			return recommendedFixtureRow{}, err
		}
		fix.Forecast = forecast
	}
	fix.GoalScorers = []LiveEvent{}
	fix.Freshness = "UNKNOWN"
	fix.LifecycleState, fix.RecoveryBlocker = lifecycleState(fix.Status, fix.KickoffAt, now, nil)
	return recommendedFixtureRow{competition: comp, fixture: fix}, nil
}

func (store *PostgresProductStore) loadCanonicalTeamAliases(
	ctx context.Context,
	teamIDs []string,
) (map[string][]string, error) {
	result := make(map[string][]string, len(teamIDs))
	if len(teamIDs) == 0 {
		return result, nil
	}
	rows, err := store.pool.Query(ctx, `
		SELECT team_id::text, alias_name
		FROM (
			SELECT team_id, normalized_name AS alias_name
			FROM football.product_team_aliases
			WHERE team_id = ANY($1::uuid[])
			  AND btrim(normalized_name) <> ''
			UNION
			SELECT team_id, alias_name
			FROM football.canonical_team_aliases
			WHERE team_id = ANY($1::uuid[])
			  AND active
			  AND btrim(alias_name) <> ''
		) combined
	`, teamIDs)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()
	for rows.Next() {
		var teamID, alias string
		if err := rows.Scan(&teamID, &alias); err != nil {
			return nil, err
		}
		result[teamID] = append(result[teamID], alias)
	}
	return result, rows.Err()
}
