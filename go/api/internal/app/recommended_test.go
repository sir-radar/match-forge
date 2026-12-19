package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	"football-forecasting/go/api/internal/odds"
	"github.com/jackc/pgx/v5/pgxpool"
)

type recommendedStoreStub struct {
	unavailableProductStore
	dayInput RecommendedDayInput
	err      error
}

func (s *recommendedStoreStub) RecommendedDayData(context.Context, FixtureFilters) (RecommendedDayInput, error) {
	return s.dayInput, s.err
}

type recommendedProviderStub struct {
	snap odds.DayOddsSnapshot
	err  error
}

func (s recommendedProviderStub) FetchSoccerDayOdds(context.Context, time.Time, time.Time, bool) (odds.DayOddsSnapshot, error) {
	return s.snap, s.err
}

func testCatalogue() map[string]MarketCatalogueEntry {
	mk := func(id, name, cat string) MarketCatalogueEntry {
		return MarketCatalogueEntry{
			MarketID:          id,
			DisplayName:       name,
			Category:          cat,
			PredictionEnabled: true,
			SupportStatus:     "PREDICTION_ENABLED",
		}
	}
	return map[string]MarketCatalogueEntry{
		"RESULT_1X2":      mk("RESULT_1X2", "Match Result (1X2)", "MATCH_RESULT"),
		"DOUBLE_CHANCE":   mk("DOUBLE_CHANCE", "Double Chance", "MATCH_RESULT"),
		"DRAW_NO_BET":     mk("DRAW_NO_BET", "Draw No Bet", "MATCH_RESULT"),
		"BTTS":            mk("BTTS", "Both Teams to Score (BTTS)", "GOALS"),
		"TOTAL_GOALS_1_5": mk("TOTAL_GOALS_1_5", "Over/Under 1.5 Goals", "GOALS"),
		"TOTAL_GOALS_2_5": mk("TOTAL_GOALS_2_5", "Over/Under 2.5 Goals", "GOALS"),
		"TOTAL_GOALS_3_5": mk("TOTAL_GOALS_3_5", "Over/Under 3.5 Goals", "GOALS"),
		"TOTAL_GOALS_4_5": mk("TOTAL_GOALS_4_5", "Over/Under 4.5 Goals", "GOALS"),
		"TOTAL_GOALS_5_5": mk("TOTAL_GOALS_5_5", "Over/Under 5.5 Goals", "GOALS"),
	}
}

func TestRecommendedInheritsThresholdAndSelectsTopTwoHighestOdds(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	kickoff := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)
	catalogue := testCatalogue()

	forecasts := []eligibleForecastRecord{
		{
			FixtureID:    "fix-1",
			ForecastID:   "fc-1",
			ModelID:      "model-a",
			ModelVersion: "v1",
			CreatedAt:    now.Add(-2 * time.Hour),
			ProbabilitiesJSON: []byte(`{
				"home": 0.82,
				"draw": 0.11,
				"away": 0.07,
				"btts_yes": 0.85,
				"total_over_1_5": 0.93,
				"total_over_2_5": 0.87,
				"total_under_4_5": 0.90
			}`),
		},
	}

	// Inherit 80% threshold -> 5 qualifying markets (HOME 82%, HOME_OR_DRAW 93%, HOME_OR_AWAY 89%, BTTS YES 85%, O1.5 93%, O2.5 87%, U4.5 90%).
	policy80 := ThresholdPolicy{GlobalDefaultPct: 80.0, PolicyVersion: 1}
	entries80, count80 := EvaluateHighProbabilityMarkets(forecasts, policy80, catalogue)
	if count80 == 0 || len(entries80) == 0 {
		t.Fatalf("expected qualifying markets under 80%% policy")
	}

	input80 := RecommendedDayInput{
		Date:                      "2026-12-17",
		Timezone:                  "Africa/Lagos",
		GlobalDefaultThresholdPct: 80.0,
		PolicyVersion:             1,
		TotalFixtures:             1,
		Fixtures: []RecommendedFixtureInput{
			{
				Competition:               Competition{ID: "comp-1", Name: "Premier League"},
				Fixture:                   Fixture{ID: "fix-1", KickoffAt: kickoff, Status: "SCHEDULED", Home: Team{ID: "t-h", Name: "Arsenal FC"}, Away: Team{ID: "t-a", Name: "Chelsea FC"}},
				HomeAliases:               []string{"Arsenal FC", "Arsenal"},
				AwayAliases:               []string{"Chelsea FC", "Chelsea"},
				QualifyingCount:           count80,
				GlobalDefaultThresholdPct: 80.0,
				PolicyVersion:             1,
				Markets:                   entries80,
			},
		},
	}

	pt := func(v float64) *float64 { return &v }
	snap := odds.DayOddsSnapshot{
		Provider:  "sportybet_direct",
		Bookmaker: odds.BookmakerSportyBetNG,
		FetchedAt: now,
		Events: []odds.EventOdds{
			{
				EventID:       "or-1",
				CommenceTime:  kickoff,
				HomeTeam:      "Arsenal",
				AwayTeam:      "Chelsea",
				BookmakerKey:  odds.BookmakerSportyBetNG,
				BookmakerName: odds.BookmakerTitleSportyBetNG,
				LastUpdate:    now.Add(-5 * time.Minute),
				Markets: []odds.MarketOdds{
					{
						Key:        "h2h",
						LastUpdate: now.Add(-5 * time.Minute),
						Outcomes:   []odds.OutcomeOdds{{Side: "home", Price: 2.20}},
					},
					{
						Key:        "btts",
						LastUpdate: now.Add(-5 * time.Minute),
						Outcomes:   []odds.OutcomeOdds{{Name: "Yes", Price: 1.95}},
					},
					{
						Key:        "over_under",
						LastUpdate: now.Add(-5 * time.Minute),
						Outcomes: []odds.OutcomeOdds{
							{Side: "over", Point: pt(1.5), Unit: "goals", Price: 1.18},
							{Side: "over", Point: pt(2.5), Unit: "goals", Price: 1.85},
							{Side: "under", Point: pt(4.5), Unit: "goals", Price: 1.12},
						},
					},
					{
						Key:        "double_chance",
						LastUpdate: now.Add(-5 * time.Minute),
						Outcomes:   []odds.OutcomeOdds{{Name: "Home or Draw", Price: 1.25}},
					},
				},
			},
		},
	}

	resp80 := BuildRecommendedDay(input80, snap, nil, now, 6*time.Hour)
	if len(resp80.Fixtures) != 1 {
		t.Fatalf("expected 1 recommended fixture, got %d", len(resp80.Fixtures))
	}
	sels := resp80.Fixtures[0].Selections
	if len(sels) != 2 {
		t.Fatalf("expected max 2 selections, got %d", len(sels))
	}
	if sels[0].MarketID != "TOTAL_GOALS_1_5" || sels[0].ProbabilityPct != 93.0 {
		t.Fatalf("expected rank 1 TOTAL_GOALS_1_5 @ 93.0%%, got %s @ %.1f%%", sels[0].MarketID, sels[0].ProbabilityPct)
	}
	if sels[1].MarketID != "DOUBLE_CHANCE" || sels[1].ProbabilityPct != 93.0 {
		t.Fatalf("expected rank 2 DOUBLE_CHANCE @ 93.0%%, got %s @ %.1f%%", sels[1].MarketID, sels[1].ProbabilityPct)
	}
	if sels[0].RankPosition != 1 || sels[0].EligibleMarketCount != count80 {
		t.Fatalf("unexpected rank metadata: %+v", sels[0])
	}
	if len(sels[0].Reasons) == 0 || sels[0].ComparisonNote == "" {
		t.Fatalf("expected explanation reasons and comparison note, got %+v", sels[0])
	}

	// Now raise threshold to 91% -> only O1.5 (93%) and Home or Draw (93%) qualify!
	policy91 := ThresholdPolicy{GlobalDefaultPct: 91.0, PolicyVersion: 2}
	entries91, count91 := EvaluateHighProbabilityMarkets(forecasts, policy91, catalogue)
	input91 := input80
	input91.GlobalDefaultThresholdPct = 91.0
	input91.PolicyVersion = 2
	input91.Fixtures[0].QualifyingCount = count91
	input91.Fixtures[0].Markets = entries91

	resp91 := BuildRecommendedDay(input91, snap, nil, now, 6*time.Hour)
	if len(resp91.Fixtures[0].Selections) != 2 || resp91.Fixtures[0].Selections[0].MarketID != "TOTAL_GOALS_1_5" {
		t.Fatalf("expected threshold change to keep 93%% selections, got %+v", resp91.Fixtures[0].Selections)
	}
}

