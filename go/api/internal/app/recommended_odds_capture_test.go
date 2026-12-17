package app

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

func buildOddsCaptureTestInput(now time.Time) (RecommendedDayInput, oddsrelay.DayOddsSnapshot) {
	preKickoff := now.Add(2 * time.Hour)
	postKickoff := now.Add(-15 * time.Minute)
	freshObs := now.Add(-20 * time.Minute)
	staleObs := now.Add(-8 * time.Hour)

	input := RecommendedDayInput{
		Date:     "2026-12-17",
		Timezone: "Africa/Lagos",
		Fixtures: []RecommendedFixtureInput{
			{
				Fixture: Fixture{
					ID:        "fx-1",
					KickoffAt: preKickoff,
					Home:      Team{Name: "Arsenal"},
					Away:      Team{Name: "Chelsea"},
				},
				HomeAliases: []string{"Arsenal"},
				AwayAliases: []string{"Chelsea"},
				Markets: []QualifyingMarketEntry{
					{MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5"},
					{MarketID: "TOTAL_GOALS_4_5", SelectionKey: "UNDER"},
					{MarketID: "BTTS", SelectionKey: "NO"},
					{MarketID: "CORRECT_SCORE", SelectionKey: "1_0"},
				},
			},
			{
				Fixture: Fixture{
					ID:        "fx-post",
					KickoffAt: postKickoff,
					Home:      Team{Name: "A"},
					Away:      Team{Name: "B"},
				},
				Markets: []QualifyingMarketEntry{{MarketID: "RESULT_1X2", SelectionKey: "HOME"}},
			},
		},
	}

	awayPt := 4.5
	totPt := 4.5
	snapshot := oddsrelay.DayOddsSnapshot{
		Events: []oddsrelay.EventOdds{
			{
				EventID:      "ev-1",
				CommenceTime: preKickoff,
				HomeTeam:     "Arsenal",
				AwayTeam:     "Chelsea",
				LastUpdate:   freshObs,
				Markets: []oddsrelay.MarketOdds{
					{
						Key:        "team_total_away",
						LastUpdate: freshObs,
						Outcomes:   []oddsrelay.OutcomeOdds{{Side: "under", Point: &awayPt, Price: 1.07, Unit: "goals"}},
					},
					{
						Key:        "over_under",
						LastUpdate: staleObs,
						Outcomes:   []oddsrelay.OutcomeOdds{{Side: "under", Point: &totPt, Price: 1.12, Unit: "goals"}},
					},
				},
			},
		},
	}
	return input, snapshot
}

func indexQuotesByMarket(quotes []RecommendationOddsQuote) map[string]RecommendationOddsQuote {
	out := make(map[string]RecommendationOddsQuote, len(quotes))
	for _, q := range quotes {
		out[q.MarketID+"|"+q.SelectionKey] = q
	}
	return out
}

func TestBuildRecommendationOddsQuotesStatuses(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 7, 0, 0, time.UTC)
	input, snapshot := buildOddsCaptureTestInput(now)

	quotes := BuildRecommendationOddsQuotes(input, snapshot, nil, now, 6*time.Hour)
	if len(quotes) != 4 {
		t.Fatalf("expected 4 pre-kickoff quotes (excluding fx-post), got %d", len(quotes))
	}
	byKey := indexQuotesByMarket(quotes)

	avail := byKey["TEAM_GOALS|AWAY_UNDER_4_5"]
	if avail.QuoteStatus != quoteStatusAvailable || avail.DecimalOdds == nil || *avail.DecimalOdds != 1.07 {
		t.Fatalf("expected AVAILABLE 1.07, got %+v", avail)
	}
	if stale := byKey["TOTAL_GOALS_4_5|UNDER"]; stale.QuoteStatus != quoteStatusStale || stale.DecimalOdds != nil {
		t.Fatalf("expected STALE with nil odds, got %+v", stale)
	}
	if missing := byKey["BTTS|NO"]; missing.QuoteStatus != quoteStatusMissing || missing.DecimalOdds != nil {
		t.Fatalf("expected MISSING with nil odds, got %+v", missing)
	}
	if unsup := byKey["CORRECT_SCORE|1_0"]; unsup.QuoteStatus != quoteStatusUnsupported {
		t.Fatalf("expected UNSUPPORTED, got %+v", unsup)
	}
}

func TestBuildRecommendationOddsQuotesProviderUnavailable(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 7, 0, 0, time.UTC)
	input, _ := buildOddsCaptureTestInput(now)
	provErr := &oddsrelay.ProviderError{Status: oddsrelay.StatusRateLimited, Code: "rate_limited"}

	quotes := BuildRecommendationOddsQuotes(input, oddsrelay.DayOddsSnapshot{}, provErr, now, 6*time.Hour)
	byKey := indexQuotesByMarket(quotes)
	q := byKey["TEAM_GOALS|AWAY_UNDER_4_5"]
	if q.QuoteStatus != quoteStatusUnavailable || q.ErrorCode == nil || *q.ErrorCode != "rate_limited" {
		t.Fatalf("expected UNAVAILABLE with error_code=rate_limited, got %+v", q)
	}
	if quotes[0].CaptureBucketUTC != time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC) {
		t.Fatalf("expected 15m truncated capture bucket, got %v", quotes[0].CaptureBucketUTC)
	}
}

type fakeOddsQuoteRecorder struct {
	mu           sync.Mutex
	failAttempts int
	calls        int
	recorded     int
}

func (f *fakeOddsQuoteRecorder) RecordRecommendationOddsQuotes(
	_ context.Context,
	quotes []RecommendationOddsQuote,
) (int, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls++
	if f.calls <= f.failAttempts {
		return 0, errors.New("temporary write error")
	}
	f.recorded += len(quotes)
	return len(quotes), nil
}

func TestOddsQuoteCaptureWriterRetryAndFlush(t *testing.T) {
	rec := &fakeOddsQuoteRecorder{failAttempts: 1}
	w := NewOddsQuoteCaptureWriter(rec)
	w.retryDelay = 5 * time.Millisecond

	w.Enqueue([]RecommendationOddsQuote{{FixtureID: "fx-1", MarketID: "TEAM_GOALS"}})
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if err := w.Flush(ctx); err != nil {
		t.Fatalf("flush failed: %v", err)
	}
	st := w.Stats()
	if st.Enqueued != 1 || st.Written != 1 || st.Retried != 1 || st.Failed != 0 {
		t.Fatalf("unexpected capture writer stats: %+v", st)
	}
}
