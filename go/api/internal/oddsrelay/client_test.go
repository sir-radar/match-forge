package oddsrelay

import (
	"compress/gzip"
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func gzipPayload(t *testing.T, body string) []byte {
	t.Helper()
	var buf strings.Builder
	gz := gzip.NewWriter(&buf)
	if _, err := gz.Write([]byte(body)); err != nil {
		t.Fatalf("gzip write: %v", err)
	}
	if err := gz.Close(); err != nil {
		t.Fatalf("gzip close: %v", err)
	}
	return []byte(buf.String())
}

func TestClientRequiresGzipPaginatesAndFiltersSportyBet(t *testing.T) {
	t.Parallel()
	var calls atomic.Int32
	secretKey := "or_live_super_secret_test_key_12345"

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if got := r.Header.Get("Authorization"); got != "Bearer "+secretKey {
			t.Fatalf("unexpected auth header: %q", got)
		}
		if !strings.Contains(r.Header.Get("Accept-Encoding"), "gzip") {
			w.WriteHeader(http.StatusBadRequest)
			_, _ = w.Write([]byte(`{"error":{"code":"bad_request","message":"add Accept-Encoding: gzip"}}`))
			return
		}
		w.Header().Set("Content-Encoding", "gzip")
		w.Header().Set("Content-Type", "application/json")

		cursor := r.URL.Query().Get("cursor")
		if cursor == "" {
			_, _ = w.Write(gzipPayload(t, `{
				"meta":{"processed_at":"2026-12-17T09:30:00Z","next_cursor":"page2"},
				"data":[
					{
						"id":"ev_1",
						"sport_key":"soccer_epl",
						"sport_title":"Premier League",
						"competition_key":"soccer_epl",
						"commence_time":"2026-12-17T15:00:00Z",
						"home_team":"Arsenal",
						"away_team":"Chelsea",
						"bookmakers":[
							{"key":"betway_ng","title":"Betway NG","last_update":"2026-12-17T09:20:00Z","markets":[]},
							{"key":"sportybet_ng","title":"SportyBet NG","last_update":"2026-12-17T09:25:00Z","last_read":"2026-12-17T09:29:00Z","markets":[
								{"key":"h2h","last_update":"2026-12-17T09:25:00Z","outcomes":[{"name":"Arsenal","side":"home","price":1.75}]}
							]}
						]
					}
				]
			}`))
			return
		}
		_, _ = w.Write(gzipPayload(t, `{
			"meta":{"processed_at":"2026-12-17T09:30:00Z","next_cursor":""},
			"data":[
				{
					"id":"ev_2",
					"sport_key":"soccer_spain_la_liga",
					"sport_title":"La Liga",
					"competition_key":"soccer_spain_la_liga",
					"commence_time":"2026-12-17T18:00:00Z",
					"home_team":"Barcelona",
					"away_team":"Sevilla",
					"bookmakers":[
						{"key":"betway_ng","title":"Betway NG","last_update":"2026-12-17T09:20:00Z","markets":[]}
					]
				}
			]
		}`))
	}))
	defer server.Close()

	client := NewClient(secretKey, server.URL)
	snap, err := client.FetchSoccerDayOdds(
		context.Background(),
		time.Date(2026, 12, 17, 0, 0, 0, 0, time.UTC),
		time.Date(2026, 12, 17, 23, 59, 59, 0, time.UTC),
		false,
	)
	if err != nil {
		t.Fatalf("FetchSoccerDayOdds error: %v", err)
	}
	if calls.Load() != 2 {
		t.Fatalf("expected 2 paginated calls, got %d", calls.Load())
	}
	if len(snap.Events) != 1 {
		t.Fatalf("expected 1 sportybet_ng event (ev_2 had only betway_ng), got %d", len(snap.Events))
	}
	if snap.Events[0].BookmakerKey != "sportybet_ng" || snap.Events[0].Markets[0].Outcomes[0].Price != 1.75 {
		t.Fatalf("unexpected event payload: %+v", snap.Events[0])
	}
}

