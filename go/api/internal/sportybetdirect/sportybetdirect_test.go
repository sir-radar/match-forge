package sportybetdirect

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"

	"football-forecasting/go/api/internal/odds"
)

func newTestClient(t *testing.T, serverURL string) *Client {
	t.Helper()
	c := NewClient(serverURL, "ng")
	c.MinRequestInterval = 0
	c.RetryBaseDelay = 0
	c.RateLimitBaseDelay = 0
	c.RateLimitMaxDelay = 0
	c.Sleep = func(ctx context.Context, _ time.Duration) error { return ctx.Err() }
	return c
}

func TestNormalizeExcludedGoalsAndFirstHalfGuard(t *testing.T) {
	rev := RawEvent{
		EventID:           "sr:match:72221498",
		EstimateStartTime: time.Date(2026, 12, 19, 15, 0, 0, 0, time.UTC).UnixMilli(),
		HomeTeamName:      "Bournemouth",
		AwayTeamName:      "Coventry City",
		TournamentID:      "sr:tournament:17",
		RetrievedAtUTC:    time.Date(2026, 12, 18, 20, 0, 0, 0, time.UTC),
		Markets: []RawMarket{
			{
				ID: "450004", Desc: "Excluded Number of Goals", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "0", Desc: "0", Odds: "1.02", IsActive: 1},
					{ID: "1", Desc: "1", Odds: "1.10", IsActive: 1},
					{ID: "2", Desc: "2", Odds: "1.20", IsActive: 1},
					{ID: "3", Desc: "3", Odds: "1.23", IsActive: 1},
					{ID: "4", Desc: "4", Odds: "1.16", IsActive: 1},
					{ID: "5", Desc: "5+", Odds: "1.23", IsActive: 1},
				},
			},
			{
				ID: "450005", Desc: "Excluded Number of Goals - Home", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "0", Desc: "0", Odds: "1.07", IsActive: 1},
					{ID: "1", Desc: "1", Odds: "1.23", IsActive: 1},
					{ID: "2", Desc: "2", Odds: "1.29", IsActive: 1},
					{ID: "3", Desc: "3+", Odds: "1.60", IsActive: 1},
				},
			},
			{
				ID: "450006", Desc: "Excluded Number of Goals - Away", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "0", Desc: "0", Odds: "1.61", IsActive: 1},
					{ID: "1", Desc: "1", Odds: "1.48", IsActive: 1},
					{ID: "2", Desc: "2", Odds: "1.14", IsActive: 1},
					{ID: "3", Desc: "3+", Odds: "1.03", IsActive: 1},
				},
			},
			{
				ID: "810002", Desc: "Excluded Number of Goals - First Half", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "0", Desc: "0", Odds: "1.24", IsActive: 1},
				},
			},
			{
				ID: "16", Desc: "Asian Handicap -1.5", Specifier: "hcp=-1.5", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "1714", Desc: "Home (-1.5)", Odds: "2.00", IsActive: 1},
					{ID: "1715", Desc: "Away (+1.5)", Odds: "1.80", IsActive: 1},
				},
			},
			{
				ID: "18", Desc: "Over/Under", Specifier: "total=2.5", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "12", Desc: "Over 2.5", Odds: "1.72", IsActive: 1},
					{ID: "13", Desc: "Under 2.5", Odds: "2.15", IsActive: 1},
				},
			},
			{
				ID: "19", Desc: "Bournemouth Over/Under", Specifier: "total=1.5", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "12", Desc: "Over 1.5", Odds: "1.43", IsActive: 1},
					{ID: "13", Desc: "Under 1.5", Odds: "2.85", IsActive: 1},
				},
			},
			{
				ID: "20", Desc: "Coventry City Over/Under", Specifier: "total=1.5", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "12", Desc: "Over 1.5", Odds: "4.10", IsActive: 1},
					{ID: "13", Desc: "Under 1.5", Odds: "1.24", IsActive: 1},
				},
			},
			{
				ID: "29", Desc: "GG/NG", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "74", Desc: "Yes", Odds: "1.81", IsActive: 1},
					{ID: "76", Desc: "No", Odds: "2.00", IsActive: 1},
				},
			},
			{
				ID: "1", Desc: "1X2", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "1", Desc: "Home", Odds: "1.41", IsActive: 1},
					{ID: "2", Desc: "Draw", Odds: "5.52", IsActive: 1},
					{ID: "3", Desc: "Away", Odds: "7.72", IsActive: 1},
				},
			},
			{
				ID: "10", Desc: "Double Chance", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "9", Desc: "Home or Draw", Odds: "1.11", IsActive: 1},
					{ID: "10", Desc: "Home or Away", Odds: "1.17", IsActive: 1},
					{ID: "11", Desc: "Draw or Away", Odds: "2.80", IsActive: 1},
				},
			},
			{
				ID: "11", Desc: "Draw No Bet", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "4", Desc: "Home", Odds: "1.15", IsActive: 1},
					{ID: "5", Desc: "Away", Odds: "5.60", IsActive: 1},
				},
			},
			{
				ID: "999999", Desc: "Unsupported Exotic", Status: 0,
				Outcomes: []RawOutcome{{ID: "1", Desc: "Foo", Odds: "2.50", IsActive: 1}},
			},
		},
	}

	ev, rep := NormalizeEvent(rev, DefaultBookmakerKey, DefaultBookmakerName)
	if !rep.HasExcludedTotal || !rep.HasExcludedHome || !rep.HasExcludedAway {
		t.Fatalf("expected all 3 excluded goals markets, got total=%v home=%v away=%v",
			rep.HasExcludedTotal, rep.HasExcludedHome, rep.HasExcludedAway)
	}
	if rep.NonFullTimeSkipped != 1 {
		t.Fatalf("expected 1 non-full-time market skipped (810002), got %d", rep.NonFullTimeSkipped)
	}
	if len(rep.MissingCoreMarkets) != 0 {
		t.Fatalf("expected no missing core markets, got %v", rep.MissingCoreMarkets)
	}
	if rep.UnsupportedMarkets["999999:Unsupported Exotic"] != 1 {
		t.Fatalf("expected unsupported market tracked, got %v", rep.UnsupportedMarkets)
	}

	// Verify exact canonical selections including Asian Handicap sign convention and Excluded Goals buckets.
	got := make(map[string]float64)
	for _, m := range ev.Markets {
		for _, o := range m.Outcomes {
			cid, sel, ok := odds.NormalizeMarketSelection(m.Key, o)
			if !ok {
				t.Fatalf("NormalizeMarketSelection rejected (%s, %+v)", m.Key, o)
			}
			got[cid+"|"+sel] = o.Price
		}
	}
	wantKeys := []string{
		"EXCLUDED_TOTAL_GOALS|NOT_0", "EXCLUDED_TOTAL_GOALS|NOT_1", "EXCLUDED_TOTAL_GOALS|NOT_2",
		"EXCLUDED_TOTAL_GOALS|NOT_3", "EXCLUDED_TOTAL_GOALS|NOT_4", "EXCLUDED_TOTAL_GOALS|NOT_5_PLUS",
		"EXCLUDED_HOME_GOALS|NOT_0", "EXCLUDED_HOME_GOALS|NOT_1", "EXCLUDED_HOME_GOALS|NOT_2", "EXCLUDED_HOME_GOALS|NOT_3_PLUS",
		"EXCLUDED_AWAY_GOALS|NOT_0", "EXCLUDED_AWAY_GOALS|NOT_1", "EXCLUDED_AWAY_GOALS|NOT_2", "EXCLUDED_AWAY_GOALS|NOT_3_PLUS",
		"ASIAN_GOAL_HANDICAP|HOME_-1.5", "ASIAN_GOAL_HANDICAP|AWAY_-1.5",
		"TOTAL_GOALS_2_5|OVER", "TOTAL_GOALS_2_5|UNDER",
		"TEAM_GOALS|HOME_OVER_1_5", "TEAM_GOALS|AWAY_UNDER_1_5",
		"BTTS|YES", "BTTS|NO",
		"RESULT_1X2|HOME", "RESULT_1X2|DRAW", "RESULT_1X2|AWAY",
		"DOUBLE_CHANCE|HOME_OR_DRAW", "DOUBLE_CHANCE|AWAY_OR_DRAW", "DOUBLE_CHANCE|HOME_OR_AWAY",
		"DRAW_NO_BET|HOME", "DRAW_NO_BET|AWAY",
	}
	for _, k := range wantKeys {
		if _, ok := got[k]; !ok {
			t.Errorf("missing canonical key %s", k)
		}
	}
}

