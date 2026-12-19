package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"football-forecasting/go/api/internal/odds"
	"football-forecasting/go/api/internal/sportybetdirect"
)

type spySportyBetProvider struct {
	calls atomic.Int32
	snap  odds.DayOddsSnapshot
	err   error
}

func (s *spySportyBetProvider) FetchSoccerDayOdds(_ context.Context, _, _ time.Time, _ bool) (odds.DayOddsSnapshot, error) {
	s.calls.Add(1)
	return s.snap, s.err
}

type fakeSportyBetQuoteStore struct {
	*recommendedStoreStub
	dayInput       RecommendedDayInput
	recordCalls    int
	recordedQuotes []RecommendationOddsQuote
	seenUniqueKeys map[string]struct{}
}

func (f *fakeSportyBetQuoteStore) RecommendedDayData(_ context.Context, _ FixtureFilters) (RecommendedDayInput, error) {
	return f.dayInput, nil
}

func (f *fakeSportyBetQuoteStore) RecordRecommendationOddsQuotes(_ context.Context, quotes []RecommendationOddsQuote) (int, error) {
	f.recordCalls++
	if f.seenUniqueKeys == nil {
		f.seenUniqueKeys = make(map[string]struct{})
	}
	inserted := 0
	for _, q := range quotes {
		key := q.FixtureID + "|" + q.Provider + "|" + q.BookmakerKey + "|" + q.MarketID + "|" + q.SelectionKey + "|" + q.CaptureBucketUTC.UTC().Format(time.RFC3339)
		if _, dup := f.seenUniqueKeys[key]; dup {
			continue
		}
		f.seenUniqueKeys[key] = struct{}{}
		f.recordedQuotes = append(f.recordedQuotes, q)
		inserted++
	}
	return inserted, nil
}