func TestClientErrorClassificationAndSecretRedaction(t *testing.T) {
	t.Parallel()
	secretKey := "or_live_never_leak_this_secret"

	cases := []struct {
		name       string
		statusCode int
		body       string
		wantStatus string
	}{
		{"auth_failed", http.StatusUnauthorized, `{"error":{"code":"unauthorized","message":"bad key ` + secretKey + `"}}`, StatusAuthFailed},
		{"expired", http.StatusForbidden, `{"error":{"code":"subscription_expired","message":"plan expired"}}`, StatusExpired},
		{"rate_limited", http.StatusTooManyRequests, `{"error":{"code":"rate_limit","message":"too many requests"}}`, StatusRateLimited},
		{"malformed", http.StatusOK, `{not-json`, StatusUnavailable},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.WriteHeader(tc.statusCode)
				_, _ = w.Write([]byte(tc.body))
			}))
			defer server.Close()

			client := NewClient(secretKey, server.URL)
			_, err := client.FetchSoccerDayOdds(context.Background(), time.Now().UTC(), time.Now().UTC().Add(time.Hour), false)
			var provErr *ProviderError
			if !errors.As(err, &provErr) {
				t.Fatalf("expected ProviderError, got %T (%v)", err, err)
			}
			if provErr.Status != tc.wantStatus {
				t.Fatalf("got status %q, want %q", provErr.Status, tc.wantStatus)
			}
			if strings.Contains(err.Error(), secretKey) {
				t.Fatalf("API key leaked in error string: %s", err.Error())
			}
		})
	}

	t.Run("missing_key", func(t *testing.T) {
		client := NewClient("", "https://example.invalid")
		_, err := client.FetchSoccerDayOdds(context.Background(), time.Now().UTC(), time.Now().UTC(), false)
		var provErr *ProviderError
		if !errors.As(err, &provErr) || provErr.Status != StatusUnconfigured {
			t.Fatalf("expected UNCONFIGURED, got %v", err)
		}
	})

	t.Run("retries_5xx_and_recovers", func(t *testing.T) {
		var attempts atomic.Int32
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if attempts.Add(1) == 1 {
				w.WriteHeader(http.StatusBadGateway)
				return
			}
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`{"meta":{"processed_at":"2026-12-17T09:30:00Z","next_cursor":""},"data":[]}`))
		}))
		defer server.Close()

		client := NewClient(secretKey, server.URL)
		if _, err := client.FetchSoccerDayOdds(context.Background(), time.Now().UTC(), time.Now().UTC(), false); err != nil {
			t.Fatalf("expected retry recovery, got %v", err)
		}
		if attempts.Load() != 2 {
			t.Fatalf("expected 2 attempts, got %d", attempts.Load())
		}
	})
}

func TestNormalizeMarketSelectionAndLines(t *testing.T) {
	t.Parallel()
	pt := func(v float64) *float64 { return &v }

	cases := []struct {
		name      string
		marketKey string
		outcome   OutcomeOdds
		wantMkt   string
		wantSel   string
		wantOK    bool
	}{
		{"h2h_home", "h2h", OutcomeOdds{Side: "home", Price: 1.85}, "RESULT_1X2", "HOME", true},
		{"dc_1x", "double_chance", OutcomeOdds{Name: "Home or Draw", Price: 1.25}, "DOUBLE_CHANCE", "HOME_OR_DRAW", true},
		{"dnb_away", "draw_no_bet", OutcomeOdds{Side: "away", Price: 2.10}, "DRAW_NO_BET", "AWAY", true},
		{"btts_yes", "btts", OutcomeOdds{Name: "Yes", Price: 1.74}, "BTTS", "YES", true},
		{"ou_1_5", "over_under", OutcomeOdds{Side: "over", Point: pt(1.5), Unit: "goals", Price: 1.30}, "TOTAL_GOALS_1_5", "OVER", true},
		{"ou_2_5", "over_under", OutcomeOdds{Side: "under", Point: pt(2.5), Unit: "goals", Price: 1.95}, "TOTAL_GOALS_2_5", "UNDER", true},
		{"ou_non_goal_unit_rejected", "over_under", OutcomeOdds{Side: "over", Point: pt(9.5), Unit: "corners", Price: 1.85}, "", "", false},
		{"ah_home_neg_0_5", "handicap", OutcomeOdds{Side: "home", Point: pt(-0.5), Unit: "goals", Price: 1.69}, "ASIAN_GOAL_HANDICAP", "HOME_-0.5", true},
		{"ah_away_pos_0_5_flips_to_home_hcap", "handicap", OutcomeOdds{Side: "away", Point: pt(0.5), Unit: "goals", Price: 1.92}, "ASIAN_GOAL_HANDICAP", "AWAY_-0.5", true},
		{"team_total_home", "team_total_home", OutcomeOdds{Side: "over", Point: pt(1.5), Team: "home", Unit: "goals", Price: 2.25}, "TEAM_GOALS", "HOME_OVER_1_5", true},
		{"invalid_price_rejected", "h2h", OutcomeOdds{Side: "home", Price: 1.00}, "", "", false},
		{"unsupported_market_rejected", "first_half_over_under", OutcomeOdds{Side: "over", Point: pt(0.5), Price: 1.50}, "", "", false},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			mkt, sel, ok := NormalizeMarketSelection(tc.marketKey, tc.outcome)
			if ok != tc.wantOK || mkt != tc.wantMkt || sel != tc.wantSel {
				t.Fatalf("got (%q, %q, %v), want (%q, %q, %v)", mkt, sel, ok, tc.wantMkt, tc.wantSel, tc.wantOK)
			}
		})
	}
}

