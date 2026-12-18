package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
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

	// 0. GET /v1/recommended before evaluation must be strictly read-only and return NOT_EVALUATED.
	preEval := callRecommendedEndpoint(t, app, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if preEval.SnapshotStatus != SnapshotStatusNotEvaluated {
		t.Fatalf("expected NOT_EVALUATED before explicit evaluate, got %q", preEval.SnapshotStatus)
	}
	var snapCountBefore int
	if err := pool.QueryRow(ctx, `SELECT count(*) FROM football.daily_recommendation_snapshots`).Scan(&snapCountBefore); err != nil {
		t.Fatalf("count snapshots before evaluate: %v", err)
	}
	if snapCountBefore != 0 {
		t.Fatalf("expected 0 snapshot rows after read-only GET, got %d", snapCountBefore)
	}

	// 1. Concurrent first-generation POST /v1/recommended/evaluate requests against real PostgreSQL advisory lock.
	const racers = 4
	var wg sync.WaitGroup
	start := make(chan struct{})
	resps := make([]RecommendedDayResponse, racers)
	for i := 0; i < racers; i++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			<-start
			req := httptest.NewRequest(http.MethodPost, "/v1/recommended/evaluate", strings.NewReader(`{"date":"2026-12-17","timezone":"Africa/Lagos"}`))
			req.Header.Set("Content-Type", "application/json")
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
	if _, err := pool.Exec(ctx, `DELETE FROM football.daily_recommendation_items WHERE snapshot_id = $1::uuid`, snapID); err == nil {
		t.Fatal("expected PostgreSQL trigger to reject DELETE on daily_recommendation_items")
	}
	if _, err := pool.Exec(ctx, `DELETE FROM football.daily_recommendation_odds_state WHERE fixture_id = $1::uuid`, fixtureID); err == nil {
		t.Fatal("expected PostgreSQL trigger to reject DELETE on daily_recommendation_odds_state")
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

	// 6. Deleting the underlying product_fixtures row must NOT cascade-delete recommendation history.
	mustExec(t, pool, `SELECT football.authorize_worker_publication()`)
	mustExec(t, pool, `
		INSERT INTO football.deleted_fixtures (
			fixture_id, successor_fixture_id, case_key, manifest_sha256, disposition_id
		) VALUES ($1::uuid, gen_random_uuid(), 'test-duplicate-delete', repeat('a', 64), gen_random_uuid())
	`, fixtureID)
	mustExec(t, pool, `DELETE FROM football.product_fixtures WHERE fixture_id = $1::uuid`, fixtureID)
	afterDelete := callRecommendedEndpoint(t, restartedApp, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if afterDelete.SnapshotID != snapID || len(afterDelete.Fixtures) == 0 {
		t.Fatalf("expected published recommendation history to survive fixture deletion, got %+v", afterDelete)
	}
}

func TestServingDatabaseSnapshotLeftJoinAndAuditedRecovery(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	now := time.Date(2026, 12, 18, 10, 0, 0, 0, time.UTC)
	kickoff := time.Date(2026, 12, 18, 15, 0, 0, 0, time.UTC)
	store := NewPostgresProductStore(pool)

	var fixtureID, forecastID, compID, homeID, awayID string
	err := pool.QueryRow(ctx, `
		SELECT gen_random_uuid()::text, gen_random_uuid()::text, gen_random_uuid()::text, gen_random_uuid()::text, gen_random_uuid()::text
	`).Scan(&fixtureID, &compID, &homeID, &awayID, &forecastID)
	if err != nil {
		t.Fatalf("generate test uuids: %v", err)
	}
	_, err = store.RecordRecommendationDecisionSnapshots(ctx, []RecommendationDecisionSnapshot{
		{
			StrategyID:     strategyStandardID,
			PolicyVersion:  1,
			ThresholdPct:   80.0,
			FixtureID:      fixtureID,
			KickoffAt:      kickoff,
			MatchdayDate:   "2026-12-18",
			MatchdayTimezone: "Africa/Lagos",
			DecisionAt:     now,
			ForecastID:     forecastID,
			ModelID:        "MVP_FORECAST",
			ModelVersion:   "v1",
			ProvenanceKey:  "test-prov-1",
			FeatureKey:     "btts",
			MarketID:       "BTTS",
			SelectionKey:   "YES",
			RawProbability: 0.85,
			DecisionStatus: decisionStatusSelected,
		},
		{
			StrategyID:     strategyFeaturePickID,
			PolicyVersion:  1,
			ThresholdPct:   80.0,
			FixtureID:      fixtureID,
			KickoffAt:      kickoff,
			MatchdayDate:   "2026-12-18",
			MatchdayTimezone: "Africa/Lagos",
			DecisionAt:     now,
			ForecastID:     forecastID,
			ModelID:        "MVP_FORECAST",
			ModelVersion:   "v1",
			ProvenanceKey:  "test-prov-2",
			FeatureKey:     "btts",
			MarketID:       "BTTS",
			SelectionKey:   "YES",
			RawProbability: 0.85,
			DecisionStatus: decisionStatusSelected,
		},
	})
	if err != nil {
		t.Fatalf("seed decision snapshots: %v", err)
	}

	// Publish an initial empty snapshot, then recover from decision snapshots via auditable revision.
	claim, err := store.ClaimDailyRecommendationGeneration(ctx, "2026-12-18", "Africa/Lagos", dailySnapshotDefaultScope, now, staleSnapshotGenerationTimeout)
	if err != nil || claim.Outcome != claimOutcomeClaimed {
		t.Fatalf("claim failed: %+v err=%v", claim, err)
	}
	emptyHeader := DailyRecommendationSnapshot{
		RecommendationDate: "2026-12-18", Timezone: "Africa/Lagos", Scope: dailySnapshotDefaultScope,
		PolicyVersion: 1, GlobalDefaultThresholdPct: 80, StrategyVersion: dailyStrategyVersion,
		IsEmpty: true, GeneratedAt: &now, PublishedAt: &now, DataCutoffAt: &now,
	}
	origBundle, err := store.PublishDailyRecommendationSnapshot(ctx, claim.SnapshotID, claim.Attempt, emptyHeader, nil, nil)
	if err != nil {
		t.Fatalf("publish empty: %v", err)
	}

	recovered, err := store.RecoverDailySnapshotFromDecisionSnapshots(
		ctx, "2026-12-18", "Africa/Lagos", dailySnapshotDefaultScope,
		"Recover prematurely frozen empty snapshot from decision snapshots", "test-operator", now.Add(time.Hour),
	)
	if err != nil {
		t.Fatalf("recover snapshot: %v", err)
	}
	if recovered.Snapshot.RevisionNumber != 2 || recovered.Snapshot.SupersedesSnapshotID == nil || *recovered.Snapshot.SupersedesSnapshotID != origBundle.Snapshot.SnapshotID {
		t.Fatalf("expected revision 2 superseding %q, got %+v", origBundle.Snapshot.SnapshotID, recovered.Snapshot)
	}
	if len(recovered.Items) != 2 {
		t.Fatalf("expected 2 recovered items (STANDARD + ONE_PICK_PER_FEATURE), got %d", len(recovered.Items))
	}

	// Idempotent second recovery call returns same revision without duplicating.
	recoveredAgain, err := store.RecoverDailySnapshotFromDecisionSnapshots(
		ctx, "2026-12-18", "Africa/Lagos", dailySnapshotDefaultScope,
		"Recover prematurely frozen empty snapshot from decision snapshots", "test-operator", now.Add(2*time.Hour),
	)
	if err != nil || recoveredAgain.Snapshot.SnapshotID != recovered.Snapshot.SnapshotID {
		t.Fatalf("expected idempotent recovery, got %+v err=%v", recoveredAgain, err)
	}

	// Insert an item WITHOUT an odds_state row and verify LEFT JOIN still loads it.
	mustExec(t, pool, `
		INSERT INTO football.daily_recommendation_items (
			snapshot_id, strategy_id, fixture_id, recommendation_date, timezone,
			competition_id, competition_name, competition_snapshot_json,
			home_team_id, home_team_name, away_team_id, away_team_name,
			original_kickoff_at, fixture_snapshot_json,
			market_id, market_name, market_category, selection_key, selection_label,
			rank_position, model_probability, probability_pct, threshold_pct, threshold_source,
			model_id, model_version, forecast_id, generated_at, published_at
		) VALUES (
			$1::uuid, 'STANDARD', $2::uuid, '2026-12-18', 'Africa/Lagos',
			$3::uuid, 'Test League', '{}'::jsonb,
			$4::uuid, 'Arsenal', $5::uuid, 'Chelsea',
			$6, '{}'::jsonb,
			'RESULT_1X2', 'Match Result', 'RESULT', 'HOME', 'Home Win',
			2, 0.84, 84.0, 80.0, 'GLOBAL_DEFAULT',
			'MVP_FORECAST', 'v1', $7::uuid, $8, $8
		)
	`, recovered.Snapshot.SnapshotID, fixtureID, compID, homeID, awayID, kickoff, forecastID, now)

	loaded, err := store.LoadPublishedDailyRecommendationSnapshot(ctx, "2026-12-18", "Africa/Lagos", dailySnapshotDefaultScope)
	if err != nil {
		t.Fatalf("load published snapshot with missing odds row: %v", err)
	}
	if len(loaded.Items) != 3 {
		t.Fatalf("expected 3 items including item without odds_state row, got %d", len(loaded.Items))
	}
}