func TestRecommendedCorrelationSafeguardAndSingleSelection(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	kickoff := time.Date(2026, 12, 17, 18, 0, 0, 0, time.UTC)

	input := RecommendedDayInput{
		Date:          "2026-12-17",
		Timezone:      "Africa/Lagos",
		TotalFixtures: 2,
		Fixtures: []RecommendedFixtureInput{
			{
				Competition:     Competition{ID: "c1", Name: "La Liga"},
				Fixture:         Fixture{ID: "f-corr", KickoffAt: kickoff, Status: "SCHEDULED", Home: Team{ID: "h1", Name: "Barcelona"}, Away: Team{ID: "a1", Name: "Getafe"}},
				HomeAliases:     []string{"Barcelona"},
				AwayAliases:     []string{"Getafe"},
				QualifyingCount: 3,
				Markets: []QualifyingMarketEntry{
					{MarketID: "TOTAL_GOALS_2_5", MarketName: "Over/Under 2.5 Goals", SelectionKey: "OVER", SelectionLabel: "Over 2.5", Probability: 0.84, ProbabilityPct: 84, ThresholdPct: 80},
					{MarketID: "TOTAL_GOALS_1_5", MarketName: "Over/Under 1.5 Goals", SelectionKey: "OVER", SelectionLabel: "Over 1.5", Probability: 0.92, ProbabilityPct: 92, ThresholdPct: 80},
					{MarketID: "BTTS", MarketName: "Both Teams to Score (BTTS)", SelectionKey: "YES", SelectionLabel: "Yes", Probability: 0.81, ProbabilityPct: 81, ThresholdPct: 80},
				},
			},
			{
				Competition:     Competition{ID: "c1", Name: "La Liga"},
				Fixture:         Fixture{ID: "f-one", KickoffAt: kickoff, Status: "SCHEDULED", Home: Team{ID: "h2", Name: "Real Madrid"}, Away: Team{ID: "a2", Name: "Valencia"}},
				HomeAliases:     []string{"Real Madrid"},
				AwayAliases:     []string{"Valencia"},
				QualifyingCount: 1,
				Markets: []QualifyingMarketEntry{
					{MarketID: "RESULT_1X2", MarketName: "Match Result (1X2)", SelectionKey: "HOME", SelectionLabel: "Home win", Probability: 0.88, ProbabilityPct: 88, ThresholdPct: 80},
				},
			},
		},
	}

	pt := func(v float64) *float64 { return &v }
	snap := odds.DayOddsSnapshot{
		Provider: "sportybet_direct",
		Events: []odds.EventOdds{
			{
				EventID:      "ev-corr",
				CommenceTime: kickoff,
				HomeTeam:     "Barcelona",
				AwayTeam:     "Getafe",
				LastUpdate:   now.Add(-5 * time.Minute),
				Markets: []odds.MarketOdds{
					{Key: "over_under", LastUpdate: now.Add(-5 * time.Minute), Outcomes: []odds.OutcomeOdds{
						{Side: "over", Point: pt(2.5), Unit: "goals", Price: 1.90},
						{Side: "over", Point: pt(1.5), Unit: "goals", Price: 1.60},
					}},
					{Key: "btts", LastUpdate: now.Add(-5 * time.Minute), Outcomes: []odds.OutcomeOdds{
						{Name: "Yes", Price: 1.55},
					}},
				},
			},
			{
				EventID:      "ev-one",
				CommenceTime: kickoff,
				HomeTeam:     "Real Madrid",
				AwayTeam:     "Valencia",
				LastUpdate:   now.Add(-5 * time.Minute),
				Markets: []odds.MarketOdds{
					{Key: "h2h", LastUpdate: now.Add(-5 * time.Minute), Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 1.45}}},
				},
			},
		},
	}

	resp := BuildRecommendedDay(input, snap, nil, now, 6*time.Hour)
	if len(resp.Fixtures) != 2 {
		t.Fatalf("expected 2 fixtures, got %d", len(resp.Fixtures))
	}
	// f-corr has Over 1.5 (92%) #1; Over 2.5 (84%) shares TOTAL_OVER correlation group, and BTTS (81% >= 84%-5%) is chosen as #2!
	corrSels := resp.Fixtures[0].Selections
	if len(corrSels) != 2 || corrSels[0].MarketID != "TOTAL_GOALS_1_5" || corrSels[1].MarketID != "BTTS" {
		t.Fatalf("expected correlation safeguard to pick Over 1.5 #1 and BTTS #2, got %+v", corrSels)
	}
	// f-one has only 1 eligible selection -> must return 1, never fabricate a 2nd.
	if len(resp.Fixtures[1].Selections) != 1 {
		t.Fatalf("expected 1 selection for f-one, got %d", len(resp.Fixtures[1].Selections))
	}
}