func TestNormalizeInvalidOddsAndInactiveMarkets(t *testing.T) {
	rev := RawEvent{
		EventID: "sr:match:1",
		Markets: []RawMarket{
			{
				ID: "1", Desc: "1X2", Status: 1, // suspended
				Outcomes: []RawOutcome{{ID: "1", Desc: "Home", Odds: "1.50", IsActive: 1}},
			},
			{
				ID: "29", Desc: "GG/NG", Status: 0,
				Outcomes: []RawOutcome{
					{ID: "74", Desc: "Yes", Odds: "1.00", IsActive: 1},  // invalid (<=1.01)
					{ID: "74", Desc: "Yes", Odds: "-2.00", IsActive: 1}, // invalid
					{ID: "74", Desc: "Yes", Odds: "NaN", IsActive: 1},   // invalid
					{ID: "74", Desc: "Yes", Odds: "abc", IsActive: 1},   // invalid
					{ID: "76", Desc: "No", Odds: "1.90", IsActive: 0},   // inactive
				},
			},
		},
	}
	ev, rep := NormalizeEvent(rev, DefaultBookmakerKey, DefaultBookmakerName)
	if len(ev.Markets) != 0 {
		t.Fatalf("expected 0 active valid markets, got %d", len(ev.Markets))
	}
	if rep.InactiveMarkets != 1 {
		t.Fatalf("expected 1 inactive market, got %d", rep.InactiveMarkets)
	}
	if rep.InactiveOutcomes != 1 {
		t.Fatalf("expected 1 inactive outcome, got %d", rep.InactiveOutcomes)
	}
	if rep.InvalidOddsCount != 4 {
		t.Fatalf("expected 4 invalid odds, got %d", rep.InvalidOddsCount)
	}
}

