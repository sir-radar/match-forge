# P06 — Admin tables, Redis caching and market contracts

Working record for roadmap tickets P06-01 and P06-02 (owner task instruction of
16 November, with P06-01 approved by `AUTHORIZE_UNIFIED_P05_RELEASE_AND_FOLLOW_UP_GATES_V1`).
It holds the measured baseline, the table inventory, the contracts this work
adds and the release conditions. Retire it into the owning documents
(`docs/api/openapi.yaml`, `docs/architecture.md`, the operations runbooks) when
P06 is released.

## Phase 0 — baseline (16 November 2026)

Starting point: `main` at `f6b1db3` (PR #271 merged after PR #270). Nothing
merged since the P05 release besides its release record and a test-timing fix.

### Measured on the operating stack

Read-only GET requests from loopback with the web Origin, sent by
`scripts/benchmark_admin_reads.py --repeat 8` at 11:24–11:40 UTC while the
scheduled syncs ran. Latencies are milliseconds.

| Endpoint | Status | Bytes | p50 | p95 |
| --- | --- | ---: | ---: | ---: |
| `/v1/admin/sync-runs` | 200 | 75,945 | 6,303 | 8,859 |
| `/v1/admin/sync-runs/history?page_size=25` | 200 | 35,345 | 26 | 106 |
| `/v1/admin/live-sync/providers?window=24h` | 200 | 2,742 | 941 | 1,910 |
| `/v1/admin/market-readiness/scopes` | 200 | 12,042 | 8 | 8 |
| `/v1/admin/work?page_size=20` | 200 | 13,810 | 213 | 317 |
| `/v1/admin/resolution/overview` | 200, 504 | 3,493 | 20,548 | 25,117 |
| `/v1/admin/resolution/identity?page_size=20` | 200, 504 | 37,852 | 4,663 | 21,241 |
| `/v1/admin/resolution/fixtures?page_size=20` | 200, 504 | 112 | 20,391 | 21,361 |
| `/v1/admin/resolution/results?page_size=20` | 504 | 112 | 20,455 | 23,123 |
| `/v1/admin/external-sources/registry` | 200 | 6,821 | 14,027 | 19,625 |
| `/v1/admin/external-sources/activity` | 200 | 9,588 | 352 | 2,314 |
| `/v1/admin/rivalry-overview` | 200 | 5,210 | 792 | 2,251 |
| `/v1/admin/rivalries?page_size=20` | 200 | 15,483 | 43 | 63 |
| `/v1/admin/rivalry-links` | 200 | 7,052 | 75 | 129 |
| `/v1/admin/storage` | 200 | 289,359 | 38 | 84 |
| `/v1/admin/backup` | 200 | 9,931 | 3,912 | 4,882 |
| `/v1/external-predictions?page_size=100` (no date) | 200, 504 | 29 | 30,053 | 30,096 |
| `/v1/performance` | 200 | 13,634 | 3,143 | 10,649 |

From 11:47 UTC `/v1/admin/sync-runs` returned 504 after the 30-second handler
deadline on three consecutive requests, so Data Sync and Live Sync could not show
their status. The cost is its coverage aggregate: one statement with 26 counts.
Its largest part, `product_eligible_match_history`, is a `DISTINCT ON` over
`product_match_history_decisions` (916,721 rows, 405 MB; table statistics
estimated 27,069). Counting it alone took more than 60 s on a cold cache with
I/O waits; the other counts took 0.05–1.9 s each. The same aggregate runs for
every Data Sync or Live Sync load and again after every committed `admin:sync`
event (149 events in the last hour, about 2.5 a minute), once per open tab.

Server-rendered pages (curl against `next dev`, warm, five requests; time to
first byte / complete stream, seconds):

| Page | First byte | Complete | HTML KB |
| --- | ---: | ---: | ---: |
| `/admin/data-sync` | 0.2–0.9 | 28.5–29.5 | 125 |
| `/admin/live-sync` | 0.2–0.7 | 28.4–29.1 | 171 |
| `/admin/market-readiness` | 0.05–0.08 | 0.13–0.36 | 37 |
| `/admin/resolution` | 0.15–0.22 | 20.4–25.1 | 40–44 |
| `/admin/external-sources` | 0.07–0.16 | 1.1–11.3 | 86 |
| `/admin/rivalries` | 0.07–0.13 | 0.25–0.94 | 61 |
| `/admin/storage` | 0.08–0.19 | 3.3–5.3 | 224 |
| `/admin/backup` | 0.05–0.13 | 2.9–6.6 | 36 |
| `/predictions` | 0.08–0.15 | 0.08–0.15 | 29 (no data in HTML) |

Data Sync and Live Sync stream their shell at once and the data after
the 28-second `adminRequest` deadline, which ends with the coverage failure above.
Browser paint timings were not recorded: the in-app browser pane was hidden
and did not fire load events, so its numbers would be wrong.

Operating database: 17 GB, extensions `plpgsql` and `btree_gist` only (no
`pg_stat_statements`), 33,620 sync runs (1,352 in the last 24 hours).

### Redis

The compose service runs `redis:8.10.0` with `--appendonly yes`, default RDB
snapshots, no `maxmemory` and policy `noeviction`. It held 0 keys and 1.4 MB.
No MatchForge code reads or writes Redis: the Go API only sends `PING` for
`/readyz` (`dependencies.go`). There is no Redis client library in any language.
A cache needs a bounded memory limit with an eviction policy, keys that always
carry a TTL, and nothing secret in the values because AOF writes them to disk.

### Admin table and API inventory

“Backend” means the API filters, sorts and pages; “complete” means the full
dataset is returned and its size is bounded by nature.

| Route / section | Endpoint | Server-rendered | Collection behaviour | Finding |
| --- | --- | --- | --- | --- |
| Data Sync status and overview | `/v1/admin/sync-runs` | yes | latest 50 runs plus active runs | “Operations in the last 24 hours” and the “failed in the last 24 hours” attention item count only the 50 loaded runs: 44 succeeded and 2 failed shown against 1,280 succeeded, 28 failed and 40 cancelled actually recorded. Coverage aggregate times out (above). |
| Data Sync / Live Sync audit log | `/v1/admin/sync-runs/history` | first page | backend keyset cursor, status/type/search filters, exact total | P05 contract; kept unchanged. |
| Data Sync settlement panel | `/v1/admin/external-settlement/preview` | no, loads on mount | aggregate | Client-side waterfall after hydration. |
| Data Sync result recovery | `/v1/fixtures` (selected day) | no | day list filtered in the browser to 50 options | Selector only; the full day is loaded and searched. |
| Live Sync providers | `/v1/admin/live-sync/providers` | yes | per-provider aggregates | No table paging needed. |
| Market Readiness selector | `/v1/admin/market-readiness/scopes` | yes | search, top 25 | Silently stops at 25 matches; the operator is not told to narrow the search. |
| Market Readiness report | `/v1/admin/market-capabilities` | on demand | diagnostic per scope | Runs a diagnostic process; intentionally not prefetched. |
| Resolution Center | `/v1/admin/resolution/{view}` | yes, streamed | backend offset paging, filters, exact counts, fixed priority order | Python worker reads take 20–25 s and time out. |
| External Sources registry | `/v1/admin/external-sources/registry` | yes, streamed | backend offset paging and search | 14 s p50. |
| External Sources activity | `/v1/admin/external-sources/activity` | yes, streamed | backend offset paging, exact total | Offset pages over an append-only history move when attempts are added between page loads. |
| External Sources management | `/v1/admin/external-sources/{code}/management` | yes | latest 30 versions, 10 reviews, 30 events | Older entries are cut off without saying so. |
| External Sources performance | `/v1/admin/external-sources/performance` | yes | cohort aggregates | Grouped report, no paging needed. |
| Rivalries | `/v1/admin/rivalries`, `/rivalry-links`, `/rivalries/{id}` | yes, streamed | backend offset paging, search, status | Detail shows the latest 50 events without a total. |
| Storage summary | `/v1/admin/storage` | yes | complete | — |
| Storage inventory | `/v1/admin/storage/resources` | no, loads on mount; polls every 4 s only while an operation runs | complete inventory filtered and sorted in the browser | A bounded inventory of local resources, not a table that grows. |
| Backup & Recovery | `/v1/admin/backup` | yes | latest 20 manual backups | Rare runs; 20 is a display window. |
| Work queue | `/v1/admin/work`, `/v1/admin/operations/{domain}` | not used by a page | backend offset paging, state filter | No Admin consumer today. |
| External Predictions (public) | `/v1/external-predictions/archive` | no, loads on mount | whole selected day in one response, no visible paging | One unbounded response; nothing in the HTML. |
| Performance (public) | `/v1/performance` | no | backend paging | 3–10 s. |

No Admin route polls over HTTP except Storage while a storage operation is
active and the render-only clocks, which request nothing. Committed updates
arrive through the P04 event stream.

### Operational findings

- **Outage of 16 November 09:04–10:38 UTC (P05 release).** The FotMob run
  `233cfa42` was finalised at 09:04:04 with “interrupted by API shutdown”. The
  API writes that only after its root context is cancelled by SIGINT or SIGTERM,
  so the API shut down in an orderly way; it did not crash and was not killed
  outright. Both interrupt routes start in the terminal that ran `make dev`:
  Ctrl+C, or closing the tab (`dev.sh` exits on the hang-up and its EXIT trap
  sends SIGTERM to the watchers). No log survives because output went only to
  that terminal. The cause is therefore the end of that terminal session, as the
  P05 record suspected, not a defect in the release.
- **Second outage observed in this session, 11:21–11:23 UTC.** Two `make dev`
  trees were running: one from 11:40 Lagos time in one terminal (owning the API) and
  one from 11:50 in another (owning the web; its API watcher had nothing running
  because port 8080 was taken). When the first terminal's shell ended, the API
  stopped without an orderly shutdown (FotMob run `RUNNING` until its lease
  expired), and nothing restarted it. With owner approval, the remaining
  watcher was restarted by updating the timestamp of `go/api/cmd/api/main.go`; `/readyz` returned 200 three seconds later and the
  scheduler resumed at 11:23:39. The watcher's 5-second SIGKILL after SIGTERM
  (`scripts/dev_watch.py`) is shorter than an API shutdown with a run in
  progress, which is why that run was not finalised.
- **Supervision proposal (not applied).** Run the operating API and web as two
  macOS `launchd` user agents (`~/Library/LaunchAgents`), each executing the
  built binary or `next start` from the operating checkout with `.env`
  loaded, `KeepAlive` on unexpected exit, a throttle interval, logs in
  `.local/logs/`, and an explicit `launchctl bootout` for planned stops.
  `make dev` stays the development command. Activating it changes how the
  operating stack runs and needs an owner decision; until then, run one
  `make dev` from one terminal that stays open, and check `lsof -iTCP:8080`
  before starting another.
- **Missing P05 backup.** The P05 release skipped the pre-release logical backup
  and restore check that `checkpoint_g_release` required. P06 adds no migration
  in its planned scope, but its release changes the Redis configuration and the
  serving code. The P06 operating release therefore needs a verified logical
  dump with an isolated restore check before it starts (the P04 procedure), and
  this record lists the result.

### Rollback

All P06 changes are serving code, web code and contracts with additive JSON
fields. Rollback is reverting the release commits and restarting the API and web.
Redis holds only disposable cache entries: `FLUSHDB` or the TTL removes them, and
every cached read falls back to PostgreSQL.

### Existing versus required contracts and the P06 checklist

| Need | Existing | P06 change |
| --- | --- | --- |
| Exact 24-hour operation counts on Data Sync | counted in the browser from 50 runs | backend counts by status for the last 24 hours in `/v1/admin/sync-runs` |
| Coverage that answers within the request deadline | one 26-count statement per request | cached in Redis, refreshed by one background computation at a time; the run list no longer waits for it |
| Selector that never hides matches | top 25, no indication | `has_more` and the matching total |
| Stable pages over an append-only history | offset pages move as rows arrive | `as_of` snapshot bound returned and accepted by collection activity |
| Detail lists that say what they omit | fixed recent windows | totals beside the recent windows |
| External Predictions complete without page controls | one unbounded day response | snapshot-bound keyset chunks and a virtualized table |
| Initial Admin data in the HTML | missing for storage inventory and the settlement preview | server-rendered first datasets |
| Market and standings meaning (P06-02) | `MarketDefinition`, score products, standings policy | audit and extend; see Phase 5 |

1. Phase 1: backend contracts above, Go tests and OpenAPI (TS parsers with the UI in Phase 3).
2. Phase 2: Redis cache with measured before/after numbers; drop any cache that does not help.
3. Phase 3: server-rendered initial data and UI for the new fields.
4. Phase 4: External Predictions chunks and virtualization.
5. Phase 5: P06-02 markets and standings (separate branch).
6. Phase 6: `make check integration`, Playwright and repeated benchmark.
7. Phase 7: PRs, release preconditions and the record of what was not released.

## Phase 1 — backend table contracts

All changes are additive JSON fields or optional parameters; existing parsers
ignore them.

- `GET /v1/admin/sync-runs` adds `operations_24h`: every non-backup run requested
  in the last 24 hours counted by status in SQL. The `runs` list keeps its
  latest-50-plus-active window for the status cards.
- `GET /v1/admin/market-readiness/scopes` adds `matched` and `has_more`.
- `GET /v1/admin/external-sources/activity` accepts `as_of` (the `read_at` of an
  earlier response). Counts and pages then cover attempts recorded at or before
  it, so page links stay stable while attempts arrive. Attempts are append-only
  and stamped at insert; an attempt whose insert commits after the snapshot
  but carries an earlier stamp can still appear, which a fresh read resolves.
- `GET /v1/admin/external-sources/{code}/management` adds `version_count`,
  `review_count` and `event_count`; `GET /v1/admin/rivalries/{id}` adds
  `event_count`. The recent windows are unchanged.

Kept as they are, with reasons: the P05 sync history keyset; Resolution's
priority-ordered offset pages with exact counts (cases are a work queue, not a
history); rivalry and registry offset pages (curated, slowly changing lists);
the storage inventory (a complete, bounded set of local resources); and the
latest 20 manual backups (a display window over rare runs, with the newest
verified backup reported separately).

## Phase 2 — Redis cache

See `docs/architecture.md` (Redis) for the cache contract. Only the Data Sync
coverage is cached. Rejected after review: the Resolution overview (sections
can fail on their own and return a partial result, and the page's slow part is
the case lists, which drive decisions and stay uncached); the external-sources
registry and the backup view (both include action eligibility); and public
`/v1/performance` (outside the Admin scope of this ticket). Redis keeps AOF
persistence; cached values are counts with no secrets or personal data.

### Measured benefit (gate)

Both binaries ran against `football_p06_restore`, a read-only logical copy of
the operating database (12 GB, 916,723 history decisions, migration
`202611190300`, restored 15:44–16:25 UTC on 16 November with an empty error log),
with every schedule off and no provider credentials. Before is `main` at
`cd2562b`; after is this branch. `/v1/admin/sync-runs`, milliseconds:

| Case | Before | After |
| --- | --- | --- |
| Sequential, 6 requests, p50 / p95 | 9,135 / 21,711 | 664 / 904 |
| 6 simultaneous requests | all 504 at 30,147 | all 200, p50 1,625, p95 1,896 |
| Empty cache, first request | (as above) | 200 in 11,347 with the runs and `COMPUTING` |
| Empty cache, second request | — | 200 in 3,543, joined the running computation |
| Redis stopped | — | 200 in 10,909 (`COMPUTING`), then 2,970 (`CURRENT`); `/readyz` 503 as before |
| Redis restarted | — | 971, then 431 (the AOF kept the entry) |

Cache counters after the runs: 2–3 coverage computations of about 12 s each,
16 hits, no compute errors, three Redis errors while it was stopped, one key,
1.6 MB used of 128 MB, no evictions. The market scopes selector stayed at about
23 ms p50 before and after. A new `admin:sync` revision refreshes the coverage
at most once a minute, so it is at most a minute plus one computation old; the
response shows when it was calculated. The cache is kept.

## Phase 3 — server-rendered data and UI

- Data Sync shows `operations_24h` (succeeded, failed, cancelled, queued or
  running) and raises the failed-operations attention item from it. While
  coverage is computing it says so and keeps the last coverage; the technical
  coverage shows when it was calculated.
- The settlement counts and the storage inventory and operations now render on
  the server; their islands skip the first request when they have server data.
- Market Readiness says “Showing N of M” when more competitions match, and a
  newer search cancels an older one so a slow answer cannot replace it.
- Collection activity page links carry `as_of`, with a “Show newest” link.
- Source management and rivalry details say “Latest N of M” when the recent
  window leaves history out.

Server-rendered HTML checked with the production build against the restored
copy (no JavaScript): Data Sync contains “1,120 succeeded · 32 failed” and
“12 cancelled · 2 queued or running”, Live Sync its provider cards and Market
Readiness its competition options. The storage inventory
(`/v1/admin/storage/resources`) returned 504 after 30 s on both the copy and the
operating API: it runs `git status` and a tree walk of up to 30 s for each of the
47 worktrees on every uncached request. That predates P06 and belongs to the
storage lifecycle work; the server render waits 10 s for it and then leaves it
to the island, so the page is never slower than before.

Admin pages already rendered their first data on the server before P06
(guarded by `web/lib/admin-rendering.test.ts`). External Predictions is public
and still loads in the browser; Phase 4 changes it.

## Phase 4 — External Predictions without page controls

`GET /v1/external-predictions/archive` accepts `limit` (10–500), `cursor` and
`as_of` (OpenAPI has the contract). The first chunk's snapshot is the later of
the read time and the newest capture in scope, so a capture stamped ahead of the
read is not left out. The page reads 200-row chunks under one snapshot, loads
the next chunk when the reader is within 60 rows of the end (or on “Load more
now”), shows “N matching selections · M loaded” until the scope is complete,
keeps loaded rows and offers a retry when a chunk fails, and cancels the read
when the day or a filter changes. A committed prediction event re-reads at
least the loaded rows under a new snapshot and swaps them in at once. Above 300
loaded rows only rows near the viewport render (spacer rows keep the scroll
height; `aria-rowcount`/`aria-rowindex` keep positions); “Show every loaded
row” renders them all for screen readers and printing. The previous
single-response form stays available without `limit`.

## Phase 5 — P06-02

Delivered separately in [PR #280](https://github.com/sir-radar/match-forge/pull/280):
standings rows say whether a table is a provider's or calculated from results
with unverified rules, double chance no longer reads a missing 1X2 probability
as zero, and settlement of every supported external selection is cross-checked
against the score-product rules. Its checks are recorded in
`docs/forecast-interpretation.md` §6.

## Phase 6 — verification

- `make check` on this branch (after merging `main` at `cd2562b`): pass —
  Python 2,690 tests, web 364, Rust, Go, lint, architecture, project status and
  docs.
- GitHub CI on PR #279 and PR #280: all seven checks pass, including both
  integration shards.
- Local `make integration` on the shared disposable cluster: 2 failures and 8
  errors, all timing under load (30 s `goose` migration timeouts on new test
  databases and a quota-window test that assumes a step finishes within 10 s),
  while the 12 GB copy and `make check` ran at load average 34–46. No P06 code
  path is involved. Rerun at lower load, the five affected files and the Go
  storage and database tests (including `TestReadCacheRedis*`) passed.
- Playwright predictions specs (desktop and mobile), focused Go and Python
  database tests, Redis outage and recovery, server-rendered HTML on the
  restored copy: pass, as recorded in the phases above.

## Phase 7 — release conditions

Written before the release; Phase 8 records the deployment. P06 changes serving and web code and the compose Redis flags; it
adds no migration. Before an operating release, with an owner go-ahead:

1. Take a logical backup of the operating database and restore it into a
   disposable cluster (this session's copy restored in 41 minutes with an empty
   error log; repeat it at release time, since the P05 release skipped it).
2. Recreate the Redis container so `--maxmemory 128mb --maxmemory-policy
   volatile-lru` applies, and confirm with `redis-cli config get maxmemory*`.
3. Start one supervised `make dev` (or the proposed `launchd` agents) from the
   merged commit; check `lsof -iTCP:8080` shows one API.
4. Verify `/readyz`, `/version`, Data Sync and Live Sync render with
   `operations_24h` and a coverage computed within a minute,
   `GET /v1/admin/read-cache` shows hits and no compute errors, the admin event
   stream connects, syncs keep running and External Predictions loads chunks.
5. Observe for 24 hours: cache hits and compute errors, Redis memory and
   evictions, 504s on `/v1/admin/sync-runs`, and sync continuity.

Rollback: revert the merge and restart the API and web. Redis entries expire on
their own (or `FLUSHDB`); every cached read falls back to PostgreSQL. The new
JSON fields are additive, so older clients keep working.

Follow-up outside P06: the storage inventory endpoint times out (see Phase 3),
and the Resolution Center reads take 20–25 s in their Python SQL.

## Phase 8 — operating deployment record (17 November 2026)

P06 reached the operating stack by accident, before the Phase 7 conditions were
met. This section records what happened and what was done afterwards. It does
not claim that the pre-release backup or the owner go-ahead came first.

### What happened

| Time (UTC) | Event |
| --- | --- |
| 02:04:58 | PR #279 merged (`aa96675`). |
| 02:05:14 | PR #280 merged (`6c21ad4`). |
| 02:05:54 | `git pull --ff-only` in the operating checkout fast-forwarded `main` from `ae58ba2` to `6c21ad4`, as part of a release preflight. |
| 02:05:55 | The `make dev` Go watcher (`scripts/dev_watch.py`) saw the changed `.go` files and restarted the API; it listened again at 02:06:06 on P06 code. `next dev` hot-reloaded the web. |

Gates missed before that moment: the pre-release logical backup and isolated
restore (Phase 7 step 1), the Redis recreation (step 2), a single supervised
stack (step 3) and the owner go-ahead. Main CI on `6c21ad4` was still running;
it later passed. P06 adds no migration, so the database schema did not change.
The owner chose to keep P06 running provisionally and complete the gates
afterwards rather than roll back.

### Corrective actions

- **Backup after deployment.** Server `pg_dump` 18.6 in the operating container, custom format `-Z 1`, 02:14:28–02:26:02 UTC (after the deployment, while syncs ran), 4,397,237,550 bytes, SHA-256 `c594789b863ea1e3d2d0cdf8fc76a390ac5257258aa068d2fbea4077464a4ef0`, `pg_dump` exit 0 with an empty error log. It stays in the git-ignored `.local/p06-release-2026-11-17/`. The Gate A–D dump of 16 November (`c5cb907f…`) is kept as the earlier recovery point.
- **Restore check.** 02:27:30–02:51:09 UTC into a new PostgreSQL 18.6 container with no network (stopped afterwards, kept for inspection), 4 jobs: checksum matched, 0 `pg_restore` errors, 1,663 archive entries, migration `202611190300`, 169/169 tables equal to the operating database, and every census row equal to the operating census taken at 02:26:49.
- **Redis.** At 02:16:28 the Redis container held one key, a disposable
  `sync-coverage` cache entry with a TTL, and two clients (the API and its
  readiness probe). It was recreated with `docker compose up -d redis` (volume
  `redis-data` kept). `CONFIG GET maxmemory*` now reports `134217728` and
  `volatile-lru`. During the 25-second outage `/readyz` returned 503 as
  designed, `/v1/admin/sync-runs` returned 200 in 10.5 s from PostgreSQL, the
  read-cache endpoint reported `redis_reachable: false` with no compute errors,
  and the API logged "admin read cache unavailable; reading PostgreSQL".
- **No further watcher deployments.** Until supervision is approved, Git work
  that changes files happens in separate worktrees, never in the operating
  checkout while `make dev` runs from it. This record was written in
  `.claude/worktrees/p06-release-record`.

### Verification on the operating stack

| Check | Result |
| --- | --- |
| Running code | API PID started 02:06:06 from `go run` on `6c21ad4`; `/version` reports `dev` (watcher build, no ldflags). |
| Main CI on `6c21ad4` | success |
| `/readyz` | 200 |
| `/v1/admin/sync-runs` | 200. Cold cache right after the restart: 10.9–11.4 s with `coverage_status: COMPUTING` (the page waits a third of the 30 s deadline). Warm: 0.6–5.1 s, `REFRESHING` with stale coverage served. No 504. |
| `operations_24h` | 1,139 succeeded, 35 failed, 12 cancelled, 0 queued, 4 running |
| Read cache | `hits` 2, `stale_served` 3, `computations` 2, `compute_errors` 0, mean computation 41 s at load average 33–35 (backup running), 1 entry, 0 evictions |
| Other Admin reads | Live Sync providers 7.4 s, backup 5.6 s, external sources 3.6 s, market scopes 0.08 s, work 8.2 s, storage 4.3 s; all 200 |
| Server rendering | Data Sync, Live Sync, Market Readiness and Backup return their data in the first HTML; see the mixed-build finding below |
| External Predictions | `/v1/external-predictions` 200 in 6.4 s, 1,725 items, 20 per page; chunked loading in the browser not exercised here (covered by the Playwright predictions specs in CI) |
| Standings, double chance, settlement | Covered by the PR #280 tests that pass on `main`; no standings rows came back in a 40-competition sample of the operating API, so the provider-versus-calculated label was not seen live |
| Redis fallback | Pass (above) |
| Snapshot at 02:52 UTC | Same API process (no restart since 02:06), `/readyz` 200, `/v1/admin/sync-runs` 8.5 s then 0.15 s, 5 computations (mean 33.5 s), 0 compute errors, 1.6 MB Redis memory, 0 evictions, load average 5.6 |

### Finding: mixed web build after the hot reload

`next dev` did not reload every server module after the fast-forward. The P06
components render, but the server still runs the pre-P06 `web/lib/contracts.ts`:

- `/admin/market-readiness` logs `TypeError: Cannot read properties of
  undefined (reading 'find')` at `components/market-readiness-admin.tsx:51`. The
  old `parseMarketScopes` returns an array; the P06 component expects
  `{ competitions, matched, has_more }`. The page then recovers in the browser.
- `/admin/data-sync` renders "Operations in the last 24 hours: Unknown" on the
  server, although the API returns `operations_24h`. The old `parseSyncRuns`
  drops the field.

This is a stale dev-server module, not a P06 defect: the merged sources agree,
and CI passes.

**Resolved at 03:04 UTC with an owner go-ahead.** The detached `pnpm dev` process
group (started 02:39, parent `launchd`) was stopped with SIGTERM and started
again with `nohup pnpm dev`, appending to `.local/dev-web-2026-11-17.log`; the
API watcher, in another process group, was not touched. A first start attempt
used `setsid`, which macOS lacks, so the web was down from 03:04:17 to about
03:05:50 UTC. Afterwards, server-rendered HTML: Data Sync shows “1,114
succeeded · 35 failed” and “15 cancelled · 3 queued or running” (0.64 s), Market
Readiness “Showing 25 of 1,659 matching competitions” (0.67 s) with no new
error in the log, Live Sync 1.5 s. External Predictions in the browser loaded
`/v1/external-predictions/archive?date=2026-11-17&limit=200` as one chunk (11
selections that day, no page controls, no console errors); a multi-chunk scroll
needs a day with more than 200 selections and was not exercised.

### Supervision design (needs owner approval; not installed)

The cause of both P06 and P05 incidents is that the operating stack is a
development watcher on the development checkout. The design separates them:

1. **Release directory.** Each release is a detached worktree at
   `.local/releases/<sha>` (`git worktree add --detach`), built once with
   `make build` (API binary with the commit SHA in `/version`), `uv sync
   --locked` and `pnpm build`. `.local/releases/current` is a symlink to the
   active one. Nothing watches these directories, so `git pull` in the
   development checkout cannot change the running code.
2. **Two `launchd` user agents** in `~/Library/LaunchAgents`:
   `com.matchforge.api` runs `.local/releases/current/.local/bin/football-api`
   and `com.matchforge.web` runs `pnpm start` in `current/web`. Each loads `.env`
   through a small wrapper, sets `KeepAlive` with `SuccessfulExit` false,
   `ThrottleInterval` 10 s, `ExitTimeOut` 60 s (longer than an API shutdown
   that finalises a run, unlike the watcher's 5-second SIGKILL), and writes to
   `.local/logs/`.
3. **Release and rollback.** Build the new release directory, switch the
   symlink, `launchctl kickstart -k` both agents, check `/readyz` and
   `/version`. Rollback switches the symlink to the previous SHA and kicks the
   agents again; the previous release directory stays until the next release
   is verified. Database restoration is a separate decision and never part of a
   code rollback.
4. **Cut-over.** Stop the `make dev` trees (the API watcher, PID tree from
   `scripts/dev.sh`, and the separate `pnpm dev`), then `launchctl bootstrap`
   both agents and confirm `lsof -iTCP:8080 -iTCP:3000` shows one listener each.
   `make dev` stays the development command, on other ports if it runs beside
   the agents.

### Rollback path

Code: on the operating checkout, return to `ae58ba2` (the previous verified
commit) and restart the API and web; with the watcher that is what a checkout
does on its own, so it needs an owner go-ahead. Redis entries expire or can be
flushed; every cached read falls back to PostgreSQL. The new JSON fields are
additive. The post-deployment dump is the recovery point for the database and
is restored only under a separate recovery decision.

### Clean-up

Nothing was removed. The three P06 worktrees (`p06-01`, `p06-02-market-standings`,
`p06-admin-ssr-cache-markets`) are clean, fully pushed and contained in `main`.
The 12 GB `football_p06_restore` copy lives in the `matchforge-p06-wt` compose
project of `p06-admin-ssr-cache-markets` and had no connections, but a Claude
session (running since 02:20) still has that worktree as its working
directory, so it has an active consumer. Remove the worktree and its compose
project (`docker compose down -v` there) only after that session ends and with
an owner go-ahead; the copy holds no unique data, since the post-deployment
dump is newer.

### Outstanding at the time of PR #289

- Owner approval of the supervision design above before any `launchd` agent is
  installed or the `make dev` trees are stopped.
- The 24-hour observation from Phase 7 step 5 (cache hits and compute errors,
  Redis memory and evictions, `/v1/admin/sync-runs` 504s, sync continuity).
- The coverage computation took 41 s under load; the cold cache after every
  API restart leaves Data Sync without coverage for that long.
- `docs/project-status.json` still lists P06-01 as `AUTHORIZED_NOT_STARTED`;
  changing it needs an owner decision record.
- Unchanged and outside P06: the storage inventory timeout and Resolution
  Center latency.


## Phase 9 — managed release verification (17 November 2026)

The one-time [launchd cutover](../../evidence/release-agent-installation-2026-11-17.json)
superseded the proposal above. [PR #297](https://github.com/sir-radar/match-forge/pull/297)
owns [automated release and recovery](../../operations/rollback-policy.md#automated-releases).
A merge to main authorizes the unattended release. This follow-up uses the
same agent, and its verifier requires both the commit and release ID from
each service before accepting the baseline, a new release, or a rollback.

- **Operating provenance.** The initial audit found one listener per service,
  independent launchd jobs with KeepAlive, and no operating development
  watcher. The API, web and agent ledger agreed on commit 7031bfe6 and release
  r20261117T143145-7031bfe6 with migration 202611200200. The ledger recorded
  CI, prepare, assess, deploy and verify for that commit without an operator
  command. Expected process replacements are recorded in the agent ledger;
  no operating service was deliberately stopped to test recovery.
- **Operating reads.** Health and readiness returned 200. Release Admin
  returned 403 without the trusted local Origin and 200 with it; the release
  event stream emitted a release event. Data Sync, Market Readiness and Live
  Sync completed server rendering in 0.94 s, 0.10 s and 0.71 s respectively
  on the sampled reads. The API returned two 10-row pages of successful sync
  runs with no overlap. Market Readiness returned 25 of 1,660 competitions
  unfiltered and 25 of 115 matching “Premier”. The standings API returned
  20 rows as PROVIDER_TABLE / PROVIDER_REPORTED for a football-data.org
  competition and 9 as CALCULATED_FROM_RESULTS /
  DEFAULT_POINTS_UNVERIFIED_RULES for a calculated competition. The
  settlement preview for 16 November returned 200 with 1,740 selections; it
  did not run settlement.
- **Recovery evidence.** The retained post-deployment logical dump still
  matches its SHA-256. All 169 table names and the sorted data census match
  the recorded restore, excluding each query's capture timestamp. The
  recorded restore log is empty. This is post-deployment logical recovery
  evidence; the missed pre-release check remains part of the incident.
  Operating archive mode and PITR were off at the audit. The agent's encrypted
  internal SSD backup repository, its NTC copy and the governed recovery point
  have the separate scopes described in the rollback policy.
- **Cache and cost.** One operating sample returned sync runs in 0.12 s while
  serving stale coverage during refresh. The process reported 11 hits,
  6 stale responses, 7 computations averaging 7.1 s, no computation errors,
  and one Redis error. Redis was reachable, using about 1.6 MB of 128 MiB with
  volatile-lru and zero evictions. Neither this snapshot nor the disposable
  restore reproduces the conditions of the earlier 41 s operating
  computation. The same SQL took 4.1 s and 6.7 s on the disposable restore
  (916,723 history decisions, 359,921 eligible rows). The latest-decision
  scan dominated; projecting only the two columns used later cut temporary
  writes from 7,765 to 3,412 blocks but took 6.2 s and 16.9 s. No query change
  is justified by those timings.

### Observation and acceptance

Read-only sampling began at 15:04 UTC on 17 November. It records the running
SHA and ID, launchd PIDs, readiness, sample HTTP status and latency, cache
counters, provider runs and Data Sync SSR in the task worktree's
.local/logs/p06-observation.jsonl. Correlate samples with the operating
agent ledger and service logs. Sampled requests do not establish a system-wide
HTTP error rate, and a host sleep or stopped collector can leave gaps.

For closure, retain 24 hours of comparable observations. Verify matching
provenance around each planned replacement, investigate unplanned restarts,
readiness failures, 5xx responses or sync-runs timeouts, and verify enabled
providers continue at their configured cadence. Check coverage is available
within one minute when recalculation is required, that cache compute errors
and evictions do not increase on a healthy interval, and that Redis stays
within 128 MiB. Record recoverable failures and their duration separately.
Compare latency by release and cache state before attributing a regression.
A release that changes a measured behavior starts a new baseline for that
behavior. Normal merges continue to release during observation.

**Disposition: partially verified.** The 24-hour window and acceptance
decision are pending. Submit the completed observation and remaining recovery
limits to the owner for a status decision under [ADR 0004](../../adr/0004-project-status-v2-owner-decisions.md).
The audit does not change the tracked P06-01 authorization or enable later
work. Storage inventory timeouts and Resolution Center latency remain separate.

The legacy P06 worktrees were already
[archived or removed](../../operations/storage-cleanup-2026-11-17.md).
The 12 GB football_p06_restore still exists in the matchforge-p06-wt
PostgreSQL volume; this audit used it for a read-only query plan and did not
remove it. Retain the logical dump, restore evidence and Gate A–D point.
Verify active consumers and obtain a separate cleanup decision before
removing the legacy database or its Compose volumes.