func TestRecommendedRejectsStaleAmbiguousSwappedAndPostponed(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	kickoff := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)

	input := RecommendedDayInput{
		Date:          "2026-12-17",
		Timezone:      "Africa/Lagos",
		TotalFixtures: 4,
		Fixtures: []RecommendedFixtureInput{
			{
				Fixture:         Fixture{ID: "f-stale", KickoffAt: kickoff, Status: "SCHEDULED", Home: Team{ID: "h1", Name: "Team A"}, Away: Team{ID: "a1", Name: "Team B"}},
				HomeAliases:     []string{"Team A"},
				AwayAliases:     []string{"Team B"},
				QualifyingCount: 1,
				Markets:         []QualifyingMarketEntry{{MarketID: "RESULT_1X2", SelectionKey: "HOME", Probability: 0.85, ProbabilityPct: 85}},
			},
			{
				Fixture:         Fixture{ID: "f-ambig", KickoffAt: kickoff, Status: "SCHEDULED", Home: Team{ID: "h2", Name: "Team C"}, Away: Team{ID: "a2", Name: "Team D"}},
				HomeAliases:     []string{"Team C"},
				AwayAliases:     []string{"Team D"},
				QualifyingCount: 1,
				Markets:         []QualifyingMarketEntry{{MarketID: "RESULT_1X2", SelectionKey: "HOME", Probability: 0.85, ProbabilityPct: 85}},
			},
			{
				Fixture:         Fixture{ID: "f-swap", KickoffAt: kickoff, Status: "SCHEDULED", Home: Team{ID: "h3", Name: "Team E"}, Away: Team{ID: "a3", Name: "Team F"}},
				HomeAliases:     []string{"Team E"},
				AwayAliases:     []string{"Team F"},
				QualifyingCount: 1,
				Markets:         []QualifyingMarketEntry{{MarketID: "RESULT_1X2", SelectionKey: "HOME", Probability: 0.85, ProbabilityPct: 85}},
			},
			{
				Fixture:         Fixture{ID: "f-postponed", KickoffAt: kickoff, Status: "POSTPONED", Home: Team{ID: "h4", Name: "Team G"}, Away: Team{ID: "a4", Name: "Team H"}},
				HomeAliases:     []string{"Team G"},
				AwayAliases:     []string{"Team H"},
				QualifyingCount: 1,
				Markets:         []QualifyingMarketEntry{{MarketID: "RESULT_1X2", SelectionKey: "HOME", Probability: 0.85, ProbabilityPct: 85}},
			},
		},
	}

	snap := odds.DayOddsSnapshot{
		Provider: "sportybet_direct",
		Events: []odds.EventOdds{
			{EventID: "ev-stale", CommenceTime: kickoff, HomeTeam: "Team A", AwayTeam: "Team B", LastUpdate: now.Add(-10 * time.Hour), Markets: []odds.MarketOdds{
				{Key: "h2h", LastUpdate: now.Add(-10 * time.Hour), Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 1.90}}},
			}},
			{EventID: "ev-ambig-1", CommenceTime: kickoff, HomeTeam: "Team C", AwayTeam: "Team D", LastUpdate: now, Markets: []odds.MarketOdds{
				{Key: "h2h", LastUpdate: now, Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 1.90}}},
			}},
			{EventID: "ev-ambig-2", CommenceTime: kickoff.Add(15 * time.Minute), HomeTeam: "Team C", AwayTeam: "Team D", LastUpdate: now, Markets: []odds.MarketOdds{
				{Key: "h2h", LastUpdate: now, Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 2.10}}},
			}},
			// Swapped home/away must NOT match f-swap!
			{EventID: "ev-swap", CommenceTime: kickoff, HomeTeam: "Team F", AwayTeam: "Team E", LastUpdate: now, Markets: []odds.MarketOdds{
				{Key: "h2h", LastUpdate: now, Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 1.90}}},
			}},
			{EventID: "ev-post", CommenceTime: kickoff, HomeTeam: "Team G", AwayTeam: "Team H", LastUpdate: now, Markets: []odds.MarketOdds{
				{Key: "h2h", LastUpdate: now, Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 1.90}}},
			}},
		},
	}

	resp := BuildRecommendedDay(input, snap, nil, now, 6*time.Hour)
	if len(resp.Fixtures) != 0 {
		t.Fatalf("expected 0 verified fixtures, got %d", len(resp.Fixtures))
	}
	if len(resp.ProbabilityOnlyFixtures) != 4 {
		t.Fatalf("expected 4 probability-only fixtures, got %d", len(resp.ProbabilityOnlyFixtures))
	}
	codes := map[string]string{}
	for _, f := range resp.ProbabilityOnlyFixtures {
		codes[f.Fixture.ID] = f.ReasonCode
	}
	if codes["f-stale"] != "STALE_ODDS" || codes["f-ambig"] != "AMBIGUOUS_FIXTURE_MATCH" || codes["f-swap"] != "FIXTURE_NOT_COVERED" || codes["f-postponed"] != "FIXTURE_NOT_ACTIONABLE" {
		t.Fatalf("unexpected reason codes: %+v", codes)
	}
}