func TestSportyBetDirectHealthEndpoint(t *testing.T) {
	application := newAdminTestApp(&syncRunnerStub{})

	req := localAdminTestRequest(http.MethodGet, "/v1/admin/odds/health", nil)
	rec := httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 OK from /v1/admin/odds/health, got %d (%s)", rec.Code, rec.Body.String())
	}
	var payload struct {
		Provider odds.ProviderHealth        `json:"provider"`
		Sync     SportyBetDirectSyncProgress `json:"sync"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("decode health payload: %v", err)
	}
	if payload.Provider.Provider != sportybetdirect.ProviderName {
		t.Fatalf("expected provider=%s, got %s", sportybetdirect.ProviderName, payload.Provider.Provider)
	}
	if payload.Provider.Healthy {
		t.Fatalf("fresh client with zero successful fetches must not report healthy")
	}
	if payload.Sync.Lifecycle != odds.SyncLifecycleIdle {
		t.Fatalf("expected IDLE sync lifecycle when sync disabled, got %s", payload.Sync.Lifecycle)
	}
}

func TestCollectSportyBetDirectPreMatchQuotesDisabledByDefault(t *testing.T) {
	spy := &spySportyBetProvider{}
	store := &fakeSportyBetQuoteStore{}
	application := New(Config{SportyBetDirectSyncEnabled: false}, nil, nil, &recommendedStoreStub{})
	application.oddsProvider = spy

	res, err := application.CollectSportyBetDirectPreMatchQuotes(context.Background(), time.Now().UTC())
	if err != nil {
		t.Fatalf("unexpected error when disabled: %v", err)
	}
	if res.SkippedReason != "SPORTYBET_DIRECT_SYNC_DISABLED" {
		t.Fatalf("expected SPORTYBET_DIRECT_SYNC_DISABLED, got %+v", res)
	}
	if spy.calls.Load() != 0 || store.recordCalls != 0 {
		t.Fatalf("expected 0 provider calls and 0 store writes when disabled, got calls=%d writes=%d", spy.calls.Load(), store.recordCalls)
	}
}

func TestAllExcludedGoalsMarketsSupportedAndMetadataPreserved(t *testing.T) {
	now := time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(4 * time.Hour)
	input := RecommendedDayInput{
		Date:     "2026-12-18",
		Timezone: "Africa/Lagos",
		Fixtures: []RecommendedFixtureInput{{
			Fixture: Fixture{
				ID:        "fx-excl-1",
				KickoffAt: kickoff,
				Status:    "SCHEDULED",
				Home:      Team{ID: "h1", Name: "Arsenal"},
				Away:      Team{ID: "a1", Name: "Chelsea"},
			},
			HomeAliases: []string{"Arsenal"},
			AwayAliases: []string{"Chelsea"},
			Markets: []QualifyingMarketEntry{
				{MarketID: "EXCLUDED_TOTAL_GOALS", SelectionKey: "NOT_0"},
				{MarketID: "EXCLUDED_HOME_GOALS", SelectionKey: "NOT_2"},
				{MarketID: "EXCLUDED_AWAY_GOALS", SelectionKey: "NOT_3_PLUS"},
			},
		}},
	}
	snap := odds.DayOddsSnapshot{
		Provider:  sportybetdirect.ProviderName,
		Bookmaker: odds.BookmakerSportyBetNG,
		Region:    "ng",
		FetchedAt: now,
		Events: []odds.EventOdds{{
			EventID:       "sr:match:1001",
			CommenceTime:  kickoff,
			HomeTeam:      "Arsenal",
			AwayTeam:      "Chelsea",
			BookmakerKey:  odds.BookmakerSportyBetNG,
			BookmakerName: odds.BookmakerTitleSportyBetNG,
			LastUpdate:    now,
			Markets: []odds.MarketOdds{
				{
					Key:        "excluded_total_goals",
					LastUpdate: now,
					Outcomes:   []odds.OutcomeOdds{{Name: "0", Price: 1.09, Period: "ft", QuoteID: "q-total-0"}},
				},
				{
					Key:        "excluded_home_goals",
					LastUpdate: now,
					Outcomes:   []odds.OutcomeOdds{{Name: "2", Price: 1.27, Period: "ft", QuoteID: "q-home-2"}},
				},
				{
					Key:        "excluded_away_goals",
					LastUpdate: now,
					Outcomes:   []odds.OutcomeOdds{{Name: "3+", Price: 1.14, Period: "ft", QuoteID: "q-away-3plus"}},
				},
			},
		}},
	}
	quotes := BuildRecommendationOddsQuotes(input, snap, nil, now, 6*time.Hour)
	if len(quotes) != 3 {
		t.Fatalf("expected 3 Excluded Goals quotes, got %d", len(quotes))
	}
	expected := map[string]struct {
		price   float64
		quoteID string
	}{
		"EXCLUDED_TOTAL_GOALS|NOT_0": {1.09, "q-total-0"},
		"EXCLUDED_HOME_GOALS|NOT_2":  {1.27, "q-home-2"},
		"EXCLUDED_AWAY_GOALS|NOT_3_PLUS": {1.14, "q-away-3plus"},
	}
	for _, q := range quotes {
		key := q.MarketID + "|" + q.SelectionKey
		exp, ok := expected[key]
		if !ok {
			t.Fatalf("unexpected quote key %s", key)
		}
		if q.Provider != sportybetdirect.ProviderName || q.BookmakerKey != odds.BookmakerSportyBetNG {
			t.Fatalf("unexpected provenance on %s: %+v", key, q)
		}
		if q.QuoteStatus != quoteStatusAvailable {
			t.Fatalf("expected %s AVAILABLE, got %s", key, q.QuoteStatus)
		}
		if q.DecimalOdds == nil || *q.DecimalOdds != exp.price {
			t.Fatalf("expected %s price %.2f, got %v", key, exp.price, q.DecimalOdds)
		}
		if q.ProviderEventID == nil || *q.ProviderEventID != "sr:match:1001" {
			t.Fatalf("missing ProviderEventID on %s: %+v", key, q)
		}
		if q.ProviderQuoteID == nil || *q.ProviderQuoteID != exp.quoteID {
			t.Fatalf("expected ProviderQuoteID=%s on %s, got %+v", exp.quoteID, key, q.ProviderQuoteID)
		}
		if q.MarketPeriod == nil || *q.MarketPeriod != "ft" {
			t.Fatalf("expected MarketPeriod=ft on %s, got %+v", key, q.MarketPeriod)
		}
	}
}

func TestUnsupportedStaleAndInvalidQuotesNeverEligible(t *testing.T) {
	now := time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(4 * time.Hour)
	staleTime := now.Add(-8 * time.Hour)
	pt := func(v float64) *float64 { return &v }
	input := RecommendedDayInput{
		Date:     "2026-12-18",
		Timezone: "UTC",
		Fixtures: []RecommendedFixtureInput{{
			Fixture: Fixture{
				ID:        "fx-edge-1",
				KickoffAt: kickoff,
				Status:    "SCHEDULED",
				Home:      Team{ID: "h1", Name: "Arsenal"},
				Away:      Team{ID: "a1", Name: "Chelsea"},
			},
			HomeAliases: []string{"Arsenal"},
			AwayAliases: []string{"Chelsea"},
			Markets: []QualifyingMarketEntry{
				{MarketID: "CORNERS_TOTAL_9_5", SelectionKey: "OVER"},
				{MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5"},
				{MarketID: "EXCLUDED_TOTAL_GOALS", SelectionKey: "NOT_1"},
			},
		}},
	}
	snap := odds.DayOddsSnapshot{
		Provider:  sportybetdirect.ProviderName,
		Bookmaker: odds.BookmakerSportyBetNG,
		FetchedAt: now,
		Events: []odds.EventOdds{{
			EventID:       "sr:match:2002",
			CommenceTime:  kickoff,
			HomeTeam:      "Arsenal",
			AwayTeam:      "Chelsea",
			BookmakerKey:  odds.BookmakerSportyBetNG,
			BookmakerName: odds.BookmakerTitleSportyBetNG,
			LastUpdate:    staleTime,
			Markets: []odds.MarketOdds{
				{
					Key:        "team_total_home",
					LastUpdate: staleTime,
					Outcomes:   []odds.OutcomeOdds{{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.24}},
				},
				{
					Key:        "excluded_total_goals",
					LastUpdate: now,
					Outcomes:   []odds.OutcomeOdds{{Name: "1", Price: 0.95, Period: "ft"}},
				},
			},
		}},
	}
	quotes := BuildRecommendationOddsQuotes(input, snap, nil, now, 6*time.Hour)
	byKey := make(map[string]RecommendationOddsQuote, len(quotes))
	for _, q := range quotes {
		byKey[q.MarketID+"|"+q.SelectionKey] = q
	}
	if q := byKey["CORNERS_TOTAL_9_5|OVER"]; q.QuoteStatus != quoteStatusUnsupported || q.DecimalOdds != nil {
		t.Fatalf("expected UNSUPPORTED with nil odds, got %+v", q)
	}
	if q := byKey["TEAM_GOALS|HOME_UNDER_3_5"]; q.QuoteStatus != quoteStatusStale || q.DecimalOdds != nil {
		t.Fatalf("expected STALE with nil odds, got %+v", q)
	}
	if q := byKey["EXCLUDED_TOTAL_GOALS|NOT_1"]; q.QuoteStatus == quoteStatusAvailable || q.DecimalOdds != nil {
		t.Fatalf("invalid decimal odds (0.95) must not be marked AVAILABLE, got %+v", q)
	}
}

func TestCollectSportyBetDirectIdempotentPersistenceAndHistoricalProvenance(t *testing.T) {
	now := time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(4 * time.Hour)
	pt := func(v float64) *float64 { return &v }
	bucket := now.Truncate(oddsCaptureBucketInterval)

	// Pre-seed historical quotes from retired providers to prove they remain untouched.
	historicalRelay := RecommendationOddsQuote{
		FixtureID: "fx-hist-1", MatchdayDate: "2026-12-17", Provider: "oddsrelay",
		BookmakerKey: "sportybet_ng", BookmakerName: "SportyBet NG",
		MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5",
		QuoteStatus: quoteStatusAvailable, DecimalOdds: pt(1.25),
		CapturedAt: now.Add(-24 * time.Hour), CaptureBucketUTC: bucket.Add(-24 * time.Hour),
	}
	historicalFeeds := RecommendationOddsQuote{
		FixtureID: "fx-hist-1", MatchdayDate: "2026-12-17", Provider: "oddfeeds",
		BookmakerKey: "oddfeeds_55_1xbet", BookmakerName: "1xBet",
		MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5",
		QuoteStatus: quoteStatusAvailable, DecimalOdds: pt(1.29),
		CapturedAt: now.Add(-24 * time.Hour), CaptureBucketUTC: bucket.Add(-24 * time.Hour),
	}
	store := &fakeSportyBetQuoteStore{
		recordedQuotes: []RecommendationOddsQuote{historicalRelay, historicalFeeds},
		seenUniqueKeys: map[string]struct{}{
			historicalRelay.FixtureID + "|oddsrelay|sportybet_ng|TEAM_GOALS|HOME_UNDER_3_5|" + historicalRelay.CaptureBucketUTC.UTC().Format(time.RFC3339): {},
			historicalFeeds.FixtureID + "|oddfeeds|oddfeeds_55_1xbet|TEAM_GOALS|HOME_UNDER_3_5|" + historicalFeeds.CaptureBucketUTC.UTC().Format(time.RFC3339): {},
		},
		dayInput: RecommendedDayInput{
			// The store returns no date here: the collection covers several match days.
			Fixtures: []RecommendedFixtureInput{{
				Fixture: Fixture{
					ID: "fx-live-1", KickoffAt: kickoff, Status: "SCHEDULED",
					Home: Team{ID: "t1", Name: "Arsenal"}, Away: Team{ID: "t2", Name: "Chelsea"},
				},
				HomeAliases: []string{"Arsenal"},
				AwayAliases: []string{"Chelsea"},
				Markets: []QualifyingMarketEntry{
					{MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_3_5"},
					{MarketID: "EXCLUDED_TOTAL_GOALS", SelectionKey: "NOT_0"},
				},
			}},
		},
	}
	spy := &spySportyBetProvider{
		snap: odds.DayOddsSnapshot{
			Provider: sportybetdirect.ProviderName, Bookmaker: odds.BookmakerSportyBetNG, FetchedAt: now,
			Events: []odds.EventOdds{{
				EventID: "sr:match:3003", HomeTeam: "Arsenal", AwayTeam: "Chelsea", CommenceTime: kickoff,
				BookmakerKey: odds.BookmakerSportyBetNG, BookmakerName: odds.BookmakerTitleSportyBetNG, LastUpdate: now,
				Markets: []odds.MarketOdds{
					{
						Key: "team_total_home", LastUpdate: now,
						Outcomes: []odds.OutcomeOdds{{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.24, QuoteID: "q-u35", Period: "ft"}},
					},
					{
						Key: "excluded_total_goals", LastUpdate: now,
						Outcomes: []odds.OutcomeOdds{{Name: "0", Price: 1.09, QuoteID: "q-not0", Period: "ft"}},
					},
				},
			}},
		},
	}
	application := &App{
		config: Config{
			SportyBetDirectSyncEnabled:   true,
			SportyBetDirectMaxStaleness:  6 * time.Hour,
		},
		oddsProvider: spy,
		product:      store,
	}

	res1, err := application.CollectSportyBetDirectPreMatchQuotes(context.Background(), now)
	if err != nil {
		t.Fatalf("first collection failed: %v", err)
	}
	if res1.QuotesBuilt != 2 || res1.QuotesPersisted != 2 {
		t.Fatalf("expected 2 built and 2 persisted quotes, got %+v", res1)
	}

	// Second pass in the same 15-minute bucket must be idempotent (0 new inserts).
	res2, err := application.CollectSportyBetDirectPreMatchQuotes(context.Background(), now.Add(2*time.Minute))
	if err != nil {
		t.Fatalf("second collection failed: %v", err)
	}
	if res2.QuotesPersisted != 0 {
		t.Fatalf("expected 0 duplicate inserts in same bucket, got %d", res2.QuotesPersisted)
	}
	if len(store.recordedQuotes) != 4 {
		t.Fatalf("expected 2 historical + 2 new sportybet_direct quotes, got %d", len(store.recordedQuotes))
	}
	if day := store.recordedQuotes[2].MatchdayDate; day != "2026-12-18" {
		t.Fatalf("quote match day = %q, want the fixture's Lagos date", day)
	}
	if store.recordedQuotes[0].Provider != "oddsrelay" || store.recordedQuotes[1].Provider != "oddfeeds" {
		t.Fatalf("historical provenance was modified: %+v", store.recordedQuotes[:2])
	}
}

func TestRecommendedSingleProviderFailureHasNoHiddenFallback(t *testing.T) {
	now := time.Now().UTC()
	kickoff := now.Add(4 * time.Hour)
	input := RecommendedDayInput{
		Date:                      now.Format("2006-01-02"),
		Timezone:                  "UTC",
		GlobalDefaultThresholdPct: 75,
		PolicyVersion:             1,
		TotalFixtures:             1,
		Fixtures: []RecommendedFixtureInput{{
			Competition: Competition{ID: "c1", Name: "Premier League"},
			Fixture: Fixture{
				ID: "11111111-1111-1111-1111-111111111111", KickoffAt: kickoff, Status: "SCHEDULED",
				Home: Team{ID: "t1", Name: "Arsenal"}, Away: Team{ID: "t2", Name: "Chelsea"},
			},
			HomeAliases:     []string{"Arsenal"},
			AwayAliases:     []string{"Chelsea"},
			QualifyingCount: 1,
			Markets: []QualifyingMarketEntry{{
				MarketID: "TEAM_GOALS", MarketName: "Team Goals", Category: "TEAM_GOALS",
				SelectionKey: "HOME_UNDER_3_5", SelectionLabel: "Home Under 3.5",
				Probability: 0.84, ProbabilityPct: 84, ThresholdPct: 75,
				ThresholdSource: "GLOBAL_DEFAULT", ModelID: "m1", ModelVersion: "v1", ForecastID: "f1",
			}},
		}},
	}
	spy := &spySportyBetProvider{
		err: &odds.ProviderError{
			Status:  odds.StatusUnavailable,
			Code:    "upstream_down",
			Message: "SportyBet NG temporarily unreachable",
		},
	}
	application := New(Config{}, nil, nil, &recommendedStoreStub{dayInput: input})
	application.oddsProvider = spy

	req := httptest.NewRequest(http.MethodGet, "/v1/recommended?date="+input.Date+"&timezone=UTC", nil)
	rec := httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d (%s)", rec.Code, rec.Body.String())
	}
	var payload RecommendedDayResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	if payload.OddsProvider.Status != odds.StatusUnavailable {
		t.Fatalf("expected UNAVAILABLE status, got %+v", payload.OddsProvider)
	}
	if len(payload.Fixtures) != 0 {
		t.Fatalf("expected 0 recommended fixtures on provider failure, got %d", len(payload.Fixtures))
	}
	if spy.calls.Load() != 1 {
		t.Fatalf("expected exactly 1 provider call with no fallback, got %d", spy.calls.Load())
	}
}

func TestHistoricalOddsProvenancePreservedInQuotes(t *testing.T) {
	now := time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(4 * time.Hour)
	input := RecommendedDayInput{
		Date:     "2026-12-18",
		Timezone: "Africa/Lagos",
		Fixtures: []RecommendedFixtureInput{{
			Fixture: Fixture{
				ID:        "fx-1",
				KickoffAt: kickoff,
				Status:    "SCHEDULED",
				Home:      Team{ID: "h1", Name: "Arsenal"},
				Away:      Team{ID: "a1", Name: "Chelsea"},
			},
			HomeAliases: []string{"Arsenal"},
			AwayAliases: []string{"Chelsea"},
			Markets: []QualifyingMarketEntry{{
				MarketID:     "EXCLUDED_TOTAL_GOALS",
				SelectionKey: "NOT_0",
			}},
		}},
	}
	snap := odds.DayOddsSnapshot{
		Provider:  sportybetdirect.ProviderName,
		Bookmaker: odds.BookmakerSportyBetNG,
		Region:    "ng",
		FetchedAt: now,
		Events: []odds.EventOdds{{
			EventID:       "sr:match:999",
			CommenceTime:  kickoff,
			HomeTeam:      "Arsenal",
			AwayTeam:      "Chelsea",
			BookmakerKey:  odds.BookmakerSportyBetNG,
			BookmakerName: odds.BookmakerTitleSportyBetNG,
			LastUpdate:    now,
			Markets: []odds.MarketOdds{{
				Key:        "excluded_total_goals",
				LastUpdate: now,
				Outcomes:   []odds.OutcomeOdds{{Name: "0", Price: 1.09, Period: "ft"}},
			}},
		}},
	}
	quotes := BuildRecommendationOddsQuotes(input, snap, nil, now, 6*time.Hour)
	if len(quotes) != 1 {
		t.Fatalf("expected 1 quote, got %d", len(quotes))
	}
	if quotes[0].Provider != sportybetdirect.ProviderName || quotes[0].QuoteStatus != quoteStatusAvailable {
		t.Fatalf("unexpected quote: %+v", quotes[0])
	}
	if quotes[0].DecimalOdds == nil || *quotes[0].DecimalOdds != 1.09 {
		t.Fatalf("expected decimal odds 1.09, got %v", quotes[0].DecimalOdds)
	}
}
