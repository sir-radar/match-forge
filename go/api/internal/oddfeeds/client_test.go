package oddfeeds

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

func TestClientDisabledMakesZeroRequests(t *testing.T) {
	var calls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	c := NewClient(false, "secret-key", srv.URL, 20, 8, nil)
	_, err := c.FetchSoccerDayOdds(context.Background(), time.Now().UTC(), time.Now().UTC().Add(24*time.Hour), false)
	if err == nil {
		t.Fatal("expected error when OddFeeds is disabled")
	}
	var pe *oddsrelay.ProviderError
	if !errors.As(err, &pe) || pe.Status != oddsrelay.StatusUnconfigured || pe.Code != "oddfeeds_disabled" {
		t.Fatalf("unexpected error: %v", err)
	}
	if calls.Load() != 0 {
		t.Fatalf("expected 0 HTTP calls when disabled, got %d", calls.Load())
	}
}

func TestClientMissingAPIKeyMakesZeroRequests(t *testing.T) {
	var calls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
	}))
	defer srv.Close()

	c := NewClient(true, "   ", srv.URL, 20, 8, nil)
	_, err := c.FetchTournaments(context.Background())
	var pe *oddsrelay.ProviderError
	if !errors.As(err, &pe) || pe.Status != oddsrelay.StatusUnconfigured || pe.Code != "missing_api_key" {
		t.Fatalf("unexpected error: %v", err)
	}
	if calls.Load() != 0 {
		t.Fatalf("expected 0 HTTP calls when API key is missing, got %d", calls.Load())
	}
}

func TestNormalizeRawOddAndTeamGoalsMapping(t *testing.T) {
	captured := time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC)

	tests := []struct {
		name      string
		raw       RawOdd
		wantOK    bool
		wantMkt   string
		wantSel   string
		wantBkKey string
	}{
		{
			name: "home under 3.5 full time",
			raw: RawOdd{
				ID: 101, Active: 1, MatchID: 55, EventID: 901,
				Bookmaker: BookmakerInfo{ID: 18, Name: "Unibet"},
				Datetime:  "2026-12-17T10:30:00", PeriodID: PeriodFullTime, TypeID: TypeHomeUnder, HC: 3.5, Price: 1.24, Liquidity: -1,
			},
			wantOK: true, wantMkt: "TEAM_GOALS", wantSel: "HOME_UNDER_3_5", wantBkKey: "oddfeeds_18_unibet",
		},
		{
			name: "away under 4.5 full time",
			raw: RawOdd{
				ID: 102, Active: 1, MatchID: 55, EventID: 902,
				Bookmaker: BookmakerInfo{ID: 7, Name: "1xBet"},
				Datetime:  "2026-12-17T10:31:00Z", PeriodID: PeriodFullTime, TypeID: TypeAwayUnder, HC: 4.5, Price: 1.09, Liquidity: -1,
			},
			wantOK: true, wantMkt: "TEAM_GOALS", wantSel: "AWAY_UNDER_4_5", wantBkKey: "oddfeeds_7_1xbet",
		},
		{
			name: "match total over/under type 9 is not team goals",
			raw: RawOdd{
				ID: 103, Active: 1, MatchID: 55, EventID: 902,
				Bookmaker: BookmakerInfo{ID: 7, Name: "1xBet"},
				Datetime:  "2026-12-17T10:31:00", PeriodID: PeriodFullTime, TypeID: TypeUnder, HC: 3.5, Price: 1.38, Liquidity: -1,
			},
			wantOK: true, wantMkt: "TOTAL_GOALS_3_5", wantSel: "UNDER", wantBkKey: "oddfeeds_7_1xbet",
		},
		{
			name: "first half excluded",
			raw: RawOdd{
				ID: 104, Active: 1, MatchID: 55, EventID: 902,
				Bookmaker: BookmakerInfo{ID: 7, Name: "1xBet"},
				Datetime:  "2026-12-17T10:31:00", PeriodID: PeriodFirstHalf, TypeID: TypeHomeUnder, HC: 1.5, Price: 1.40, Liquidity: -1,
			},
			wantOK: false,
		},
		{
			name: "european handicap type_id 2 with non-zero hc excluded from 1X2",
			raw: RawOdd{
				ID: 105, Active: 1, MatchID: 55, EventID: 902,
				Bookmaker: BookmakerInfo{ID: 7, Name: "1xBet"},
				Datetime:  "2026-12-17T10:31:00", PeriodID: PeriodFullTime, TypeID: Type1X2Home, HC: -1, Price: 2.10, Liquidity: -1,
			},
			wantOK: false,
		},
		{
			name: "unknown type_id rejected safely",
			raw: RawOdd{
				ID: 106, Active: 1, MatchID: 55, EventID: 902,
				Bookmaker: BookmakerInfo{ID: 7, Name: "1xBet"},
				Datetime:  "2026-12-17T10:31:00", PeriodID: PeriodFullTime, TypeID: 999, HC: 0, Price: 2.00, Liquidity: -1,
			},
			wantOK: false,
		},
		{
			name: "invalid non-positive decimal price rejected",
			raw: RawOdd{
				ID: 107, Active: 1, MatchID: 55, EventID: 902,
				Bookmaker: BookmakerInfo{ID: 7, Name: "1xBet"},
				Datetime:  "2026-12-17T10:31:00", PeriodID: PeriodFullTime, TypeID: TypeHomeUnder, HC: 3.5, Price: 0, Liquidity: -1,
			},
			wantOK: false,
		},
		{
			name: "lay side on exchange rejected",
			raw: RawOdd{
				ID: 108, Active: 1, MatchID: 55, EventID: 902,
				Bookmaker: BookmakerInfo{ID: 1, Name: "Betfair"},
				Datetime:  "2026-12-17T10:31:00", PeriodID: PeriodFullTime, TypeID: Type1X2Home, HC: 0, Price: 2.00, BackLayID: 1, Order: 1, Liquidity: 100,
			},
			wantOK: false,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			nq, _, _, ok := NormalizeRawOdd(tc.raw, captured)
			if ok != tc.wantOK {
				t.Fatalf("got ok=%v, want %v", ok, tc.wantOK)
			}
			if !ok {
				return
			}
			if nq.MarketID != tc.wantMkt || nq.SelectionKey != tc.wantSel {
				t.Fatalf("got (%s, %s), want (%s, %s)", nq.MarketID, nq.SelectionKey, tc.wantMkt, tc.wantSel)
			}
			if nq.BookmakerKey != tc.wantBkKey {
				t.Fatalf("got bookmakerKey=%s, want %s", nq.BookmakerKey, tc.wantBkKey)
			}
			if nq.Provider != ProviderName {
				t.Fatalf("got provider=%s, want %s", nq.Provider, ProviderName)
			}
			if nq.PriceChangedAtUTC.Location() != time.UTC {
				t.Fatalf("expected UTC location, got %v", nq.PriceChangedAtUTC.Location())
			}
		})
	}
}