func TestRecommendedHTTPHandlerDegradedAndIsolation(t *testing.T) {
	t.Parallel()
	kickoff := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)
	store := &recommendedStoreStub{
		dayInput: RecommendedDayInput{
			GlobalDefaultThresholdPct: 80,
			PolicyVersion:             1,
			TotalFixtures:             1,
			Fixtures: []RecommendedFixtureInput{
				{
					Competition:     Competition{ID: "c1", Name: "EPL"},
					Fixture:         Fixture{ID: "f1", KickoffAt: kickoff, Status: "SCHEDULED", Home: Team{ID: "h1", Name: "Arsenal"}, Away: Team{ID: "a1", Name: "Chelsea"}},
					HomeAliases:     []string{"Arsenal"},
					AwayAliases:     []string{"Chelsea"},
					QualifyingCount: 1,
					Markets:         []QualifyingMarketEntry{{MarketID: "RESULT_1X2", SelectionKey: "HOME", SelectionLabel: "Home win", Probability: 0.85, ProbabilityPct: 85}},
				},
			},
		},
	}

	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	app := New(Config{}, logger, nil, store)
	app.oddsProvider = recommendedProviderStub{
		err: &odds.ProviderError{Status: odds.StatusExpired, Code: "expired", Message: "subscription expired"},
	}

	req := httptest.NewRequest(http.MethodGet, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos", nil)
	rec := httptest.NewRecorder()
	app.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 OK on degraded SportyBetDirect, got %d (%s)", rec.Code, rec.Body.String())
	}
	var payload RecommendedDayResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	if payload.OddsProvider.Status != odds.StatusExpired {
		t.Fatalf("expected EXPIRED provider status, got %s", payload.OddsProvider.Status)
	}
	if len(payload.Fixtures) != 0 || len(payload.ProbabilityOnlyFixtures) != 0 || payload.Summary.ProbabilityOnlyFixtures != 1 {
		t.Fatalf("expected no games shown and 1 counted without odds, got %d / %d / %d",
			len(payload.Fixtures), len(payload.ProbabilityOnlyFixtures), payload.Summary.ProbabilityOnlyFixtures)
	}

	// Strict isolation check: EvaluateHighProbabilityMarkets produces identical results regardless of SportyBetDirect state.
	forecasts := []eligibleForecastRecord{{
		FixtureID: "f1", ForecastID: "fc1", ModelID: "m1", ModelVersion: "v1",
		ProbabilitiesJSON: []byte(`{"home":0.85,"draw":0.10,"away":0.05}`),
	}}
	policy := ThresholdPolicy{GlobalDefaultPct: 80, PolicyVersion: 1}
	cat := testCatalogue()
	e1, c1 := EvaluateHighProbabilityMarkets(forecasts, policy, cat)
	e2, c2 := EvaluateHighProbabilityMarkets(forecasts, policy, cat)
	if c1 != c2 || !reflect.DeepEqual(e1, e2) {
		t.Fatalf("High Probability Markets evaluation must be deterministic and isolated from SportyBetDirect")
	}
}

func TestRecommendedHTTPHandlerStoreErrorReturns500(t *testing.T) {
	t.Parallel()
	store := &recommendedStoreStub{err: errors.New("db failure")}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	app := New(Config{}, logger, nil, store)
	app.oddsProvider = recommendedProviderStub{
		snap: odds.DayOddsSnapshot{Provider: "sportybet_direct", Bookmaker: "sportybet_ng"},
	}

	req := httptest.NewRequest(http.MethodGet, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos", nil)
	rec := httptest.NewRecorder()
	app.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusInternalServerError {
		t.Fatalf("expected 500 on store error, got %d (%s)", rec.Code, rec.Body.String())
	}
}

func seedRecommendedTestFixture(t *testing.T, pool *pgxpool.Pool, kickoff time.Time) {
	t.Helper()
	ctx := context.Background()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Recommended DB Test League")
	mustExec(t, pool, `UPDATE football.product_teams SET name = 'Arsenal' WHERE team_id = $1`, home)
	mustExec(t, pool, `UPDATE football.product_teams SET name = 'Chelsea' WHERE team_id = $1`, away)

	var fixtureID string
	if err := pool.QueryRow(ctx, `INSERT INTO football.matches(competition_id,season_id) VALUES($1,$2) RETURNING id::text`, competition, season).Scan(&fixtureID); err != nil {
		t.Fatal(err)
	}
	mustExec(t, pool, `
		INSERT INTO football.product_fixtures(
			fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
			status, forecast_availability, identity_status, updated_at
		) VALUES ($1, $2, $3, $4, $5, 'SCHEDULED', 'FORECAST_AVAILABLE', 'VERIFIED', now())
	`, fixtureID, competition, home, away, kickoff)

	createdAt := kickoff.Add(-2 * time.Hour)
	mustExec(t, pool, `
		INSERT INTO football.product_forecasts(
			forecast_id, semantic_sha256, fixture_id, model_label, model_algorithm_version,
			model_artifact_sha256, created_at, football_cutoff, knowledge_cutoff, knowledge_mode,
			forecast_horizon, predictive_input_snapshot_sha256, context_snapshot_sha256,
			revision_reason_codes, new_information_ids,
			expected_home_goals, expected_away_goals, probabilities, score_matrix,
			payload_sha256, publication_mode
		) VALUES (
			gen_random_uuid(), $1, $2, 'MVP_FORECAST', 'v1',
			$3, $4, $4, $4, 'bitemporal',
			'24H', $6, $7,
			'[]'::jsonb, '[]'::jsonb,
			2.1, 0.7, '{"home":0.84,"draw":0.10,"away":0.06}'::jsonb, '[[0.1]]'::jsonb,
			$5, 'MVP_OWNER_AUTHORIZED'
		)
	`, strings.Repeat("a", 64), fixtureID, strings.Repeat("b", 64), createdAt, strings.Repeat("c", 64), strings.Repeat("d", 64), strings.Repeat("e", 64))

	mustExec(t, pool, `
		INSERT INTO football.product_team_aliases(provider_code, provider_team_id, normalized_name, country, team_id)
		VALUES ('test_provider', 'test-arsenal-1', 'arsenal fc', 'England', $1)
	`, home)
	mustExec(t, pool, `
		INSERT INTO football.canonical_team_aliases(
			team_id, alias_name, normalized_name, alias_kind, confidence, provenance, active, recorded_by
		) VALUES
			($1, 'The Gunners', 'the gunners', 'NICKNAME', 'CONFIRMED', 'test', true, 'test'),
			($1, 'Retired Alias', 'retired alias', 'NICKNAME', 'CONFIRMED', 'test', false, 'test')
	`, home)
}

func TestServingDatabaseRecommendedDayData(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	day := time.Date(2026, 12, 17, 0, 0, 0, 0, time.UTC)
	kickoff := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)
	seedRecommendedTestFixture(t, pool, kickoff)

	store := NewPostgresProductStore(pool)
	filters := FixtureFilters{Start: day, End: day.Add(24 * time.Hour)}
	dayInput, err := store.RecommendedDayData(ctx, filters)
	if err != nil {
		t.Fatalf("RecommendedDayData failed: %v", err)
	}
	dayInput.Date = "2026-12-17"
	dayInput.Timezone = "UTC"

	if dayInput.TotalFixtures != 1 {
		t.Fatalf("expected 1 total fixture, got %d", dayInput.TotalFixtures)
	}
	if len(dayInput.Fixtures) != 1 {
		t.Fatalf("expected 1 qualifying fixture, got %d", len(dayInput.Fixtures))
	}
	item := dayInput.Fixtures[0]
	if item.Fixture.GoalScorers == nil || item.Competition.Sources == nil {
		t.Fatalf("expected non-nil GoalScorers and Competition.Sources")
	}
	for _, want := range []string{"Arsenal", "arsenal fc", "The Gunners"} {
		if !slices.Contains(item.HomeAliases, want) {
			t.Fatalf("missing expected home alias %q in %v", want, item.HomeAliases)
		}
	}
	if slices.Contains(item.HomeAliases, "Retired Alias") {
		t.Fatalf("inactive canonical_team_aliases row must not be included: %v", item.HomeAliases)
	}

	assertRecommendedJSONRoundTrip(t, dayInput, kickoff.Add(-time.Hour))
}