type stubUpstream struct {
	calls atomic.Int32
}

func (s *stubUpstream) FetchSoccerDayOdds(_ context.Context, _, _ time.Time, _ bool) (DayOddsSnapshot, error) {
	s.calls.Add(1)
	time.Sleep(20 * time.Millisecond)
	return DayOddsSnapshot{Provider: "oddsrelay", Bookmaker: DefaultBookmaker, Region: DefaultRegion}, nil
}

func TestCachedProviderSingleflightAndTTL(t *testing.T) {
	t.Parallel()
	up := &stubUpstream{}
	cache := NewCachedProvider(up, nil, "", 5*time.Minute, nil)
	start := time.Date(2026, 12, 17, 0, 0, 0, 0, time.UTC)
	end := start.Add(24 * time.Hour)

	var wg sync.WaitGroup
	for i := 0; i < 6; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := cache.FetchSoccerDayOdds(context.Background(), start, end, false); err != nil {
				t.Errorf("unexpected error: %v", err)
			}
		}()
	}
	wg.Wait()
	if up.calls.Load() != 1 {
		t.Fatalf("expected 1 upstream call via singleflight, got %d", up.calls.Load())
	}

	snap, err := cache.FetchSoccerDayOdds(context.Background(), start, end, false)
	if err != nil || !snap.Cached {
		t.Fatalf("expected cached=true on second read, got cached=%v err=%v", snap.Cached, err)
	}
	if up.calls.Load() != 1 {
		t.Fatalf("expected cache hit without upstream call, got %d calls", up.calls.Load())
	}
}

func TestNormalizeExcludedGoalsMarkets(t *testing.T) {
	t.Parallel()
	cases := []struct {
		name      string
		marketKey string
		outcome   OutcomeOdds
		wantOK    bool
		wantMkt   string
		wantSel   string
	}{
		{"total 0", "Excluded Number of Goals", OutcomeOdds{Name: "0", Price: 1.09}, true, "EXCLUDED_TOTAL_GOALS", "NOT_0"},
		{"total 2 alias", "Excluded Goals", OutcomeOdds{Name: "Not 2", Price: 1.25}, true, "EXCLUDED_TOTAL_GOALS", "NOT_2"},
		{"total 5+", "excluded_total_goals", OutcomeOdds{Name: "5+", Price: 1.15}, true, "EXCLUDED_TOTAL_GOALS", "NOT_5_PLUS"},
		{"home 1", "Excluded Number of Goals - Home", OutcomeOdds{Name: "1", Price: 1.45}, true, "EXCLUDED_HOME_GOALS", "NOT_1"},
		{"home 3+", "Excluded Goals - Home", OutcomeOdds{Name: "3+", Price: 1.18}, true, "EXCLUDED_HOME_GOALS", "NOT_3_PLUS"},
		{"away 0", "Excluded Number of Goals - Away", OutcomeOdds{Name: "0", Price: 1.32}, true, "EXCLUDED_AWAY_GOALS", "NOT_0"},
		{"away 3+", "excluded_away_goals", OutcomeOdds{Name: "3_plus", Price: 1.10}, true, "EXCLUDED_AWAY_GOALS", "NOT_3_PLUS"},
		{"reject 1h period", "Excluded Number of Goals", OutcomeOdds{Name: "0", Price: 1.30, Period: "1H"}, false, "", ""},
		{"reject 2h period", "Excluded Number of Goals", OutcomeOdds{Name: "1", Price: 1.30, Period: "2H"}, false, "", ""},
		{"reject 1h market name", "1st Half Excluded Number of Goals", OutcomeOdds{Name: "0", Price: 1.30}, false, "", ""},
		{"reject 2h market name", "2nd Half Excluded Number of Goals", OutcomeOdds{Name: "0", Price: 1.30}, false, "", ""},
		{"reject out of range total 6+", "Excluded Number of Goals", OutcomeOdds{Name: "6+", Price: 1.10}, false, "", ""},
		{"reject out of range total 5", "Excluded Number of Goals", OutcomeOdds{Name: "5", Price: 1.10}, false, "", ""},
		{"reject invalid home bucket", "Excluded Number of Goals - Home", OutcomeOdds{Name: "4", Price: 1.10}, false, "", ""},
		{"reject invalid away bucket", "Excluded Number of Goals - Away", OutcomeOdds{Name: "5+", Price: 1.10}, false, "", ""},
		{"reject non-goal unit", "Excluded Number of Goals", OutcomeOdds{Name: "0", Price: 1.20, Unit: "corners"}, false, "", ""},
		{"reject invalid price", "Excluded Number of Goals", OutcomeOdds{Name: "0", Price: 1.00}, false, "", ""},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			mkt, sel, ok := NormalizeMarketSelection(tc.marketKey, tc.outcome)
			if ok != tc.wantOK || mkt != tc.wantMkt || sel != tc.wantSel {
				t.Fatalf("got (%q, %q, %v), want (%q, %q, %v)", mkt, sel, ok, tc.wantMkt, tc.wantSel, tc.wantOK)
			}
		})
	}
}

