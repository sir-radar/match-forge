package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"football-forecasting/go/api/internal/oddfeeds"
	"football-forecasting/go/api/internal/oddsrelay"
)

type spyOddsProvider struct {
	calls atomic.Int32
	snap  oddsrelay.DayOddsSnapshot
	err   error
}

func (s *spyOddsProvider) FetchSoccerDayOdds(_ context.Context, _, _ time.Time, _ bool) (oddsrelay.DayOddsSnapshot, error) {
	s.calls.Add(1)
	return s.snap, s.err
}

func makeProviderTestInput(now time.Time) RecommendedDayInput {
	kickoff := now.Add(4 * time.Hour)
	return RecommendedDayInput{
		Date:                      now.UTC().Format("2006-01-02"),
		Timezone:                  "UTC",
		GlobalDefaultThresholdPct: 75,
		PolicyVersion:             1,
		TotalFixtures:             1,
		Fixtures: []RecommendedFixtureInput{
			{
				Competition: Competition{ID: "c1", Name: "Premier League"},
				Fixture: Fixture{
					ID: "11111111-1111-1111-1111-111111111111", KickoffAt: kickoff, Status: "SCHEDULED",
					Home: Team{ID: "t1", Name: "Arsenal"}, Away: Team{ID: "t2", Name: "Chelsea"},
				},
				HomeAliases:     []string{"Arsenal"},
				AwayAliases:     []string{"Chelsea"},
				QualifyingCount: 1,
				Markets: []QualifyingMarketEntry{
					{
						MarketID: "TEAM_GOALS", MarketName: "Team Goals", Category: "TEAM_GOALS",
						SelectionKey: "HOME_UNDER_3_5", SelectionLabel: "Home Under 3.5",
						Probability: 0.84, ProbabilityPct: 84, ThresholdPct: 75,
						ThresholdSource: "GLOBAL_DEFAULT", ModelID: "m1", ModelVersion: "v1", ForecastID: "f1",
					},
				},
			},
		},
	}
}