func assertRecommendedJSONRoundTrip(t *testing.T, dayInput RecommendedDayInput, now time.Time) {
	t.Helper()
	resp := BuildRecommendedDay(dayInput, odds.DayOddsSnapshot{}, nil, now, 6*time.Hour)
	raw, err := json.Marshal(resp)
	if err != nil {
		t.Fatalf("marshal RecommendedDayResponse: %v", err)
	}
	if strings.Contains(string(raw), `"goal_scorers":null`) {
		t.Fatalf("goal_scorers must serialize as [] not null: %s", string(raw))
	}
}

func TestRecommendedReusesSharedOutcomeEvaluatorAndSnapshots(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 20, 0, 0, 0, time.UTC)
	kickoff := now.Add(-3 * time.Hour)
	oddsTime := kickoff.Add(-30 * time.Minute)
	h2, a1 := 2, 1
	h4, a5 := 4, 5
	h0, a0 := 0, 0
	odds185 := 1.85
	odds210 := 2.10
	rank1, rank2 := 1, 2

	makeInput := func(status, basis string, hs, as *int, disputed bool, snaps []RecommendationDecisionSnapshot) RecommendedDayInput {
		ctx := fixtureSettlementContext{
			Status: status, HomeScore: hs, AwayScore: as, ResultScoreBasis: basis, Disputed: disputed,
			HomeTeamName: "Arsenal", AwayTeamName: "Chelsea",
		}
		entries := []QualifyingMarketEntry{
			{MarketID: "TEAM_GOALS", MarketName: "Team Goals", Category: "GOALS", SelectionKey: "HOME_UNDER_3_5", SelectionLabel: "Arsenal Under 3.5", Probability: 0.90, ProbabilityPct: 90, ThresholdPct: 80, ThresholdSource: "GLOBAL_DEFAULT", ModelID: "m1", ModelVersion: "v1", ForecastID: "fc-1"},
			{MarketID: "TEAM_GOALS", MarketName: "Team Goals", Category: "GOALS", SelectionKey: "AWAY_UNDER_4_5", SelectionLabel: "Chelsea Under 4.5", Probability: 0.89, ProbabilityPct: 89, ThresholdPct: 80, ThresholdSource: "GLOBAL_DEFAULT", ModelID: "m1", ModelVersion: "v1", ForecastID: "fc-1"},
			{MarketID: "TOTAL_GOALS_2_5", MarketName: "Over/Under 2.5 Goals", Category: "GOALS", SelectionKey: "UNDER", SelectionLabel: "Under 2.5", Probability: 0.88, ProbabilityPct: 88, ThresholdPct: 80, ThresholdSource: "GLOBAL_DEFAULT", ModelID: "m1", ModelVersion: "v1", ForecastID: "fc-1"},
			{MarketID: "DRAW_NO_BET", MarketName: "Draw no bet", Category: "MATCH_RESULT", SelectionKey: "HOME", SelectionLabel: "Home", Probability: 0.87, ProbabilityPct: 87, ThresholdPct: 80, ThresholdSource: "GLOBAL_DEFAULT", ModelID: "m1", ModelVersion: "v1", ForecastID: "fc-1"},
			{MarketID: "CORNERS_TOTAL", MarketName: "Total Corners", Category: "CORNERS", SelectionKey: "OVER_8_5", SelectionLabel: "Over 8.5", Probability: 0.86, ProbabilityPct: 86, ThresholdPct: 80, ThresholdSource: "GLOBAL_DEFAULT", ModelID: "m1", ModelVersion: "v1", ForecastID: "fc-1"},
		}
		settled, _ := ResolveHighProbabilitySettlements(entries, nil, ctx)
		return RecommendedDayInput{
			Date: "2026-12-17", Timezone: "UTC", PolicyVersion: 1, TotalFixtures: 1,
			Fixtures: []RecommendedFixtureInput{{
				Competition: Competition{ID: "c1", Name: "Premier League"},
				Fixture: Fixture{
					ID: "fix-1", KickoffAt: kickoff, Status: status,
					Home: Team{ID: "h1", Name: "Arsenal"}, Away: Team{ID: "a1", Name: "Chelsea"},
					HomeScore: hs, AwayScore: as, ResultScoreBasis: basis,
				},
				QualifyingCount: len(settled), PolicyVersion: 1, Markets: settled, Disputed: disputed,
			}},
			SelectedSnapshots: snaps,
		}
	}

	// Finished fixture (2-1): HOME_UNDER_3_5 -> WON, TOTAL_GOALS_2_5 UNDER -> LOST (independent on same fixture).
	// SportyBetDirect snapshot is empty (post-match), so BuildRecommendedDay reconstructs from immutable snapshots.
	snaps := []RecommendationDecisionSnapshot{
		{StrategyID: strategyStandardID, FixtureID: "fix-1", ForecastID: "fc-1", ModelID: "m1", ModelVersion: "v1", FeatureKey: "TEAM_GOALS", MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5", RawProbability: 0.90, ThresholdPct: 80, DecimalOdds: &odds185, OddsObservedAt: &oddsTime, DecisionStatus: decisionStatusSelected, RankingPosition: &rank1, DecisionAt: oddsTime},
		{StrategyID: strategyStandardID, FixtureID: "fix-1", ForecastID: "fc-1", ModelID: "m1", ModelVersion: "v1", FeatureKey: "TOTAL_GOALS", MarketID: "TOTAL_GOALS_2_5", SelectionKey: "UNDER", RawProbability: 0.88, ThresholdPct: 80, DecimalOdds: &odds210, OddsObservedAt: &oddsTime, DecisionStatus: decisionStatusSelected, RankingPosition: &rank2, DecisionAt: oddsTime},
		{StrategyID: strategyFeaturePickID, FixtureID: "fix-1", ForecastID: "fc-1", ModelID: "m1", ModelVersion: "v1", FeatureKey: "TEAM_GOALS", MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5", RawProbability: 0.89, ThresholdPct: 80, DecimalOdds: &odds185, OddsObservedAt: &oddsTime, DecisionStatus: decisionStatusSelected, RankingPosition: &rank1, DecisionAt: oddsTime},
	}

	resp := BuildRecommendedDay(makeInput("FINISHED", "REGULATION_90", &h2, &a1, false, snaps), odds.DayOddsSnapshot{}, nil, now, 6*time.Hour)
	if len(resp.Fixtures) != 1 || len(resp.Fixtures[0].Selections) != 2 {
		t.Fatalf("expected 1 fixture with 2 snapshot-reconstructed selections, got %+v", resp.Fixtures)
	}
	s0, s1 := resp.Fixtures[0].Selections[0], resp.Fixtures[0].Selections[1]
	if s0.Outcome == nil || *s0.Outcome != HighProbOutcomeWon {
		t.Fatalf("expected HOME_UNDER_3_5 on 2-1 to be WON, got %v", s0.Outcome)
	}
	if s1.Outcome == nil || *s1.Outcome != HighProbOutcomeLost {
		t.Fatalf("expected TOTAL_GOALS_2_5 UNDER on 2-1 to be LOST, got %v", s1.Outcome)
	}
	if len(resp.FeaturePicks) != 1 || resp.FeaturePicks[0].Selection.Outcome == nil || *resp.FeaturePicks[0].Selection.Outcome != HighProbOutcomeWon {
		t.Fatalf("expected ONE_PICK_PER_FEATURE AWAY_UNDER_4_5 on 2-1 to be WON, got %+v", resp.FeaturePicks)
	}

	// Cross-feature parity for 4-5 (HOME_UNDER_3_5 LOST, AWAY_UNDER_4_5 LOST), 0-0 (DRAW_NO_BET VOID), unsupported (PENDING), disputed/postponed (nil).
	highScoreSnaps := []RecommendationDecisionSnapshot{
		{StrategyID: strategyStandardID, FixtureID: "fix-1", ForecastID: "fc-1", ModelID: "m1", ModelVersion: "v1", FeatureKey: "TEAM_GOALS", MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5", RawProbability: 0.89, ThresholdPct: 80, DecimalOdds: &odds185, DecisionStatus: decisionStatusSelected, RankingPosition: &rank1, DecisionAt: oddsTime},
		{StrategyID: strategyStandardID, FixtureID: "fix-1", ForecastID: "fc-1", ModelID: "m1", ModelVersion: "v1", FeatureKey: "CORNERS", MarketID: "CORNERS_TOTAL", SelectionKey: "OVER_8_5", RawProbability: 0.86, ThresholdPct: 80, DecimalOdds: &odds210, DecisionStatus: decisionStatusSelected, RankingPosition: &rank2, DecisionAt: oddsTime},
	}
	respHigh := BuildRecommendedDay(makeInput("FINISHED", "REGULATION_90", &h4, &a5, false, highScoreSnaps), odds.DayOddsSnapshot{}, nil, now, 6*time.Hour)
	if *respHigh.Fixtures[0].Selections[0].Outcome != HighProbOutcomeLost {
		t.Fatalf("expected AWAY_UNDER_4_5 on 4-5 to be LOST, got %v", *respHigh.Fixtures[0].Selections[0].Outcome)
	}
	if *respHigh.Fixtures[0].Selections[1].Outcome != HighProbOutcomePending {
		t.Fatalf("expected unsupported CORNERS_TOTAL to be PENDING, got %v", *respHigh.Fixtures[0].Selections[1].Outcome)
	}

	voidSnaps := []RecommendationDecisionSnapshot{
		{StrategyID: strategyStandardID, FixtureID: "fix-1", ForecastID: "fc-1", ModelID: "m1", ModelVersion: "v1", FeatureKey: "MATCH_RESULT", MarketID: "DRAW_NO_BET", SelectionKey: "HOME", RawProbability: 0.87, ThresholdPct: 80, DecimalOdds: &odds185, DecisionStatus: decisionStatusSelected, RankingPosition: &rank1, DecisionAt: oddsTime},
	}
	respVoid := BuildRecommendedDay(makeInput("FINISHED", "REGULATION_90", &h0, &a0, false, voidSnaps), odds.DayOddsSnapshot{}, nil, now, 6*time.Hour)
	if *respVoid.Fixtures[0].Selections[0].Outcome != HighProbOutcomeVoid {
		t.Fatalf("expected DRAW_NO_BET on 0-0 to be VOID, got %v", *respVoid.Fixtures[0].Selections[0].Outcome)
	}

	respDisputed := BuildRecommendedDay(makeInput("FINISHED", "REGULATION_90", &h2, &a1, true, snaps), odds.DayOddsSnapshot{}, nil, now, 6*time.Hour)
	if respDisputed.Fixtures[0].Selections[0].Outcome != nil {
		t.Fatalf("expected nil outcome when fixture result is disputed, got %v", *respDisputed.Fixtures[0].Selections[0].Outcome)
	}

	respPostponed := BuildRecommendedDay(makeInput("POSTPONED", "UNKNOWN", nil, nil, false, snaps), odds.DayOddsSnapshot{}, nil, now, 6*time.Hour)
	if respPostponed.Fixtures[0].Selections[0].Outcome != nil {
		t.Fatalf("expected nil outcome when fixture is postponed, got %v", *respPostponed.Fixtures[0].Selections[0].Outcome)
	}
}

func TestExcludedGoalsHighProbabilityAndSettlement(t *testing.T) {
	t.Parallel()
	scorelines := [][2]int{
		{0, 0}, {1, 0}, {0, 1}, {1, 1}, {2, 0}, {2, 1},
		{2, 2}, {3, 0}, {0, 3}, {3, 2}, {4, 2}, {3, 3},
	}
	totalSels := []string{"NOT_0", "NOT_1", "NOT_2", "NOT_3", "NOT_4", "NOT_5_PLUS"}
	teamSels := []string{"NOT_0", "NOT_1", "NOT_2", "NOT_3_PLUS"}

	for _, sc := range scorelines {
		h, a := sc[0], sc[1]
		tot := h + a
		totLoser := "NOT_5_PLUS"
		if tot < 5 {
			totLoser = fmt.Sprintf("NOT_%d", tot)
		}
		for _, sel := range totalSels {
			got := settleQualifyingSelection("EXCLUDED_TOTAL_GOALS", sel, h, a)
			want := HighProbOutcomeWon
			if sel == totLoser {
				want = HighProbOutcomeLost
			}
			if got != want {
				t.Fatalf("EXCLUDED_TOTAL_GOALS %s on %d-%d: got %s, want %s", sel, h, a, got, want)
			}
		}

		homeLoser := "NOT_3_PLUS"
		if h < 3 {
			homeLoser = fmt.Sprintf("NOT_%d", h)
		}
		for _, sel := range teamSels {
			got := settleQualifyingSelection("EXCLUDED_HOME_GOALS", sel, h, a)
			want := HighProbOutcomeWon
			if sel == homeLoser {
				want = HighProbOutcomeLost
			}
			if got != want {
				t.Fatalf("EXCLUDED_HOME_GOALS %s on %d-%d: got %s, want %s", sel, h, a, got, want)
			}
		}

		awayLoser := "NOT_3_PLUS"
		if a < 3 {
			awayLoser = fmt.Sprintf("NOT_%d", a)
		}
		for _, sel := range teamSels {
			got := settleQualifyingSelection("EXCLUDED_AWAY_GOALS", sel, h, a)
			want := HighProbOutcomeWon
			if sel == awayLoser {
				want = HighProbOutcomeLost
			}
			if got != want {
				t.Fatalf("EXCLUDED_AWAY_GOALS %s on %d-%d: got %s, want %s", sel, h, a, got, want)
			}
		}
	}

	// Overlapping exclusion selections (NOT_0 and NOT_1) are compatible, not contradictory.
	rel := ClassifyOutcomeRelationship("EXCLUDED_TOTAL_GOALS", "NOT_0", "EXCLUDED_TOTAL_GOALS", "NOT_1")
	if rel.Relationship == RelationshipDirectContradiction {
		t.Fatalf("expected overlapping exclusion selections not to be direct contradiction, got %+v", rel)
	}

	// Multiple compatible Excluded Goals selections can qualify simultaneously in EvaluateHighProbabilityMarkets
	// and be selected together in BuildRecommendedDay.
	now := time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(2 * time.Hour)
	interp, _ := json.Marshal(map[string]any{
		"markets": []map[string]any{
			{
				"market_id": "EXCLUDED_TOTAL_GOALS", "group": "GOALS", "label": "Excluded Number of Goals",
				"selections": []map[string]any{
					{"key": "NOT_0", "label": "Not 0", "probability": 0.92, "exact": true},
					{"key": "NOT_1", "label": "Not 1", "probability": 0.85, "exact": true},
				},
			},
		},
	})
	cat := testCatalogue()
	cat["EXCLUDED_TOTAL_GOALS"] = MarketCatalogueEntry{
		MarketID: "EXCLUDED_TOTAL_GOALS", DisplayName: "Excluded Number of Goals",
		Category: "GOALS", PredictionEnabled: true, SupportStatus: "PREDICTION_ENABLED",
	}
	hpEntries, distinctCount := EvaluateHighProbabilityMarkets(
		[]eligibleForecastRecord{{
			FixtureID: "fix-excl", ForecastID: "fc-excl", ModelID: "m1", ModelVersion: "v1",
			CreatedAt: now, ForecastHorizon: "PRE_MATCH", Interpretation: interp,
		}},
		ThresholdPolicy{GlobalDefaultPct: 80.0, MinRecommendedOdds: 1.08, PolicyVersion: 1},
		cat,
	)
	if distinctCount != 2 || len(hpEntries) != 2 {
		t.Fatalf("expected 2 simultaneous qualifying Excluded Goals selections, got distinct=%d len=%d", distinctCount, len(hpEntries))
	}

	dayResp := BuildRecommendedDay(
		RecommendedDayInput{
			Date: "2026-12-18", Timezone: "UTC", GlobalDefaultThresholdPct: 80.0,
			MinRecommendedOdds: 1.08, PolicyVersion: 1, TotalFixtures: 1,
			Fixtures: []RecommendedFixtureInput{{
				Competition: Competition{ID: "c1", Name: "EPL"},
				Fixture: Fixture{
					ID: "fix-excl", Status: "SCHEDULED", KickoffAt: kickoff,
					Home: Team{ID: "h1", Name: "Brentford"}, Away: Team{ID: "a1", Name: "Newcastle"},
				},
				HomeAliases: []string{"Brentford"}, AwayAliases: []string{"Newcastle"},
				QualifyingCount: distinctCount, Markets: hpEntries,
			}},
		},
		odds.DayOddsSnapshot{
			Provider: "sportybet_direct", Bookmaker: "sportybet_ng", FetchedAt: now,
			Events: []odds.EventOdds{{
				EventID: "ev-excl", CommenceTime: kickoff, HomeTeam: "Brentford", AwayTeam: "Newcastle", LastUpdate: now,
				Markets: []odds.MarketOdds{{
					Key: "Excluded Number of Goals", LastUpdate: now,
					Outcomes: []odds.OutcomeOdds{{Name: "0", Price: 1.12}, {Name: "1", Price: 1.22}},
				}},
			}},
		},
		nil, now, 6*time.Hour,
	)
	if len(dayResp.Fixtures) != 1 || len(dayResp.Fixtures[0].Selections) != 2 {
		t.Fatalf("expected both compatible Excluded Goals selections on card, got %+v", dayResp.Fixtures)
	}
}

func TestMinRecommendedOddsFilteringAndBoundaries(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(2 * time.Hour)

	makeInput := func(minOdds float64, oddsPrice float64) (RecommendedDayInput, odds.DayOddsSnapshot) {
		input := RecommendedDayInput{
			Date:                      "2026-12-18",
			Timezone:                  "UTC",
			GlobalDefaultThresholdPct: 80.0,
			MinRecommendedOdds:        minOdds,
			PolicyVersion:             1,
			TotalFixtures:             1,
			Fixtures: []RecommendedFixtureInput{
				{
					Competition: Competition{ID: "comp-1", Name: "Premier League"},
					Fixture: Fixture{
						ID:        "fix-1",
						Status:    "SCHEDULED",
						KickoffAt: kickoff,
						Home:      Team{ID: "t1", Name: "Brentford"},
						Away:      Team{ID: "t2", Name: "Newcastle"},
					},
					HomeAliases:     []string{"Brentford"},
					AwayAliases:     []string{"Newcastle"},
					QualifyingCount: 1,
					Markets: []QualifyingMarketEntry{
						{
							MarketID: "EXCLUDED_TOTAL_GOALS", MarketName: "Excluded Number of Goals",
							Category: "GOALS", SelectionKey: "NOT_0", SelectionLabel: "Not 0",
							Probability: 0.91, ProbabilityPct: 91.0, ThresholdPct: 80.0,
							ThresholdSource: "GLOBAL_DEFAULT", ModelID: "m1", ModelVersion: "v1",
							ForecastID: "fc-1", PredictedAt: now, Freshness: "PRE_MATCH",
						},
					},
				},
			},
		}
		snap := odds.DayOddsSnapshot{
			Provider: "sportybet_direct", Bookmaker: "sportybet_ng", FetchedAt: now,
			Events: []odds.EventOdds{
				{
					EventID: "ev-1", CommenceTime: kickoff, HomeTeam: "Brentford", AwayTeam: "Newcastle",
					LastUpdate: now,
					Markets: []odds.MarketOdds{
						{
							Key: "Excluded Number of Goals", LastUpdate: now,
							Outcomes: []odds.OutcomeOdds{{Name: "0", Price: oddsPrice}},
						},
					},
				},
			},
		}
		return input, snap
	}

	// Default 1.08: 1.02, 1.05, 1.07 rejected; 1.08, 1.09, 1.20 accepted.
	for _, tc := range []struct {
		odds float64
		want int
	}{
		{1.02, 0},
		{1.05, 0},
		{1.07, 0},
		{1.08, 1},
		{1.09, 1},
		{1.20, 1},
	} {
		in, sn := makeInput(0, tc.odds) // 0 falls back to default 1.08
		resp := BuildRecommendedDay(in, sn, nil, now, 6*time.Hour)
		if resp.MinRecommendedOdds != 1.08 {
			t.Fatalf("expected default min_recommended_odds 1.08, got %v", resp.MinRecommendedOdds)
		}
		if len(resp.Fixtures) != tc.want {
			t.Fatalf("odds %.2f: expected %d fixtures, got %d", tc.odds, tc.want, len(resp.Fixtures))
		}
		if len(resp.FeaturePicks) != tc.want {
			t.Fatalf("odds %.2f: expected %d feature picks, got %d", tc.odds, tc.want, len(resp.FeaturePicks))
		}
	}

	// Raising the threshold to 1.25 filters published snapshot responses immediately.
	inAllowed, snAllowed := makeInput(1.08, 1.20)
	published := BuildRecommendedDay(inAllowed, snAllowed, nil, now, 6*time.Hour)
	if len(published.Fixtures) != 1 || len(published.FeaturePicks) != 1 {
		t.Fatalf("expected 1 fixture and 1 feature pick at 1.20 odds with 1.08 floor")
	}
	reFiltered := keepQualifiedRecommendations(published, 1.25, now, 6*time.Hour)
	if reFiltered.MinRecommendedOdds != 1.25 || len(reFiltered.Fixtures) != 0 || len(reFiltered.FeaturePicks) != 0 {
		t.Fatalf("expected 0 fixtures/feature picks after raising floor to 1.25, got %+v", reFiltered)
	}
}

func TestKeepQualifiedRecommendationsShowsOnlyQualifiedOdds(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 19, 12, 0, 0, 0, time.UTC)
	upcoming := Fixture{Status: "SCHEDULED", KickoffAt: now.Add(3 * time.Hour)}
	kickedOff := Fixture{Status: "SCHEDULED", KickoffAt: now.Add(-5 * time.Minute)}
	finished := Fixture{Status: "FINISHED", KickoffAt: now.Add(-30 * time.Hour)}
	postponed := Fixture{Status: "POSTPONED", KickoffAt: now.Add(-30 * time.Hour)}
	fresh, old := now.Add(-time.Hour), now.Add(-7*time.Hour)

	for _, tc := range []struct {
		name  string
		fix   Fixture
		price float64
		state string
		seen  time.Time
		want  int
	}{
		{"current price", upcoming, 1.5, OddsStateDynamic, fresh, 1},
		{"no price", upcoming, 0, OddsStateDynamic, fresh, 0},
		{"invalid price", upcoming, 1, OddsStateDynamic, fresh, 0},
		{"below floor", upcoming, 1.05, OddsStateDynamic, fresh, 0},
		{"price too old", upcoming, 1.5, OddsStateDynamic, old, 0},
		{"no longer offered", upcoming, 1.5, OddsStateTemporarilyUnavailable, fresh, 0},
		{"odds record missing", upcoming, 0, OddsStateUnavailable, fresh, 0},
		{"markets closed at kickoff", kickedOff, 1.5, OddsStateTemporarilyUnavailable, fresh, 1},
		{"postponed needs a current price", postponed, 1.5, OddsStateDynamic, old, 0},
		{"locked", finished, 1.5, OddsStateLocked, old, 1},
		{"locked without a price", finished, 0, OddsStateLocked, old, 0},
	} {
		sel := RecommendedSelection{DecimalOdds: tc.price, OddsLifecycleState: tc.state, OddsUpdatedAt: tc.seen}
		got := keepQualifiedRecommendations(RecommendedDayResponse{
			Summary:                 RecommendedSummary{RecommendedFixtures: 9, TotalRecommendations: 9},
			Fixtures:                []RecommendedFixtureCard{{Fixture: tc.fix, Selections: []RecommendedSelection{sel}}},
			FeaturePicks:            []RecommendedFeaturePick{{Fixture: tc.fix, Selection: sel}},
			ProbabilityOnlyFixtures: []ProbabilityOnlyFixture{{Fixture: upcoming}},
		}, 1.08, now, 6*time.Hour)
		if len(got.Fixtures) != tc.want || len(got.FeaturePicks) != tc.want ||
			got.Summary.RecommendedFixtures != tc.want || got.Summary.TotalRecommendations != tc.want ||
			len(got.ProbabilityOnlyFixtures) != 0 {
			t.Errorf("%s: want %d everywhere and no unpriced games, got %+v", tc.name, tc.want, got)
		}
	}
}

func TestUnchangedPriceStaysFreshWhileStillOffered(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 19, 12, 0, 0, 0, time.UTC)
	lastMoved := now.Add(-20 * time.Hour)
	event := odds.EventOdds{LastRead: now.Add(-time.Minute), Markets: []odds.MarketOdds{{
		Key: "h2h", LastUpdate: lastMoved, Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 1.5}},
	}}}
	price := indexEventMarketPrices(event, now, 6*time.Hour)["RESULT_1X2|HOME"]
	if price.Stale || !price.UpdatedAt.Equal(lastMoved) || !price.ConfirmedAt.Equal(event.LastRead) {
		t.Fatalf("a price read a minute ago must be fresh, got %+v", price)
	}
	event.LastRead = now.Add(-7 * time.Hour)
	if !indexEventMarketPrices(event, now, 6*time.Hour)["RESULT_1X2|HOME"].Stale {
		t.Fatal("a price last read 7 hours ago must be stale")
	}
}