func TestFetchSoccerDayOddsExcludedGoalsRoundTrip(t *testing.T) {
	t.Parallel()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{
			"meta": {"processed_at": "2026-12-18T10:00:00Z"},
			"data": [{
				"id": "sr_match_72221500",
				"sport_key": "soccer_epl",
				"sport_title": "Premier League",
				"competition_key": "soccer_epl",
				"commence_time": "2026-12-18T15:00:00Z",
				"home_team": "Brentford",
				"away_team": "Newcastle",
				"bookmakers": [{
					"key": "sportybet_ng",
					"title": "SportyBet NG",
					"last_update": "2026-12-18T09:55:00Z",
					"last_read": "2026-12-18T09:59:00Z",
					"markets": [
						{"key": "Excluded Number of Goals", "last_update": "2026-12-18T09:55:00Z", "outcomes": [
							{"name": "0", "price": 1.09}, {"name": "2", "price": 1.28}, {"name": "5+", "price": 1.15}
						]},
						{"key": "Excluded Number of Goals - Home", "last_update": "2026-12-18T09:55:00Z", "outcomes": [
							{"name": "1", "price": 1.45}, {"name": "3+", "price": 1.18}
						]},
						{"key": "Excluded Number of Goals - Away", "last_update": "2026-12-18T09:55:00Z", "outcomes": [
							{"name": "0", "price": 1.32}, {"name": "3+", "price": 1.10}
						]}
					]
				}]
			}]
		}`))
	}))
	defer srv.Close()

	client := NewClient("test-key", srv.URL)
	snap, err := client.FetchSoccerDayOdds(context.Background(), time.Date(2026, 12, 18, 0, 0, 0, 0, time.UTC), time.Date(2026, 12, 19, 0, 0, 0, 0, time.UTC), false)
	if err != nil {
		t.Fatalf("FetchSoccerDayOdds error: %v", err)
	}
	if len(snap.Events) != 1 || len(snap.Events[0].Markets) != 3 {
		t.Fatalf("unexpected events/markets: %+v", snap.Events)
	}
	mapped := make(map[string]float64)
	for _, mk := range snap.Events[0].Markets {
		for _, oc := range mk.Outcomes {
			mktID, selKey, ok := NormalizeMarketSelection(mk.Key, oc)
			if !ok {
				t.Fatalf("failed to normalize %q / %+v", mk.Key, oc)
			}
			mapped[mktID+"|"+selKey] = oc.Price
		}
	}
	for _, wantKey := range []string{
		"EXCLUDED_TOTAL_GOALS|NOT_0",
		"EXCLUDED_TOTAL_GOALS|NOT_2",
		"EXCLUDED_TOTAL_GOALS|NOT_5_PLUS",
		"EXCLUDED_HOME_GOALS|NOT_1",
		"EXCLUDED_HOME_GOALS|NOT_3_PLUS",
		"EXCLUDED_AWAY_GOALS|NOT_0",
		"EXCLUDED_AWAY_GOALS|NOT_3_PLUS",
	} {
		if mapped[wantKey] <= 1.0 {
			t.Fatalf("missing or invalid mapped price for %s: %+v", wantKey, mapped)
		}
	}
}