func TestOddsProviderSwitchConfigurations(t *testing.T) {
	now := time.Now().UTC()
	pt := func(v float64) *float64 { return &v }
	input := makeProviderTestInput(now)

	relaySnap := oddsrelay.DayOddsSnapshot{
		Provider: "oddsrelay", Bookmaker: "sportybet_ng", FetchedAt: now,
		Events: []oddsrelay.EventOdds{{
			EventID: "sr-1", HomeTeam: "Arsenal", AwayTeam: "Chelsea",
			CommenceTime: now.Add(4 * time.Hour), BookmakerKey: "sportybet_ng", BookmakerName: "SportyBet NG",
			LastUpdate: now,
			Markets: []oddsrelay.MarketOdds{{
				Key: "team_total_home", LastUpdate: now,
				Outcomes: []oddsrelay.OutcomeOdds{{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.24}},
			}},
		}},
	}

	feedsSnap := oddsrelay.DayOddsSnapshot{
		Provider: "oddfeeds", Bookmaker: "multi", FetchedAt: now,
		Events: []oddsrelay.EventOdds{{
			EventID: "of-1", HomeTeam: "Arsenal", AwayTeam: "Chelsea",
			CommenceTime: now.Add(4 * time.Hour), BookmakerKey: "oddfeeds_7_1xbet", BookmakerName: "1xBet",
			LastUpdate: now,
			Markets: []oddsrelay.MarketOdds{{
				Key: "team_total_home", LastUpdate: now,
				Outcomes: []oddsrelay.OutcomeOdds{{Side: "under", Point: pt(3.5), Unit: "goals", Price: 1.29}},
			}},
		}},
	}

	t.Run("Test A: ODDFEEDS_ENABLED=true ODDS_PRIMARY_PROVIDER=oddsrelay keeps OddsRelay active", func(t *testing.T) {
		relaySpy := &spyOddsProvider{snap: relaySnap}
		feedsSpy := &spyOddsProvider{snap: feedsSnap}
		app := New(Config{OddsPrimaryProvider: "oddsrelay", OddFeedsEnabled: true}, nil, nil, &recommendedStoreStub{dayInput: input})
		app.oddsRelay = relaySpy
		app.oddFeeds = feedsSpy

		req := httptest.NewRequest(http.MethodGet, "/v1/recommended?date="+input.Date+"&timezone=UTC", nil)
		rec := httptest.NewRecorder()
		app.Handler().ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("expected 200, got %d", rec.Code)
		}
		var payload RecommendedDayResponse
		if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
			t.Fatalf("decode response: %v", err)
		}
		if payload.OddsProvider.Provider != "oddsrelay" || payload.Fixtures[0].Selections[0].BookmakerKey != "sportybet_ng" {
			t.Fatalf("expected OddsRelay / sportybet_ng, got %+v", payload.OddsProvider)
		}
		if relaySpy.calls.Load() != 1 || feedsSpy.calls.Load() != 0 {
			t.Fatalf("expected relay=1 feeds=0 calls on recommendation path, got relay=%d feeds=%d", relaySpy.calls.Load(), feedsSpy.calls.Load())
		}
	})

	t.Run("Test B: ODDFEEDS_ENABLED=false ODDS_PRIMARY_PROVIDER=oddsrelay makes zero OddFeeds HTTP calls", func(t *testing.T) {
		var oddFeedsHTTPCalls atomic.Int32
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			oddFeedsHTTPCalls.Add(1)
		}))
		defer srv.Close()

		relaySpy := &spyOddsProvider{snap: relaySnap}
		realFeeds := oddfeeds.NewClient(false, "secret", srv.URL, 20, 8, nil)
		app := New(Config{OddsPrimaryProvider: "oddsrelay", OddFeedsEnabled: false}, nil, nil, &recommendedStoreStub{dayInput: input})
		app.oddsRelay = relaySpy
		app.oddFeeds = realFeeds

		req := httptest.NewRequest(http.MethodGet, "/v1/recommended?date="+input.Date+"&timezone=UTC", nil)
		rec := httptest.NewRecorder()
		app.Handler().ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("expected 200, got %d", rec.Code)
		}
		if _, err := realFeeds.FetchSoccerDayOdds(context.Background(), now, now.Add(time.Hour), false); err == nil {
			t.Fatal("expected disabled OddFeeds client to refuse request")
		}
		if oddFeedsHTTPCalls.Load() != 0 {
			t.Fatalf("expected 0 OddFeeds HTTP calls when disabled, got %d", oddFeedsHTTPCalls.Load())
		}
	})

	t.Run("Test C: ODDFEEDS_ENABLED=true ODDS_PRIMARY_PROVIDER=oddfeeds switches active provider without OddsRelay calls or fallback", func(t *testing.T) {
		relaySpy := &spyOddsProvider{snap: relaySnap}
		feedsSpy := &spyOddsProvider{snap: feedsSnap}
		app := New(Config{OddsPrimaryProvider: "oddfeeds", OddFeedsEnabled: true}, nil, nil, &recommendedStoreStub{dayInput: input})
		app.oddsRelay = relaySpy
		app.oddFeeds = feedsSpy

		req := httptest.NewRequest(http.MethodGet, "/v1/recommended?date="+input.Date+"&timezone=UTC", nil)
		rec := httptest.NewRecorder()
		app.Handler().ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("expected 200, got %d", rec.Code)
		}
		var payload RecommendedDayResponse
		if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
			t.Fatalf("decode response: %v", err)
		}
		if payload.OddsProvider.Provider != "oddfeeds" {
			t.Fatalf("expected oddfeeds provider, got %+v", payload.OddsProvider)
		}
		if payload.Fixtures[0].Selections[0].Bookmaker != "1xBet" || payload.Fixtures[0].Selections[0].BookmakerKey != "oddfeeds_7_1xbet" {
			t.Fatalf("expected 1xBet explicit identity, got %+v", payload.Fixtures[0].Selections[0])
		}
		if relaySpy.calls.Load() != 0 || feedsSpy.calls.Load() != 1 {
			t.Fatalf("expected relay=0 feeds=1 calls, got relay=%d feeds=%d", relaySpy.calls.Load(), feedsSpy.calls.Load())
		}

		// Failure on OddFeeds must expose error and NOT fall back to OddsRelay.
		feedsSpy.err = &oddsrelay.ProviderError{Status: oddsrelay.StatusUnavailable, Code: "upstream_down", Message: "OddFeeds down"}
		req2 := httptest.NewRequest(http.MethodGet, "/v1/recommended?date="+input.Date+"&timezone=UTC", nil)
		rec2 := httptest.NewRecorder()
		app.Handler().ServeHTTP(rec2, req2)
		var payload2 RecommendedDayResponse
		_ = json.Unmarshal(rec2.Body.Bytes(), &payload2)
		if payload2.OddsProvider.Status != oddsrelay.StatusUnavailable || len(payload2.Fixtures) != 0 {
			t.Fatalf("expected unavailable status and 0 recommended fixtures on OddFeeds failure, got %+v", payload2)
		}
		if relaySpy.calls.Load() != 0 {
			t.Fatalf("expected 0 fallback calls to OddsRelay, got %d", relaySpy.calls.Load())
		}
	})
}
