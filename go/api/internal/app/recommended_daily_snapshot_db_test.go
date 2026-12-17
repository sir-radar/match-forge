package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
	"github.com/jackc/pgx/v5/pgxpool"
)

func seedDailySnapshotDBFixture(t *testing.T, pool *pgxpool.Pool, kickoff time.Time) string {
	t.Helper()
	seedRecommendedTestFixture(t, pool, kickoff)
	ctx := context.Background()
	var fixtureID string
	err := pool.QueryRow(ctx, `
		SELECT fixture_id::text
		FROM football.product_fixtures
		WHERE kickoff_at = $1
		ORDER BY fixture_id DESC
		LIMIT 1
	`, kickoff.UTC()).Scan(&fixtureID)
	if err != nil {
		t.Fatalf("lookup seeded fixture_id: %v", err)
	}
	return fixtureID
}

func TestServingDatabaseDailyRecommendationLifecycleAndTriggers(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	kickoff := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)
	fixtureID := seedDailySnapshotDBFixture(t, pool, kickoff)

	store := NewPostgresProductStore(pool)
	provider := &mutableOddsProvider{
		snap: oddsrelay.DayOddsSnapshot{
			Provider:  "oddsrelay",
			Bookmaker: "sportybet_ng",
			FetchedAt: now,
			Events: []oddsrelay.EventOdds{
				{
					EventID:       "db-ev-1",
					CommenceTime:  kickoff,
					HomeTeam:      "Arsenal",
					AwayTeam:      "Chelsea",
					BookmakerKey:  "sportybet_ng",
					BookmakerName: "SportyBet NG",
					LastUpdate:    now,
					Markets: []oddsrelay.MarketOdds{
						{Key: "btts", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Name: "Yes", Price: 1.85}}},
						{Key: "h2h", LastUpdate: now, Outcomes: []oddsrelay.OutcomeOdds{{Side: "home", Price: 1.42}}},
					},
				},
			},
		},
	}

	app := New(Config{OddsPrimaryProvider: "oddsrelay"}, nil, nil, store)
	app.oddsRelay = provider
	clock := now
	app.now = func() time.Time { return clock }

	// 1. Concurrent first-generation HTTP requests against real PostgreSQL advisory lock.
	const racers = 4
	var wg sync.WaitGroup
	start := make(chan struct{})
	resps := make([]RecommendedDayResponse, racers)
	for i := 0; i < racers; i++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			<-start
			req := httptest.NewRequest(http.MethodGet, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos", nil)
			rec := httptest.NewRecorder()
			app.Handler().ServeHTTP(rec, req)
			if rec.Code != http.StatusOK {
				t.Errorf("racer %d status %d: %s", idx, rec.Code, rec.Body.String())
				return
			}
			_ = json.Unmarshal(rec.Body.Bytes(), &resps[idx])
		}(i)
	}
	close(start)
	wg.Wait()

	snapID := resps[0].SnapshotID
	if snapID == "" || resps[0].SnapshotStatus != SnapshotStatusPublished {
		t.Fatalf("expected published DB snapshot, got %+v", resps[0])
	}
	for i, r := range resps {
		if r.SnapshotID != snapID {
			t.Fatalf("racer %d got different snapshot_id %q vs %q", i, r.SnapshotID, snapID)
		}
	}

	// 2. Verify DB-level immutability triggers reject mutations to PUBLISHED snapshot and items.
	if _, err := pool.Exec(ctx, `UPDATE football.daily_recommendation_snapshots SET policy_version = 999 WHERE snapshot_id = $1::uuid`, snapID); err == nil {
		t.Fatal("expected PostgreSQL trigger to reject UPDATE on PUBLISHED snapshot")
	}
	if _, err := pool.Exec(ctx, `DELETE FROM football.daily_recommendation_snapshots WHERE snapshot_id = $1::uuid`, snapID); err == nil {
		t.Fatal("expected PostgreSQL trigger to reject DELETE on PUBLISHED snapshot")
	}
	if _, err := pool.Exec(ctx, `UPDATE football.daily_recommendation_items SET market_id = 'OTHER' WHERE snapshot_id = $1::uuid`, snapID); err == nil {
		t.Fatal("expected PostgreSQL trigger to reject UPDATE on daily_recommendation_items")
	}

	// 3. Dynamic odds update before kickoff: 1.42 -> 1.55
	clock = now.Add(20 * time.Minute)
	snap2 := provider.snap
	snap2.FetchedAt = clock
	snap2.Events = append([]oddsrelay.EventOdds(nil), provider.snap.Events...)
	snap2.Events[0].Markets = []oddsrelay.MarketOdds{
		{Key: "btts", LastUpdate: clock, Outcomes: []oddsrelay.OutcomeOdds{{Name: "Yes", Price: 1.90}}},
		{Key: "h2h", LastUpdate: clock, Outcomes: []oddsrelay.OutcomeOdds{{Side: "home", Price: 1.55}}},
	}
	provider.setSnapshot(snap2, nil)

	respDyn := callRecommendedEndpoint(t, app, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if len(respDyn.Fixtures) == 0 || len(respDyn.Fixtures[0].Selections) == 0 {
		t.Fatalf("expected selections in dynamic response, got %+v", respDyn)
	}
	if respDyn.Fixtures[0].Selections[0].OddsLifecycleState != OddsStateDynamic {
		t.Fatalf("expected DYNAMIC state, got %+v", respDyn.Fixtures[0].Selections[0])
	}

	// 4. Out-of-order DB update is rejected by PostgreSQL trigger.
	var itemID string
	if err := pool.QueryRow(ctx, `SELECT item_id::text FROM football.daily_recommendation_items WHERE snapshot_id = $1::uuid LIMIT 1`, snapID).Scan(&itemID); err != nil {
		t.Fatalf("fetch item_id: %v", err)
	}
	if _, err := pool.Exec(ctx, `
		UPDATE football.daily_recommendation_odds_state
		SET current_odds = 9.99, current_odds_observed_at = $2
		WHERE item_id = $1::uuid
	`, itemID, now.Add(-time.Hour)); err == nil {
		t.Fatal("expected PostgreSQL trigger to reject out-of-order odds update")
	}

	// 5. Fixture goes LIVE -> locks permanently; subsequent DB/API updates & simulated restart cannot alter locked_odds.
	mustExec(t, pool, `UPDATE football.product_fixtures SET status = 'LIVE' WHERE fixture_id = $1::uuid`, fixtureID)
	clock = kickoff.Add(5 * time.Minute)
	respLocked := callRecommendedEndpoint(t, app, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	lockedOdds := respLocked.Fixtures[0].Selections[0].LockedOdds
	if lockedOdds == nil || respLocked.Fixtures[0].Selections[0].OddsLifecycleState != OddsStateLocked {
		t.Fatalf("expected LOCKED selection, got %+v", respLocked.Fixtures[0].Selections[0])
	}

	if _, err := pool.Exec(ctx, `
		UPDATE football.daily_recommendation_odds_state
		SET locked_odds = 5.55, current_odds = 5.55
		WHERE item_id = $1::uuid
	`, itemID); err == nil {
		t.Fatal("expected PostgreSQL trigger to reject UPDATE on LOCKED daily_recommendation_odds_state")
	}

	// Simulated application restart (new App instance against same DB pool).
	restartedApp := New(Config{OddsPrimaryProvider: "oddsrelay"}, nil, nil, NewPostgresProductStore(pool))
	restartedApp.oddsRelay = provider
	restartedApp.now = func() time.Time { return clock.Add(3 * time.Hour) }
	respAfterRestart := callRecommendedEndpoint(t, restartedApp, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if respAfterRestart.SnapshotID != snapID {
		t.Fatalf("expected same snapshot_id after restart, got %q vs %q", respAfterRestart.SnapshotID, snapID)
	}
	if *respAfterRestart.Fixtures[0].Selections[0].LockedOdds != *lockedOdds {
		t.Fatalf("locked_odds changed after restart: %v vs %v", *respAfterRestart.Fixtures[0].Selections[0].LockedOdds, *lockedOdds)
	}
}