func TestClientDiscoveryFlowAuthAndOddsSeen(t *testing.T) {
	var authHeader string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		authHeader = r.Header.Get("Authorization")
		body, _ := io.ReadAll(r.Body)
		var req map[string]any
		_ = json.Unmarshal(body, &req)
		scope, _ := req["scope"].(string)

		w.Header().Set("Content-Type", "application/json")
		switch scope {
		case "":
			_, _ = w.Write([]byte(`{"status":"ok","time":"2026-12-17T12:00:00","data":[{"id":1,"name":"England","prematch_leagues_cnt":1,"inplay_leagues_cnt":0}]}`))
		case "leagues":
			_, _ = w.Write([]byte(`{"status":"ok","time":"2026-12-17T12:00:00","data":[{"id":10,"tournament_id":1,"name":"Premier League","prematch_matches_cnt":1,"inplay_matches_cnt":0}]}`))
		case "matches":
			_, _ = w.Write([]byte(`{"status":"ok","time":"2026-12-17T12:00:00","data":[{"id":100,"league_id":10,"start":"2026-12-17T18:00:00","teams":{"home":"Arsenal","away":"Chelsea"},"active":{"prematch":1,"inplay":0}}]}`))
		case "odds":
			_, _ = w.Write([]byte(`{"status":"ok","time":"2026-12-17T12:00:00","data":{"prematch":[
				{"id":5001,"active":1,"match_id":100,"event_id":701,"bookmaker":{"id":7,"name":"1xBet"},"datetime":"2026-12-17T11:55:00","period_id":1,"type_id":26,"order":1,"back_lay_id":0,"liquidity":-1,"hc":3.5,"hc_as_draw":0,"price":1.28,"nav":""},
				{"id":5002,"active":1,"match_id":100,"event_id":702,"bookmaker":{"id":9,"name":"VBet"},"datetime":"2026-12-17T11:50:00","period_id":1,"type_id":26,"order":1,"back_lay_id":0,"liquidity":-1,"hc":3.5,"hc_as_draw":0,"price":1.25,"nav":""}
			],"inplay":[]}}`))
		case "odds_seen":
			_, _ = w.Write([]byte(`{"status":"ok","time":"2026-12-17T12:00:00","data":[
				{"id":5001,"open":"2026-12-17T10:00:00","seen":"2026-12-17T11:59:00","closed":""},
				{"id":5002,"open":"2026-12-17T10:00:00","seen":"2026-12-17T11:51:00","closed":"2026-12-17T11:58:00"}
			]}`))
		}
	}))
	defer srv.Close()

	c := NewClient(true, "ofk_test_key", srv.URL, 20, 8, nil)
	c.Now = func() time.Time { return time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC) }

	col, err := c.FetchDayCollection(
		context.Background(),
		time.Date(2026, 12, 17, 0, 0, 0, 0, time.UTC),
		time.Date(2026, 12, 18, 0, 0, 0, 0, time.UTC),
		CollectionOptions{IncludeOddsSeen: true, MaxOddsSeenSample: 10},
	)
	if err != nil {
		t.Fatalf("FetchDayCollection failed: %v", err)
	}
	if authHeader != "Bearer ofk_test_key" {
		t.Fatalf("unexpected auth header: %q", authHeader)
	}
	if col.UnitsUsed != 5 {
		t.Fatalf("expected 5 request units (tournaments+leagues+matches+odds+odds_seen), got %d", col.UnitsUsed)
	}
	// Quote 5002 was closed in odds_seen, so snapshot should only include 1xBet (5001).
	if len(col.Snapshot.Events) != 1 {
		t.Fatalf("expected 1 live bookmaker event in snapshot after closed-quote filtering, got %d", len(col.Snapshot.Events))
	}
	if col.Snapshot.Events[0].BookmakerName != "1xBet" {
		t.Fatalf("expected 1xBet, got %s", col.Snapshot.Events[0].BookmakerName)
	}
}

