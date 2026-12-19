# SportyBet Direct Odds Architecture & Retirement of OddsRelay / OddFeeds

**Status:** Implemented on branch `ft/sportybet-direct-prototype` (Task #1577); background sync gated OFF by default (`SPORTYBET_DIRECT_SYNC_ENABLED=false`).

## 1. Architecture

```text
go/api/internal/odds/                 # Provider-neutral contracts, health, canonical normalization, Redis/singleflight cache
go/api/internal/sportybetdirect/      # Independent SportyBet NG Direct HTTP client, normalizer, adaptive poller, telemetry
go/api/cmd/sportybetdirect/           # Standalone CLI: discover | poll | shadow | health
go/api/internal/app/                  # Single central oddsProvider (CachedProvider wrapping sportybetdirect.Client)
football.recommendation_odds_quotes   # Existing append-only PostgreSQL table (provider='sportybet_direct' for new rows)
```

### Reusable Interfaces (`go/api/internal/odds`)
- `Provider`: `FetchSoccerDayOdds(ctx, startUTC, endUTC, forceRefresh) (DayOddsSnapshot, error)`
- `LiveProvider`: extends `Provider` with `FetchLiveSoccerOdds(ctx) (DayOddsSnapshot, error)` and `Health() ProviderHealth`
- `FixtureOddsReader`: `FetchEventOdds(ctx, providerEventID, live) (EventOdds, error)`
- `NormalizeMarketSelection(marketKey, outcome)` — single canonical taxonomy including `EXCLUDED_TOTAL_GOALS`, `EXCLUDED_HOME_GOALS`, `EXCLUDED_AWAY_GOALS`, `ASIAN_GOAL_HANDICAP`, `TEAM_GOALS`, `TOTAL_GOALS_1_5..5_5`, `BTTS`, `RESULT_1X2`, `DOUBLE_CHANCE`, `DRAW_NO_BET`.
- `CachedProvider` — singleflight, process-local and Redis copies (`matchforge:odds:v2:`), with `Health()` passthrough. The last good snapshot is kept for `SPORTYBET_DIRECT_MAX_STALENESS`; past its TTL it is served while one background refresh runs. A failed refresh returns that snapshot with the cause in `RefreshError` and is not repeated for 30 seconds. A refresh that loses some pages keeps the earlier events it could not re-read, each with its own read time.
- Failure codes separate `timeout`, `network_error`, `request_canceled` and the provider's own errors. A price is stale when SportyBet NG has not confirmed it within the maximum staleness, not when it last moved.
- `GET /v1/recommended` lists only picks with qualified odds: a price at or above the floor that is locked at kickoff or was confirmed within the maximum staleness. Published picks and stored odds are never deleted; a pick returns when its odds do.

### SportyBet Direct Module (`go/api/internal/sportybetdirect`)
- Independent of OddsRelay and OddFeeds (imports only `go/api/internal/odds`).
- Verified read-only endpoints (`https://www.sportybet.com/api/ng/factsCenter/...`): `pcUpcomingEvents`, `event` (`productId=3` pre-match, `productId=1` live), `liveOrPrematchEvents`, `popularAndSportList`, `simpleEvent`.
- Enforces `bizCode == 10000`, detects HTTP 200 rate limits, retries with exponential backoff + jitter, deduplicates paginated replica overlaps, skips suspended markets/inactive outcomes/invalid odds/first-half Excluded Goals (`810002`).
- Exposes evidence-backed `Health()` (`Healthy == true` only when `LastSuccessUTC` is within `StaleThreshold`, never merely because a worker is running).
- Provides `AdaptivePollConfig` (pre-match far 15m, near 2m, live 30s, active live 15s) and checkpoint/restart state recovery.

## 2. Migrated Consumers
- `go/api/internal/app/app.go` — single `oddsProvider` + `sportyBetClient`, `GET /v1/admin/odds/health`, gated `PERMANENT` sync schedule (`SPORTYBET_DIRECT_SYNC_ENABLED`).
- `go/api/internal/app/config.go` — replaced all OddsRelay/OddFeeds env vars with `SPORTYBET_DIRECT_*`.
- `go/api/internal/app/recommended_odds_schedule.go` — `SportyBetDirectSyncProgress` (`PERMANENT` lifecycle, stage, activity, fixtures discovered/processed, markets retrieved, quotes stored, failures, freshness).
- `go/api/internal/app/recommended_handlers.go`, `recommended_engine.go`, `recommended_daily_snapshot.go`, `recommended_odds_capture.go`, `recommended_odds_lifecycle.go`, `recommended_store.go`, `recommended_team_goals_shadow.go`.
- `python/football/src/football/forecasting/recommendation_evaluation.py` & `recommendation_team_goals.py` (reads neutral `odds_eligible` with legacy fallback for archived offline evaluation payloads).
- `python/football/tests/test_recommended_odds_isolation.py` (extended to isolate `sportybet_direct` alongside retired providers).
- `web/components/recommended-page.tsx` & `web/components/recommended-page.test.tsx`.
- `.env.example`.

## 3. Retired Packages & Files Removed
- `go/api/internal/oddsrelay/`
- `go/api/internal/oddfeeds/`
- `go/api/internal/oddscompare/`
- `go/api/cmd/oddscompare/`
- `go/api/internal/app/recommended_provider_switch_test.go`
- `go/api/internal/app/recommended_odds_persistence_test.go`

Unrelated providers (Soccerway, FotMob, API-Football, SoccerVital, PredictZ) are untouched.

## 4. Explicit Single-Bookmaker Coverage Delta
Retiring OddsRelay and OddFeeds moves MatchForge from aggregated/multi-bookmaker feeds to a single first-party bookmaker source (**SportyBet NG**):
- **Lost:** Other bookmakers previously available via OddFeeds multi-bookmaker aggregation, and OddsRelay's commercial aggregator SLA.
- **Gained:** Zero token/subscription dependency (\$0), native bulk & live **Excluded Goals** (`450004`→`EXCLUDED_TOTAL_GOALS`, `450005`→`EXCLUDED_HOME_GOALS`, `450006`→`EXCLUDED_AWAY_GOALS`; 95%/88%/88% bulk coverage observed live on 2026-12-18), and verified live in-play polling (`190ms` median latency, 91 real price changes/min).
- **Historical Data Provenance:** No database rows were deleted or rewritten. Historical `oddsrelay` and `oddfeeds` rows in `football.recommendation_odds_quotes` retain their original `provider` provenance.

## 5. Production Activation Status
- `SPORTYBET_DIRECT_SYNC_ENABLED` defaults to `false`.
- Release declaration: `infrastructure/release/operations/sportybet-direct-discovery-prototype.json` (`NONE`, zero schema migrations).
- See [discovery report](../research/sportybet-direct-discovery.md) for live-data evidence captured on `2026-12-18`.
