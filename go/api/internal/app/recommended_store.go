package app

import (
	"context"
	"time"
)

// RecommendedFixtureInput holds one canonical fixture and its existing High Probability Markets
// outputs, plus canonical/alias team names for exact OddsRelay matching.
type RecommendedFixtureInput struct {
	Competition               Competition
	Fixture                   Fixture
	HomeAliases               []string
	AwayAliases               []string
	QualifyingCount           int
	GlobalDefaultThresholdPct float64
	PolicyVersion             int64
	Markets                   []QualifyingMarketEntry
}

// RecommendedDayInput is the store-assembled day payload consumed by the Recommended selection engine.
type RecommendedDayInput struct {
	Date                      string
	Timezone                  string
	WindowStartUTC            time.Time
	WindowEndUTC              time.Time
	GlobalDefaultThresholdPct float64
	PolicyVersion             int64
	TotalFixtures             int
	Fixtures                  []RecommendedFixtureInput
}

// RecommendedDayData loads fixtures for the requested match day and evaluates their
// existing High Probability Markets using the single shared qualification engine.
func (store *PostgresProductStore) RecommendedDayData(
	ctx context.Context,
	filters FixtureFilters,
) (RecommendedDayInput, error) {
	groups, err := store.Fixtures(ctx, filters)
	if err != nil {
		return RecommendedDayInput{}, err
	}

	policy, _, catalogueMap, _, err := store.loadThresholdPolicyAndCatalogue(ctx, store.pool)
	if err != nil {
		return RecommendedDayInput{}, err
	}

	fixtureIDs := make([]string, 0)
	teamIDSet := make(map[string]struct{})
	totalFixtures := 0
	for _, group := range groups {
		for _, fix := range group.Fixtures {
			if fix.Visibility != "" {
				continue
			}
			totalFixtures++
			if fix.Forecast != nil {
				fixtureIDs = append(fixtureIDs, fix.ID)
				if fix.Home.ID != "" {
					teamIDSet[fix.Home.ID] = struct{}{}
				}
				if fix.Away.ID != "" {
					teamIDSet[fix.Away.ID] = struct{}{}
				}
			}
		}
	}

	out := RecommendedDayInput{
		WindowStartUTC:            filters.Start.UTC(),
		WindowEndUTC:              filters.End.UTC(),
		GlobalDefaultThresholdPct: policy.GlobalDefaultPct,
		PolicyVersion:             policy.PolicyVersion,
		TotalFixtures:             totalFixtures,
		Fixtures:                  []RecommendedFixtureInput{},
	}
	if len(fixtureIDs) == 0 {
		return out, nil
	}

	forecastsByFixture, err := store.loadEligibleFixtureForecasts(ctx, store.pool, fixtureIDs)
	if err != nil {
		return RecommendedDayInput{}, err
	}
	disputedByID, err := store.loadDisputedFixtureIDs(ctx, store.pool, fixtureIDs)
	if err != nil {
		return RecommendedDayInput{}, err
	}
	persistedByFixture, err := store.loadPersistedHighProbabilitySettlements(ctx, store.pool, fixtureIDs)
	if err != nil {
		return RecommendedDayInput{}, err
	}
	teamIDs := make([]string, 0, len(teamIDSet))
	for id := range teamIDSet {
		teamIDs = append(teamIDs, id)
	}
	aliasesByTeam, err := store.loadCanonicalTeamAliases(ctx, teamIDs)
	if err != nil {
		return RecommendedDayInput{}, err
	}

	for _, group := range groups {
		for _, fix := range group.Fixtures {
			if fix.Visibility != "" || fix.Forecast == nil {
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
			if persisted := persistedByFixture[fix.ID]; len(persisted) > 0 {
				var used bool
				entries, _, used = applyPersistedHighProbabilitySettlements(entries, persisted)
				if !used {
					entries, _ = SettleHighProbabilityMarkets(entries, fixtureSettlementContext{
						Status:           fix.Status,
						HomeScore:        fix.HomeScore,
						AwayScore:        fix.AwayScore,
						ResultScoreBasis: fix.ResultScoreBasis,
						Disputed:         disputedByID[fix.ID],
						HomeTeamName:     fix.Home.Name,
						AwayTeamName:     fix.Away.Name,
					})
				}
			} else {
				entries, _ = SettleHighProbabilityMarkets(entries, fixtureSettlementContext{
					Status:           fix.Status,
					HomeScore:        fix.HomeScore,
					AwayScore:        fix.AwayScore,
					ResultScoreBasis: fix.ResultScoreBasis,
					Disputed:         disputedByID[fix.ID],
					HomeTeamName:     fix.Home.Name,
					AwayTeamName:     fix.Away.Name,
				})
			}

			homeAliases := append([]string{fix.Home.Name}, aliasesByTeam[fix.Home.ID]...)
			awayAliases := append([]string{fix.Away.Name}, aliasesByTeam[fix.Away.ID]...)
			out.Fixtures = append(out.Fixtures, RecommendedFixtureInput{
				Competition:               group.Competition,
				Fixture:                   fix,
				HomeAliases:               homeAliases,
				AwayAliases:               awayAliases,
				QualifyingCount:           distinctCount,
				GlobalDefaultThresholdPct: policy.GlobalDefaultPct,
				PolicyVersion:             policy.PolicyVersion,
				Markets:                   entries,
			})
		}
	}

	return out, nil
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
			SELECT team_id, name AS alias_name
			FROM football.product_teams
			WHERE team_id = ANY($1::uuid[])
			UNION
			SELECT team_id, provider_team_name AS alias_name
			FROM football.product_effective_team_aliases
			WHERE team_id = ANY($1::uuid[])
			  AND provider_team_name IS NOT NULL
			  AND btrim(provider_team_name) <> ''
			UNION
			SELECT team_id, alias_name
			FROM football.canonical_team_aliases
			WHERE team_id = ANY($1::uuid[])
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