func TestClientErrorHandlingAndBudgetEnforcement(t *testing.T) {
	cases := []struct {
		name       string
		statusCode int
		headers    map[string]string
		body       string
		wantStatus string
		wantCode   string
	}{
		{"400 bad request", 400, nil, `{"status":"error","error":"missing id list"}`, oddsrelay.StatusUnavailable, "bad_request"},
		{"401 unauthorized", 401, nil, `{"status":"error","error":"invalid key"}`, oddsrelay.StatusAuthFailed, "auth_failed"},
		{"429 monthly quota exhausted", 429, map[string]string{"Retry-After": "86400"}, `{"status":"error","error":"Free key monthly requests used up"}`, oddsrelay.StatusRateLimited, "quota_exhausted"},
		{"502 gateway unavailable", 502, nil, `{"error":"service_unavailable"}`, oddsrelay.StatusUnavailable, "http_502"},
		{"200 feed error", 200, nil, `{"status":"error","error":"feed timeout"}`, oddsrelay.StatusUnavailable, "feed_error"},
		{"200 truncated json", 200, nil, `{"status":"ok","data":[`, oddsrelay.StatusUnavailable, "incomplete_response"},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				for k, v := range tc.headers {
					w.Header().Set(k, v)
				}
				w.WriteHeader(tc.statusCode)
				_, _ = w.Write([]byte(tc.body))
			}))
			defer srv.Close()

			c := NewClient(true, "ofk_secret_123", srv.URL, 20, 8, nil)
			c.Sleep = func(context.Context, time.Duration) error { return nil }
			_, err := c.FetchTournaments(context.Background())
			var pe *oddsrelay.ProviderError
			if !errors.As(err, &pe) {
				t.Fatalf("expected ProviderError, got %v", err)
			}
			if pe.Status != tc.wantStatus || pe.Code != tc.wantCode {
				t.Fatalf("got (%s, %s), want (%s, %s)", pe.Status, pe.Code, tc.wantStatus, tc.wantCode)
			}
		})
	}

	t.Run("budget enforcement stops before exceeding limit", func(t *testing.T) {
		var calls atomic.Int32
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			calls.Add(1)
			_, _ = w.Write([]byte(`{"status":"ok","time":"2026-12-17T12:00:00","data":[]}`))
		}))
		defer srv.Close()

		c := NewClient(true, "ofk_secret_123", srv.URL, 1, 8, nil)
		if _, err := c.FetchTournaments(context.Background()); err != nil {
			t.Fatalf("first request should succeed: %v", err)
		}
		_, err := c.FetchTournaments(context.Background())
		var pe *oddsrelay.ProviderError
		if !errors.As(err, &pe) || pe.Code != "budget_exceeded" {
			t.Fatalf("expected budget_exceeded error, got %v", err)
		}
		if calls.Load() != 1 {
			t.Fatalf("expected exactly 1 HTTP call before budget stop, got %d", calls.Load())
		}
	})
}