func TestClientErrorModesAndRateLimitRetry(t *testing.T) {
	t.Run("empty body", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(http.StatusOK)
		}))
		defer srv.Close()
		_, _, err := newTestClient(t, srv.URL).FetchEventDetail(context.Background(), "sr:match:1", false)
		var perr *odds.ProviderError
		if !errors.As(err, &perr) || perr.Code != "empty_body" {
			t.Fatalf("expected empty_body ProviderError, got %v", err)
		}
	})

	t.Run("malformed json", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			_, _ = w.Write([]byte("{not json"))
		}))
		defer srv.Close()
		_, _, err := newTestClient(t, srv.URL).FetchEventDetail(context.Background(), "sr:match:1", false)
		var perr *odds.ProviderError
		if !errors.As(err, &perr) || perr.Code != "malformed_json" {
			t.Fatalf("expected malformed_json ProviderError, got %v", err)
		}
	})

	t.Run("missing data field", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			_, _ = w.Write([]byte(`{"bizCode":10000,"message":"0#0","data":null}`))
		}))
		defer srv.Close()
		_, _, err := newTestClient(t, srv.URL).FetchEventDetail(context.Background(), "sr:match:1", false)
		var perr *odds.ProviderError
		if !errors.As(err, &perr) || perr.Code != "missing_data" {
			t.Fatalf("expected missing_data ProviderError, got %v", err)
		}
	})

	t.Run("http 200 rate limit retries then succeeds", func(t *testing.T) {
		var calls atomic.Int32
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			if calls.Add(1) == 1 {
				_, _ = w.Write([]byte(`{"bizCode":19001,"message":"Rate limit exceeded. Please try again later."}`))
				return
			}
			_, _ = w.Write([]byte(`{"bizCode":10000,"message":"0#0","data":{"eventId":"sr:match:1","homeTeamName":"A","awayTeamName":"B"}}`))
		}))
		defer srv.Close()
		ev, metrics, err := newTestClient(t, srv.URL).FetchEventDetail(context.Background(), "sr:match:1", false)
		if err != nil {
			t.Fatalf("expected retry success, got %v", err)
		}
		if ev.EventID != "sr:match:1" || metrics.Attempts != 2 || !metrics.RateLimitTriggered {
			t.Fatalf("unexpected retry outcome: ev=%+v metrics=%+v", ev, metrics)
		}
	})

	t.Run("http 503 retries and fails cleanly", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(http.StatusServiceUnavailable)
		}))
		defer srv.Close()
		c := newTestClient(t, srv.URL)
		c.MaxRetries = 1
		_, metrics, err := c.FetchEventDetail(context.Background(), "sr:match:1", false)
		if err == nil || metrics.Attempts != 2 || metrics.HTTPStatus != 503 {
			t.Fatalf("expected 503 failure after 2 attempts, got err=%v metrics=%+v", err, metrics)
		}
	})

	t.Run("timeout", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			select {
			case <-time.After(2 * time.Second):
			case <-r.Context().Done():
			}
		}))
		defer srv.Close()
		ctx, cancel := context.WithTimeout(context.Background(), 40*time.Millisecond)
		defer cancel()
		_, _, err := newTestClient(t, srv.URL).FetchEventDetail(ctx, "sr:match:1", false)
		if !errors.Is(err, context.DeadlineExceeded) {
			t.Fatalf("expected context deadline exceeded, got %v", err)
		}
	})

	t.Run("one slow response is retried", func(t *testing.T) {
		var calls atomic.Int32
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if calls.Add(1) == 1 {
				<-r.Context().Done()
				return
			}
			_, _ = w.Write([]byte(`{"bizCode":10000,"message":"0#0","data":{"eventId":"sr:match:1"}}`))
		}))
		defer srv.Close()
		c := newTestClient(t, srv.URL)
		c.HTTPClient = &http.Client{Timeout: 100 * time.Millisecond}
		ev, metrics, err := c.FetchEventDetail(context.Background(), "sr:match:1", false)
		if err != nil || ev.EventID != "sr:match:1" || metrics.Attempts != 2 {
			t.Fatalf("expected the retry to succeed, got ev=%+v metrics=%+v err=%v", ev, metrics, err)
		}
	})

	t.Run("a failed later page keeps the pages already read", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Query().Get("pageNum") != "1" {
				w.WriteHeader(http.StatusBadGateway)
				return
			}
			_, _ = w.Write([]byte(`{"bizCode":10000,"message":"0#0","data":{"totalNum":200,"tournaments":[{"id":"t","name":"T","events":[{"eventId":"sr:match:1","homeTeamName":"A","awayTeamName":"B"}]}]}}`))
		}))
		defer srv.Close()
		c := newTestClient(t, srv.URL)
		c.MaxRetries = 0
		snap, err := c.FetchSoccerDayOdds(context.Background(), time.Time{}, time.Time{}, false)
		if err != nil || !snap.Partial || len(snap.Events) != 1 {
			t.Fatalf("expected a partial snapshot, got %+v %v", snap, err)
		}
		if h := c.Health(); h.FailedRequests != 1 || h.SuccessfulRequests != 1 {
			t.Fatalf("expected the HTTP failure in health, got %+v", h)
		}
	})
}

