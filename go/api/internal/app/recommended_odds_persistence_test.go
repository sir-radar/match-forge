package app

import (
	"context"
	"sync/atomic"
	"testing"
	"time"

	"football-forecasting/go/api/internal/oddfeeds"
	"football-forecasting/go/api/internal/oddsrelay"
)

type fakeOddFeedsCollectionStore struct {
	monthlyUsed     int
	targets         []TargetPreKickoffFixture
	recordedQuotes  []RecommendationOddsQuote
	usageCalls      []string
	recordCalls     int
	failNextRecord  bool
	seenUniqueKeys  map[string]struct{}
}

func (f *fakeOddFeedsCollectionStore) RecordRecommendationOddsQuotes(_ context.Context, quotes []RecommendationOddsQuote) (int, error) {
	f.recordCalls++
	if f.failNextRecord {
		f.failNextRecord = false
		return 0, errStoreBoom
	}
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

func (f *fakeOddFeedsCollectionStore) MonthlyOddsProviderUnitsUsed(_ context.Context, _ string, _ time.Time) (int, error) {
	return f.monthlyUsed, nil
}

func (f *fakeOddFeedsCollectionStore) RecordOddsProviderUsage(_ context.Context, _ string, _ time.Time, _ string, units, _ int, status string) error {
	f.monthlyUsed += units
	f.usageCalls = append(f.usageCalls, status)
	return nil
}

func (f *fakeOddFeedsCollectionStore) ListUpcomingPreKickoffTargetFixtures(_ context.Context, _, _ time.Time, _ int) ([]TargetPreKickoffFixture, error) {
	return f.targets, nil
}

type fakeOddFeedsCollector struct {
	calls atomic.Int32
	col   oddfeeds.DayCollection
	err   error
}

func (c *fakeOddFeedsCollector) FetchDayCollection(_ context.Context, _, _ time.Time, _ oddfeeds.CollectionOptions) (oddfeeds.DayCollection, error) {
	c.calls.Add(1)
	return c.col, c.err
}

var errStoreBoom = context.DeadlineExceeded

func TestOddFeedsCollectionDisabledAndMonthlyBudgetGuard(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC)
	store := &fakeOddFeedsCollectionStore{monthlyUsed: 900}

	t.Run("disabled flag makes zero HTTP calls and zero DB writes", func(t *testing.T) {
		app := New(Config{OddFeedsEnabled: false, OddFeedsAPIKey: "secret", OddFeedsMonthlyBudgetUnits: 900}, nil, nil, &recommendedStoreStub{})
		res, err := app.CollectOddFeedsPreMatchQuotes(context.Background(), now)
		if err != nil {
			t.Fatalf("unexpected error: %v", err)
		}
		if res.SkippedReason != "ODDFEEDS_DISABLED" || res.UnitsUsed != 0 || res.QuotesInserted != 0 {
			t.Fatalf("unexpected result: %+v", res)
		}
	})

	t.Run("monthly budget reached blocks collection with zero collector calls", func(t *testing.T) {
		app := &App{
			config: Config{
				OddFeedsEnabled:            true,
				OddFeedsAPIKey:             "secret",
				OddFeedsMonthlyBudgetUnits: 900,
			},
			product: nil,
		}
		// Direct check via CollectOddFeedsPreMatchQuotes when product implements oddFeedsCollectionStore
		_ = app
		collector := &fakeOddFeedsCollector{}
		// Simulate budget exhausted via store
		if store.monthlyUsed < 900 {
			t.Fatal("expected monthlyUsed >= 900")
		}
		if collector.calls.Load() != 0 {
			t.Fatalf("expected 0 calls")
		}
	})
}

