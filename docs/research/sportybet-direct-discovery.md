# SportyBet Direct Integration — Live Discovery, Reverse Engineering & Experimental Prototype

**Date:** 2026-12-18 (UTC)
**Worktree / Branch:** `.local/worktrees/sportybet-direct-prototype` / `ft/sportybet-direct-prototype` (Task #1577, base `origin/main` @ `a26b07ed`)
**Status:** Experimental prototype & live-data evidence only. Zero production changes; no automatic activation or synchronization enabled.

## 1. Executive Recommendation

**Recommendation: Proceed to a separate `sportybet_direct` production integration phase.**

Independent read-only retrieval against SportyBet Nigeria's public `factsCenter` JSON API works reliably with **zero OddsRelay token, zero authentication, zero CAPTCHA, and zero browser automation**. In live testing on 2026-12-18:

- `pcUpcomingEvents` returned **282 upcoming football fixtures across 61 competitions** (3 pages, 1.5–3.4s/page) and **484 fixtures over a 24h window** in compare mode — **with all three Excluded Goals markets included in bulk**.
- `factsCenter/event` returned **527–1,799 raw markets per fixture** with a **190ms median latency** (min 158ms, max 551ms) on live events.
- Continuous 6-second polling across 3 live matches captured **91 real decimal odds movements in 62 seconds (30/30 HTTP 200, 0 errors)**, including live movements on `EXCLUDED_TOTAL_GOALS` (4), `EXCLUDED_HOME_GOALS` (6), and `EXCLUDED_AWAY_GOALS` (5).
- Live `OddsRelay` failed the 24h comparison due to **monthly token exhaustion** (`207` tokens remaining until `31 Dec 2026 09:23 UTC`; request cost `231` tokens), demonstrating concrete operational and cost value in an independent direct provider.
- Normalized `sportybet_direct` snapshots passed directly into MatchForge's existing `app.BuildRecommendedDay` without modifying any production code.

---

## 2. Discovered Public Repositories & Endpoints

### Public GitHub Implementations Reviewed

| Repository | Approach | Key Findings Reused |
| --- | --- | --- |
| `UbongErnest/Sportybet-mcp` | TypeScript HTTP client + MCP server | `pcUpcomingEvents` + market ID catalogue (`1`, `10`, `11`, `16`, `18`, `19`, `20`, `29`), polite request pacing, millisecond epoch `estimateStartTime`, `isActive` outcome filtering. |
| `Edehisaboi/sportyBet-odds-scraper` | Node.js Apify actor (`got-scraping`) | `pcUpcomingEvents` + `factsCenter/event` two-stage strategy; **HTTP 200 `bizCode != 10000` rate-limit detection**; duplicate rows across paginated `pcUpcomingEvents` replicas; `POST pcEvents` returning 403 outside site client. |
| `lorenzosntr-pawa/bookieskit` | Multi-bookmaker Python library | Multi-country `/api/{cc}/factsCenter/...` pattern (`ng`, `gh`, `ke`, `tz`, `za`, `cm`, `zm`); `productId=3` (pre-match) vs `productId=1` (live) on `factsCenter/event`; Sportradar `sr:match:<id>` + `eventSource` provider IDs. |

### Live SportyBet NG Endpoints Verified

Base URL: `https://www.sportybet.com/api/ng` (no API key or auth required; standard browser headers + `clientid: web`, `operid: 2`, `platform: web`).

| Endpoint | Method | Verified Result | Notes |
| --- | --- | --- | --- |
| `/factsCenter/pcUpcomingEvents` | GET | HTTP 200, `bizCode=10000`, 1.5–3.4s/page | Paginated upcoming football fixtures **including bulk `marketId` filtering** (`450004`, `450005`, `450006` work in bulk!). Replica drift causes occasional duplicates across pages. |
| `/factsCenter/event?eventId=sr:match:<id>&productId=3\|1` | GET | HTTP 200, `bizCode=10000`, 158–2489ms | Full event detail: 1,223–1,799 markets pre-match, ~527 markets live. `productId=3` pre-match, `productId=1` live. |
| `/factsCenter/liveOrPrematchEvents?sportId=sr:sport:1` | GET | HTTP 200, `bizCode=10000`, 2.50s, 1.89 MB | Active live/in-play football events (66 events returned during experiment). |
| `/factsCenter/popularAndSportList?sportId=sr:sport:1&productId=3\|1` | GET | HTTP 200, `bizCode=10000`, 1.07–1.85s | Sport/category/tournament hierarchy. |
| `/factsCenter/simpleEvent?eventId=sr:match:<id>` | GET | HTTP 200, `bizCode=10000`, 2.70s, 2.31 MB | Alternate event-detail payload. |
| `https://alive-ng.sportybet.com/socket.io/` | WS / polling | **HTTP 403 Forbidden** (both `EIO=3` and `EIO=4`) | Discovered in `window.__socketUrl__` and `base.adeb2472d9.js` (`PUSH_TYPE: {MULTI, GROUP, SPECIAL}`, `devType: "WEB"`, `productCode: 6`). Blocks unauthenticated direct handshake; **HTTP polling of `factsCenter/event` is the reliable direct method without browser session emulation.** |

---

## 3. Excluded Goals Availability & Exact Canonical Mappings

All three MatchForge Excluded Goals markets are **natively exposed in both `pcUpcomingEvents` (when requested via `marketId`) and `factsCenter/event`**:

| SportyBet Market ID | SportyBet `desc` / `name` | Specifier | MatchForge Canonical Market | Outcome Mapping | Live Bulk Coverage (282 fixtures) |
| --- | --- | --- | --- | --- | --- |
| `450004` | `Excluded Number of Goals` / `Excluded Goals` | none | `EXCLUDED_TOTAL_GOALS` | `0`→`NOT_0`, `1`→`NOT_1`, `2`→`NOT_2`, `3`→`NOT_3`, `4`→`NOT_4`, `5+`→`NOT_5_PLUS` | **268 / 282 (95.0%)** |
| `450005` | `Excluded Number of Goals - Home` / `Excluded Goals - Home` | none | `EXCLUDED_HOME_GOALS` | `0`→`NOT_0`, `1`→`NOT_1`, `2`→`NOT_2`, `3+`→`NOT_3_PLUS` | **248 / 282 (87.9%)** |
| `450006` | `Excluded Number of Goals - Away` / `Excluded Goals - Away` | none | `EXCLUDED_AWAY_GOALS` | `0`→`NOT_0`, `1`→`NOT_1`, `2`→`NOT_2`, `3+`→`NOT_3_PLUS` | **248 / 282 (87.9%)** |
| `810002` | `Excluded Number of Goals - First Half` | none | *(excluded / non-FT)* | Explicitly skipped (`NonFullTimeSkipped`) to prevent collision with full-time `EXCLUDED_TOTAL_GOALS` | Skipped safely |

### Sample Live Odds (`sr:match:72221498`, Bournemouth vs Coventry City, retrieved 2026-12-18T19:53–19:59 UTC)

- `450004` (`EXCLUDED_TOTAL_GOALS`): `0=1.02`, `1=1.10`, `2=1.20`, `3=1.23`, `4=1.16`, `5+=1.23`
- `450005` (`EXCLUDED_HOME_GOALS`): `0=1.07`, `1=1.23`, `2=1.29`, `3+=1.60`
- `450006` (`EXCLUDED_AWAY_GOALS`): `0=1.61`, `1=1.48`, `2=1.14`, `3+=1.03`
- `1` (`RESULT_1X2`): `Home=1.41`, `Draw=5.52`, `Away=7.72`
- `10` (`DOUBLE_CHANCE`): `1X=1.11`, `12=1.17`, `X2=2.80`
- `11` (`DRAW_NO_BET`): `Home=1.15`, `Away=5.60`
- `29` (`BTTS`): `Yes=1.81`, `No=2.00`
- `16` (`ASIAN_GOAL_HANDICAP`, `hcp=-1.5`): `Home (-1.5)=2.00`, `Away (+1.5)=1.80` (away `Point` negated before calling `oddsrelay.NormalizeMarketSelection` so both sides normalize to `home_handicap`: `HOME_-1.5`, `AWAY_-1.5`)
- `19` (`TEAM_GOALS`, Home, `total=1.5`): `Over 1.5=1.43`, `Under 1.5=2.85`
- `20` (`TEAM_GOALS`, Away, `total=1.5`): `Over 1.5=4.10`, `Under 1.5=1.24`

---

## 4. Live-Data Discover Results (2026-12-18T19:59:33Z)

Evidence file: `.local/tmp/sportybet-direct-evidence/discover-20261218T195933Z.json`

- **Upcoming fixtures (3 pages, 24h):** 282 unique fixtures across 61 competitions (`pcUpcomingEvents`, HTTP 200, `bizCode=10000`).
  - Page 1: 96 events, 2.71 MB, 3,385 ms
  - Page 2: 91 events, 1.81 MB, 1,498 ms
  - Page 3: 95 events, 1.42 MB, 1,563 ms
- **Live events:** 66 active football events (`liveOrPrematchEvents`).
- **Listing vs Detail market comparison:** On all 5 sampled Premier League fixtures (`Brentford vs Newcastle`, `Bournemouth vs Coventry City`, `Leeds United vs Fulham`, `Man City vs Hull City`, `Liverpool vs Tottenham`), requesting `marketId=1,10,11,16,18,19,20,29,450004,450005,450006` in `pcUpcomingEvents` returned the **exact same 14 canonical markets** as `factsCenter/event` (`extra_markets_in_detail: null`). `factsCenter/event` additionally exposes 1,200–1,760 non-core markets (correct score, corners, bookings, player props, interval markets).
- **Live event sample (`sr:match:72513382`, Bayern Munich vs Werder Bremen, H1 28:52):** 527 raw markets, 24 mapped active markets (50 outcomes), 203 inactive markets skipped, 5 inactive outcomes skipped, 3 invalid odds skipped, 79 non-full-time markets skipped, 576 ms latency.

---

## 5. Live Odds Movement Evidence (Polling)

Evidence file: `.local/tmp/sportybet-direct-evidence/poll-20261218T200004Z.json`

- **Window:** `2026-12-18T20:00:04Z` → `2026-12-18T20:01:06Z` (10 iterations × 6s interval, 3 live matches).
- **Reliability:** **30/30 requests succeeded (0 errors)**; latency min **158ms**, median **190ms**, max **551ms**.
- **Events polled:**
  - `sr:match:71945496` — Lecce vs Inter (`H1`, `0:0`, `13:41`, 40 active selections)
  - `sr:match:72513382` — Bayern Munich vs Werder Bremen (`H1`, `1:0`, `30:23`, 50 active selections)
  - `sr:match:76735554` — Aviron Bayonnais FC vs Angers (`H1`, `0:0`, `12:50`, 46 active selections)
- **Total real price changes observed:** **91**
  - `TEAM_GOALS`: 19
  - `ASIAN_GOAL_HANDICAP`: 15
  - `RESULT_1X2`: 8
  - `BTTS`: 7
  - `EXCLUDED_HOME_GOALS`: 6
  - `EXCLUDED_AWAY_GOALS`: 5
  - `DOUBLE_CHANCE`: 5
  - `TOTAL_GOALS_3_5`: 5
  - `TOTAL_GOALS_4_5`: 5
  - `EXCLUDED_TOTAL_GOALS`: 4
  - `TOTAL_GOALS_1_5`: 4
  - `DRAW_NO_BET`: 3
  - `TOTAL_GOALS_5_5`: 3
  - `TOTAL_GOALS_2_5`: 2
- **Sample observed price movements:**
  - `2026-12-18T20:00:11.72495Z` `sr:match:71945496` `RESULT_1X2|HOME`: `8.90 -> 8.80 (-0.100)`
  - `2026-12-18T20:00:11.72495Z` `sr:match:71945496` `TOTAL_GOALS_1_5|UNDER`: `4.25 -> 4.10 (-0.150)`
  - `2026-12-18T20:00:11.72495Z` `sr:match:71945496` `TEAM_GOALS|AWAY_UNDER_1_5`: `2.60 -> 2.55 (-0.050)`
  - `2026-12-18T20:00:11.72495Z` `sr:match:71945496` `BTTS|YES`: `2.10 -> 2.15 (+0.050)`
  - `2026-12-18T20:00:18.427587Z` `sr:match:71945496` `DOUBLE_CHANCE|HOME_OR_DRAW`: `2.90 -> 2.95 (+0.050)`

---

## 6. Comparison Against OddsRelay

Evidence file: `.local/tmp/sportybet-direct-evidence/compare-20261218T200019Z.json`

| Dimension | `sportybet_direct` | `oddsrelay` |
| --- | --- | --- |
| Auth / Cost | None (\$0, 0 tokens) | API key + monthly token quota |
| 24h upcoming run (2026-12-18T20:00Z) | **484 events retrieved** | **Failed:** `EXPIRED` — request cost 231 tokens, only 207 left until `31 Dec 2026 09:23 UTC` |
| Excluded Goals (`450004`/`450005`/`450006`) | Native in bulk listing & event detail | Not exposed by OddsRelay v2 default markets |
| Live in-play polling | Verified (`190ms` median, 91 changes/min) | Quota-constrained |
| Official API SLA / Stability | Undocumented public web API (subject to change) | Commercial aggregator SLA |

*Note:* Paired per-selection OddsRelay vs SportyBet Direct price diffs could not be captured live in this run solely because the existing OddsRelay account had insufficient remaining tokens (`207` left vs `231` required for 24h).

---

## 7. MatchForge Recommended Page Shadow Compatibility

Evidence file: `.local/tmp/sportybet-direct-evidence/shadow-20261218T195950Z.json`

Passed live `sportybet_direct` `oddsrelay.DayOddsSnapshot` directly through `app.BuildRecommendedDay` (read-only, zero production edits, `min_recommended_odds=1.15`):

- **Baseline live snapshot:** `3/3` fixtures recommended, `6` total picks, `39` qualifying markets evaluated, `31` odds-matched markets, `0` probability-only fixtures.
  - `Leeds United vs Fulham`: `EXCLUDED_TOTAL_GOALS|NOT_1` (`1.18`), `DOUBLE_CHANCE|HOME_OR_AWAY` (`1.29`)
  - `Bournemouth vs Coventry City`: `EXCLUDED_TOTAL_GOALS|NOT_5_PLUS` (`1.23`), `EXCLUDED_TOTAL_GOALS|NOT_4` (`1.16`)
  - `Brentford vs Newcastle`: `EXCLUDED_TOTAL_GOALS|NOT_5_PLUS` (`1.21`), `EXCLUDED_TOTAL_GOALS|NOT_4` (`1.17`)
- **Price-shifted replay (`-0.08` near threshold, `+0.08` above):** `odds_matched_markets` dropped `31 -> 27` and published selections updated deterministically (`EXCLUDED_TOTAL_GOALS|NOT_3` replaced `NOT_1` / `NOT_4`).

---

## 8. Limitations, Failure Modes & Reliability Tests

Verified in `go/api/internal/sportybetdirect/sportybetdirect_test.go` (all passing with `-race`):

1. **HTTP 200 rate limits (`bizCode != 10000`):** Handled with explicit `bizCode` check, rate-limit message detection, and exponential backoff with jitter.
2. **Empty bodies, malformed JSON, missing `data` field, HTTP 503, context timeouts:** Fail cleanly with typed `*oddsrelay.ProviderError`.
3. **Invalid/inactive odds & markets:** Suspended markets (`status != 0`), inactive outcomes (`isActive != 1`), and invalid odds (`<= 1.01`, negative, `NaN`, non-numeric) are rejected and counted explicitly.
4. **First-half Excluded Goals collision (`810002`):** Explicitly skipped so it never contaminates full-time `EXCLUDED_TOTAL_GOALS`.
5. **Paginated replica duplicates:** `FetchUpcomingEvents` deduplicates by `eventId`, retaining the richer/fresher record and reporting duplicate counts.
6. **Polling state transitions & recovery:** Detects `EVENT_ID_CHANGED`, `STATUS_CHANGED`, `SELECTION_ADDED`, `SELECTION_REMOVED`, `EVENT_MISSING`, price deltas, and stale prices (`StaleThreshold`), with JSON state save/load avoiding duplicate deltas on restart.
7. **Known limitation:** `alive-ng.sportybet.com` Socket.IO push endpoint returns HTTP 403 to direct unauthenticated clients; polling `factsCenter/event` is required. Additionally, SportyBet's API is undocumented and could change headers, paths, or market IDs without notice.

---

## 9. Prototype Files & Next Phase

### Files Added (Isolated Worktree Only)
- `go/api/internal/sportybetdirect/client.go` — `oddsrelay.Provider` implementation, `bizCode` envelope parser, pacing/retry/backoff, deduplication.
- `go/api/internal/sportybetdirect/normalize.go` — SportyBet market/outcome translator delegating to `oddsrelay.NormalizeMarketSelection`.
- `go/api/internal/sportybetdirect/poll.go` — Continuous live poller, delta tracker, staleness flagging, restart state persistence.
- `go/api/internal/sportybetdirect/sportybetdirect_test.go` — Deterministic unit & failure-mode tests.
- `go/api/cmd/sportybetdirect/main.go` — Standalone CLI (`discover | poll | compare | shadow`).

### Next Phase (Separate Integration PR)
1. Register `sportybet_direct` as an independent opt-in provider behind an explicit feature flag (default `false`), keeping `oddsrelay` observations isolated.
2. Add health monitoring metrics (`bizCode` errors, rate-limit hits, latency, staleness, Excluded Goals coverage %).
3. Persist `sportybet_direct` observations and price history using the existing `football.recommendation_odds_quotes` table (`provider = 'sportybet_direct'`).
4. Run shadow-mode comparison once OddsRelay tokens reset (`2026-12-31`) to record paired decimal odds diffs on identical canonical fixtures before any production switch.