func TestFetchUpcomingDeduplicatesAcrossPages(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		page := r.URL.Query().Get("pageNum")
		if page == "1" {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"bizCode": 10000, "message": "0#0",
				"data": map[string]any{
					"totalNum": 2,
					"tournaments": []map[string]any{{
						"id": "sr:tournament:17", "name": "Premier League",
						"events": []map[string]any{
							{"eventId": "sr:match:100", "homeTeamName": "A", "awayTeamName": "B", "markets": []any{map[string]any{"id": "1"}}},
						},
					}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"bizCode": 10000, "message": "0#0",
			"data": map[string]any{
				"totalNum": 2,
				"tournaments": []map[string]any{{
					"id": "sr:tournament:17", "name": "Premier League",
					"events": []map[string]any{
						// Duplicate with more markets should win.
						{"eventId": "sr:match:100", "homeTeamName": "A", "awayTeamName": "B", "markets": []any{map[string]any{"id": "1"}, map[string]any{"id": "29"}}},
						{"eventId": "sr:match:200", "homeTeamName": "C", "awayTeamName": "D", "markets": []any{map[string]any{"id": "1"}}},
					},
				}},
			},
		})
	}))
	defer srv.Close()

	events, metrics, err := newTestClient(t, srv.URL).FetchUpcomingEvents(context.Background(), 24, "", 3)
	if err != nil {
		t.Fatalf("FetchUpcomingEvents: %v", err)
	}
	if len(events) != 2 {
		t.Fatalf("expected 2 unique events, got %d", len(events))
	}
	if len(events[0].Markets) != 2 {
		t.Fatalf("expected richer duplicate record kept, got %d markets", len(events[0].Markets))
	}
	if metrics[1].DuplicateEvents != 1 {
		t.Fatalf("expected 1 duplicate counted on page 2, got %d", metrics[1].DuplicateEvents)
	}
}