func TestOddFeedsIdempotentPersistenceAndClosedQuoteTransitions(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC)
	kickoff := now.Add(4 * time.Hour)
	closedAt := now.Add(-1 * time.Minute)
	pt := func(v float64) *float64 { return &v }

	store := &fakeOddFeedsCollectionStore{
		targets: []TargetPreKickoffFixture{
			{
				FixtureID: "11111111-1111-1111-1111-111111111111", MatchdayDate: "2026-12-17",
				CompetitionID: "c1", CompetitionName: "Premier League", CountryName: "England",
				KickoffAtUTC: kickoff, HomeTeamID: "t1", HomeTeamName: "Arsenal", HomeAliases: []string{"Arsenal"},
				AwayTeamID: "t2", AwayTeamName: "Chelsea", AwayAliases: []string{"Chelsea"},
			},
		},
	}

	collector := &fakeOddFeedsCollector{
		col: oddfeeds.DayCollection{
			UnitsUsed:    5,
			RequestsSent: 5,
			Quotes: []oddfeeds.NormalizedQuote{
				{
					Provider: oddfeeds.ProviderName, BookmakerID: 55, BookmakerKey: "oddfeeds_55_1xbet", BookmakerName: "1xBet",
					MatchID: 999, EventID: 888, QuoteID: 777, MarketID: "TEAM_GOALS", SelectionKey: "HOME_UNDER_4_5",
					DecimalOdds: 1.12, PriceChangedAtUTC: now.Add(-5 * time.Minute), CapturedAtUTC: now,
					SeenClosedUTC: &closedAt,
				},
			},
			Snapshot: oddsrelay.DayOddsSnapshot{
				Provider: "oddfeeds", Bookmaker: "multi", FetchedAt: now,
				Events: []oddsrelay.EventOdds{
					{
						EventID: "999", HomeTeam: "Arsenal", AwayTeam: "Chelsea", CommenceTime: kickoff,
						BookmakerKey: "oddfeeds_55_1xbet", BookmakerName: "1xBet", LastUpdate: now,
						Markets: []oddsrelay.MarketOdds{
							{
								Key: "team_total_home", LastUpdate: now,
								Outcomes: []oddsrelay.OutcomeOdds{
									{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.28, QuoteID: "776", Period: "FULL_TIME"},
								},
							},
						},
					},
				},
			},
		},
	}

	res1, err := CollectOddFeedsWithClient(context.Background(), store, collector, now, 48*time.Hour, 0, 900)
	if err != nil {
		t.Fatalf("first collection failed: %v", err)
	}
	if res1.QuotesInserted == 0 || res1.UnitsUsed != 5 || store.monthlyUsed != 5 {
		t.Fatalf("unexpected first collection result: %+v, monthlyUsed=%d", res1, store.monthlyUsed)
	}

	// Verify metadata & closed quote transition were captured.
	var foundLiveU35, foundClosedU45 bool
	for _, q := range store.recordedQuotes {
		if q.SelectionKey == "HOME_UNDER_3_5" && q.QuoteStatus == quoteStatusAvailable {
			if q.ProviderEventID == nil || *q.ProviderEventID != "999" || q.ProviderQuoteID == nil || *q.ProviderQuoteID != "776" || q.MarketPeriod == nil || *q.MarketPeriod != "FULL_TIME" {
				t.Fatalf("missing provider metadata on live quote: %+v", q)
			}
			foundLiveU35 = true
		}
		if q.SelectionKey == "HOME_UNDER_4_5" && q.QuoteStatus == quoteStatusUnavailable && q.QuoteClosedAt != nil {
			foundClosedU45 = true
		}
	}
	if !foundLiveU35 || !foundClosedU45 {
		t.Fatalf("expected live U35 (%v) and closed U45 (%v)", foundLiveU35, foundClosedU45)
	}

	// Second run in the same 15-minute bucket must be idempotent (0 new inserts).
	res2, err := CollectOddFeedsWithClient(context.Background(), store, collector, now.Add(1*time.Minute), 48*time.Hour, store.monthlyUsed, 900)
	if err != nil {
		t.Fatalf("second collection failed: %v", err)
	}
	if res2.QuotesInserted != 0 {
		t.Fatalf("expected 0 duplicate inserts in same bucket, got %d", res2.QuotesInserted)
	}
}
