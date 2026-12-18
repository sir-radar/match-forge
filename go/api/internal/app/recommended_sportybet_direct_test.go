package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"football-forecasting/go/api/internal/odds"
	"football-forecasting/go/api/internal/sportybetdirect"
)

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
	application := New(Config{SportyBetDirectSyncEnabled: false}, nil, nil)
	res, err := application.CollectSportyBetDirectPreMatchQuotes(context.Background(), time.Now().UTC())
	if err != nil {
		t.Fatalf("unexpected error when disabled: %v", err)
	}
	if res.SkippedReason != "SPORTYBET_DIRECT_SYNC_DISABLED" {
		t.Fatalf("expected SPORTYBET_DIRECT_SYNC_DISABLED, got %+v", res)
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