func TestPollerPriceChangesStatusAvailabilityStaleAndRecovery(t *testing.T) {
	c := newTestClient(t, "http://127.0.0.1:0")
	c.StaleThreshold = 30 * time.Second
	p := NewPoller(c)

	t0 := time.Date(2026, 12, 18, 20, 0, 0, 0, time.UTC)
	ev1 := RawEvent{
		EventID: "sr:match:55", HomeTeamName: "Arsenal", AwayTeamName: "Chelsea",
		MatchStatus: "H1", Status: 1, SetScore: "0:0",
		Markets: []RawMarket{
			{ID: "1", Desc: "1X2", Status: 0, Outcomes: []RawOutcome{
				{ID: "1", Desc: "Home", Odds: "1.80", IsActive: 1},
				{ID: "2", Desc: "Draw", Odds: "3.40", IsActive: 1},
			}},
		},
	}
	pc, ac := p.ApplyObservation("sr:match:55", ev1, t0)
	if len(pc) != 0 || len(ac) != 0 {
		t.Fatalf("initial snapshot should not emit deltas: pc=%v ac=%v", pc, ac)
	}

	// Price change + score/status change + removed Draw + added Away + changed eventID
	ev2 := RawEvent{
		EventID: "sr:match:55-alt", HomeTeamName: "Arsenal", AwayTeamName: "Chelsea",
		MatchStatus: "H1", Status: 1, SetScore: "1:0",
		Markets: []RawMarket{
			{ID: "1", Desc: "1X2", Status: 0, Outcomes: []RawOutcome{
				{ID: "1", Desc: "Home", Odds: "1.35", IsActive: 1},
				{ID: "3", Desc: "Away", Odds: "6.50", IsActive: 1},
			}},
		},
	}
	pc, ac = p.ApplyObservation("sr:match:55", ev2, t0.Add(10*time.Second))
	if len(pc) != 1 || pc[0].OldOdds != 1.80 || pc[0].NewOdds != 1.35 {
		t.Fatalf("expected 1 price change 1.80->1.35, got %+v", pc)
	}
	types := make(map[string]bool)
	for _, a := range ac {
		types[a.ChangeType] = true
	}
	for _, want := range []string{"EVENT_ID_CHANGED", "STATUS_CHANGED", "SELECTION_ADDED", "SELECTION_REMOVED"} {
		if !types[want] {
			t.Errorf("missing availability change %s in %+v", want, ac)
		}
	}

	// Staleness detection
	if stale := p.MarkStale(t0.Add(2 * time.Minute)); stale != 2 {
		t.Fatalf("expected 2 stale selections after 2m, got %d", stale)
	}

	// Save & reload state (restart/recovery) without duplicating unchanged observations
	path := filepath.Join(t.TempDir(), "poll-state.json")
	if err := p.SaveState(path, PollReport{States: p.States}); err != nil {
		t.Fatalf("SaveState: %v", err)
	}
	p2 := NewPoller(c)
	if err := p2.LoadState(path); err != nil {
		t.Fatalf("LoadState: %v", err)
	}
	pc2, ac2 := p2.ApplyObservation("sr:match:55", RawEvent{
		EventID: "sr:match:55-alt", HomeTeamName: "Arsenal", AwayTeamName: "Chelsea",
		MatchStatus: "H1", Status: 1, SetScore: "1:0",
		Markets: ev2.Markets,
	}, t0.Add(20*time.Second))
	if len(pc2) != 0 || len(ac2) != 0 {
		t.Fatalf("unchanged observation after restart should emit no deltas: pc=%v ac=%v", pc2, ac2)
	}
}

func TestHealthAndAdaptivePollConfig(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"bizCode": 10000, "message": "0#0",
			"data": []map[string]any{{
				"id": "sr:tournament:17", "name": "Premier League",
				"events": []map[string]any{{
					"eventId": "sr:match:77", "homeTeamName": "Home", "awayTeamName": "Away",
					"markets": []map[string]any{
						{"id": "1", "desc": "1X2", "status": 0, "outcomes": []map[string]any{
							{"id": "1", "desc": "Home", "odds": "1.90", "isActive": 1},
						}},
					},
				}},
			}},
		})
	}))
	defer srv.Close()

	c := newTestClient(t, srv.URL)
	if h := c.Health(); h.Healthy || h.Status != odds.StatusUnconfigured {
		t.Fatalf("fresh client must not report healthy before a successful fetch: %+v", h)
	}
	snap, err := c.FetchLiveSoccerOdds(context.Background())
	if err != nil || len(snap.Events) != 1 || snap.Provider != ProviderName {
		t.Fatalf("FetchLiveSoccerOdds unexpected: err=%v snap=%+v", err, snap)
	}
	h := c.Health()
	if !h.Healthy || h.Status != odds.StatusOK || h.LiveFixturesCovered != 1 || h.SuccessfulRequests != 1 {
		t.Fatalf("expected healthy after live fetch: %+v", h)
	}

	cfg := DefaultAdaptivePollConfig()
	now := time.Date(2026, 12, 18, 20, 0, 0, 0, time.UTC)
	if got := cfg.NextInterval(now.Add(10*time.Hour), now, false, false); got != cfg.PreMatchFarInterval {
		t.Fatalf("far pre-match interval mismatch: %v", got)
	}
	if got := cfg.NextInterval(now.Add(30*time.Minute), now, false, false); got != cfg.PreMatchNearInterval {
		t.Fatalf("near pre-match interval mismatch: %v", got)
	}
	if got := cfg.NextInterval(now, now, true, false); got != cfg.LiveInterval {
		t.Fatalf("live interval mismatch: %v", got)
	}
	if got := cfg.NextInterval(now, now, true, true); got != cfg.LiveActiveInterval {
		t.Fatalf("live active interval mismatch: %v", got)
	}
}
