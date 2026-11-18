# Continuous integration

The [CI workflow](../.github/workflows/ci.yml) runs on pull requests, pushes to
`main`, and weekly. Only newer revisions of the same pull request supersede a
run. Every run checks documentation hygiene. Pull requests and pushes also
check diff whitespace when GitHub supplies the comparison commit.
Pull request routing and migration safety compare the checked-out merge preview
with its first parent. Push checks use the previous `main` commit.

| PR change | Required checks |
| --- | --- |
| Prose or unreferenced documentation JSON | Documentation and diff only |
| Python unit tests, normalization, or report formatting | Python format, lint, types, project status, package, dependency audit, and branch coverage |
| Pure Dixon–Coles code or either numerical test module | Python checks including the full numerical tests |
| Other Python source | Python, the Go integration build, storage, and live browser checks. Changes to forecasting, the product forecast module (`product/domain.py`), datasets, and temporal code also run the full numerical tests. |
| Go HTTP limits | Go format, lint, unit tests, build, database-backed serving tests, and API smoke checks |
| Go linter configuration | Go checks |
| Other Go tests | Go and storage checks |
| Other Go API source or Go dependencies | Go, storage, and frontend checks including live browser scenarios |
| Rust source or workspace/toolchain files | Rust format, Clippy, tests, and build |
| Next.js pages, components, styles, and ordinary frontend tests | Frontend lint, types, dependency audit, unit tests, build, standalone Chromium and WebKit, and accessibility checks |
| Frontend API adapters, live-browser fixtures, dependency files, and runtime configuration | Frontend checks, the Go integration build, and live Chromium scenarios |
| Release-agent decision modules (`release_agent`, `release_preflight`, `release_risk`, `release_sql`) | Python checks, the Go integration build, and storage integration including the release preflight tests |
| Research, evaluation and audit scripts, and local developer or reporting tools | Python checks |
| Makefile recipes of language-scoped targets | That component's checks; `build-go` adds storage and live checks |
| Migrations, shared contracts/data, storage/backup/recovery code, deployment entrypoints and release environment, CI/build infrastructure, other Makefile changes, Python dependency changes, integration harness, uncertain paths or missing comparison commit | Full cross-component verification |

The [classifier](../.github/scripts/classify-changes.sh) takes the union for
multi-component diffs. It checks both sides of renames and deletions.
Versioned schemas, project status, decisions discovered by glob, contract and
evaluation inputs, and documentation JSON referenced from either revision
trigger full CI. When a tool constructs an input filename, register the path
pattern in the classifier. Unknown paths run full CI.

Scripts are classified by who calls them. A script reached from Go, the web
app, deployment configuration or integration tests, directly or through other
scripts, keeps at least the Python, Go and storage checks; the regression
tests fail if a script in that set is classified more narrowly. Backup,
recovery, deployment entrypoints (`prepare_release.sh`, `start_release.sh`,
`release_service.sh`, `run_release_agent.sh`), the release environment and
schema guard, toolchain and harness scripts, and any script not listed run
full CI. [The Makefile classifier](../.github/scripts/classify_makefile.py)
compares the changed targets of both revisions. Global variables, directives,
aggregate and operational targets, new or unknown targets, and an added or
removed Makefile run full CI, as does any failure of the helper itself.
Release safety checks run in the classifier job on every pull request
regardless of the selected plan.

Every push to `main`, including a docs-only push, runs every release check.
The release agent waits for `Deterministic checks` on the merged commit. It
requires success; an absent, failed, or cancelled check cannot authorize a
release. Merging remains the only deployment authorization. The weekly run
also exercises PITR, retention, interrupted expiration, and archive failure
in a networkless PostgreSQL/pgBackRest container without host mounts. Its
aggregate check is named `Scheduled verification` so it cannot satisfy the
release gate on the same SHA.

Both browser paths use the same digest-pinned Playwright image. Update both
image references when changing the version locked in `web/pnpm-lock.yaml`.
The standalone job runs Chromium and WebKit inside the image. The live
integration shard runs its database and Next.js test servers on the runner
and connects to the image's Chromium through a loopback-only Playwright
server. The live job reuses the locked package install and pnpm store cache.
It bounds and retries the image pull, checks server startup, and fails if
either step cannot finish. Browser test failures still fail their job.

Before this change, the live shard installed Ubuntu packages on each run.
[PR #323](https://github.com/sir-radar/match-forge/pull/323) recorded three
mirror timeouts in the older standalone job. In [run 44197783399](https://github.com/sir-radar/match-forge/actions/runs/44197783399),
the failed apt step took 15m 12s, and the passing retry took 50 s. The live jobs in main runs
[44214552965](https://github.com/sir-radar/match-forge/actions/runs/44214552965)
and [44214588113](https://github.com/sir-radar/match-forge/actions/runs/44214588113)
spent 216 s and 30 s installing those packages, plus 3 s each downloading
Chromium. The standalone image initialized in 20 s and 30 s in those runs.
Track the live job's `Start pinned Playwright browser server` step and total
live job time across repeated runs. Registry availability and cold image pulls
remain part of the startup cost.

The aggregate lists planned and observed results and why the plan was selected.
Every selected job must succeed. Missing results, unexpected jobs, and invalid
full plans fail the check. The coverage floor stays at 67%. The fast Python
suite includes the fixed censored-grid cases and deterministic model
regressions. For full Python runs, the ordinary and numerical suites run
concurrently on one runner and must both pass before their coverage is combined.
The numerical suite retains three real fits and all 60 Hypothesis examples.
Use `make test-coverage` to run both locally or set
`PYTEST_ADDOPTS='-m "not numerical"'` to run the fast suite.

[The integration test list](../scripts/storage-integration-tests.txt) assigns
each Python file exactly once. One storage runner executes the storage files,
including recovery, backup, and stress tests. It retains the Go database and
Redis checks and starts the API against a fresh disposable database for its
smoke test. The live job uses a separate stack and runs the eight files
that launch Chromium against a real API. Both jobs replay migrations twice to
verify idempotence and remove their own Compose volumes. The focused Go serving
job uses the existing API smoke harness with its own database and runs the
database-backed Go serving tests. When storage is selected, it already covers
that serving group and the smoke check.

Standalone Chromium and WebKit run where the frontend was built and reuse its
installed dependencies. The job uses the official Playwright Linux image
with a pinned digest so it can run both engines with their system dependencies
preinstalled. Update the image version and digest when the lockfile's
Playwright version changes. The frontend archives its build when the live job needs
it. Go similarly packages the binaries and Goose only for integration consumers.
Artifacts are scoped to the workflow run. Dependency advisory artifacts for
Python and the frontend are retained for seven days. Lock-keyed uv, Go, Rust,
and pnpm caches remain in use. For local verification, run
`make check integration web-e2e` with a disposable Compose stack.

The authoritative `make sprint2-evaluate` remains separate. CI does not change
the retained Sprint 2 `FAIL` or authorize Phase 3.

## November 2026 baseline

GitHub Actions job and step timestamps were reviewed for the newest 52 CI runs
through the #194 merge plus a Nov 3 main control. The snapshot contained 39
successful runs (four prose-only), ten cancellations, three failures, and one
still running. The 35 successful full runs below use the latest attempt.
Wall time is attempt start to last job completion. Queue is the longest
single job's creation-to-start interval per run; it does not include time
waiting for upstream jobs. p95 uses nearest rank; samples below ten show
median only.

| Successful full runs | Count | Wall median / p95 | Longest queue median / p95 |
| --- | ---: | ---: | ---: |
| All | 35 | 17m 16s / 29m 58s | 2s / 5m 03s |
| Pull requests | 26 | 17m 45s / 27m 23s | 2s / 5m 03s |
| Main | 9 | 17m 16s / — | 3s / — |
| Through Nov 10 | 18 | 16m 41s / 30m 06s | 2.5s / 3s |
| Nov 11–12 | 17 | 18m 45s / 27m 23s | 2s / 5m 04s |

1. **Serial tests dominated normal runs.** The combined Make step had a
   median of 15m 08s and p95 of 20m 29s. [PR #194](https://github.com/sir-radar/match-forge/actions/runs/43143806552)
   took 23m 11s: Python unit tests took 6m 52s, storage/API integration about
   10m 26s, and standalone browser tests about 1m 30s. Both fresh schema
   migrations finished in a few seconds. The additional storage CLI build
   in `6d8c74db` was inside the build interval; there is no isolated timing
   attributing the slowdown to that build or to the four additional Python unit
   tests versus [PR #193 main](https://github.com/sir-radar/match-forge/actions/runs/43106540085).
   Its 2,231 tests took 4m 20s, versus 2,235 tests in 6m 52s on #194.
   The [Nov 3 main control](https://github.com/sir-radar/match-forge/actions/runs/41658007260)
   ran 1,768 Python tests in 3m 38s. Nov 11's `84f9cc29` added branch coverage
   measurement and an advisory audit (1s median). Suite growth and coverage
   change are confounded; the logs cannot isolate their costs.
2. **Ubuntu packages caused the extreme tail.** Playwright setup was 48s
   median and 12m 36s p95. On Nov 10, [main](https://github.com/sir-radar/match-forge/actions/runs/42765754566)
   and [PR #183](https://github.com/sir-radar/match-forge/actions/runs/42797856865)
   spent 12m 40s and 12m 04s fetching 114 MB of Ubuntu packages. Three Nov 11
   attempts ([1](https://github.com/sir-radar/match-forge/actions/runs/43036462193),
   [2](https://github.com/sir-radar/match-forge/actions/runs/43037835303),
   [3](https://github.com/sir-radar/match-forge/actions/runs/43054672426/attempts/1))
   hit the 45-minute job limit after DNS failures for `azure.archive.ubuntu.com`.
   GitHub reported cancellation; none reached the browser downloads or tests.
   The third run passed [on retry](https://github.com/sir-radar/match-forge/actions/runs/43054672426/attempts/2)
   in 21m 16s after a 45m 55s first attempt and a roughly 20-minute gap.
3. **Runner allocation occasionally added five minutes.** The two PRs
   created around 21:19 UTC Nov 11 waited 303–304 seconds for the check runner
   ([#193](https://github.com/sir-radar/match-forge/actions/runs/43101992619),
   [P02](https://github.com/sir-radar/match-forge/actions/runs/43102010799)).
   This delay was outside the check. Runner capacity and host utilization
   during those waits were not observable from GitHub job data.
4. **Other setup was small.** Checkout was 2s median, Go/Rust cache restores
   2s/3s, uv sync 5s, pnpm install 2s, advisory upload 1s, and Compose teardown
   under 1s. In #194, Go used a lock-compatible restore, and Rust, pnpm,
   Python, and Go tools restored caches. The Go cache upload took 4s.
   The API shows about 59–63 MiB per recent Go save, 82 MiB for Rust and
   131 MiB for pnpm. The slow Nov 10 runs also restored these caches.
   There is no comparable all-cold pre-change sample. A cancelled run's
   cache miss is not a cold end-to-end benchmark.

The expected wall-time savings are the Python unit time overlapped with the
integration job, minus a second checkout, Python environment restore/sync
and final check. Extra runner time is the duplicate Python setup and final
check; runner size and paid infrastructure do not change. The historical
median includes many runs well below #194, so a 30% reduction across that
whole cohort is not implied by the #194 estimate.

## Hosted comparison

The [starting main commit](https://github.com/sir-radar/match-forge/actions/runs/43146651604)
and [first #195 run](https://github.com/sir-radar/match-forge/actions/runs/43149075566)
used Ubuntu 24.04 image 20261101.360.1, the same application and lockfiles,
and the same test commands. Both passed. The starting main run was still
in progress at the baseline snapshot and later finished in 22m 08s.

| Metric | Starting main | First #195 run |
| --- | ---: | ---: |
| Workflow wall time | 22m 08s | 10m 53s |
| Longest job queue | 2s | 2s |
| Main job dependency setup and audits, excluding Playwright and upload | 42s | 38s |
| Separate Python setup | — | 7s |
| Python unit test time from pytest | 6m 56s | 3m 08s |
| Database integration and live browser checks | 10m 06s | 7m 19s |
| Playwright setup (system packages and binaries) | 39s | 36s |
| Standalone browser checks | 1m 46s | 58s |
| Build validation | Bundled | 19s |
| Total job execution | 22m 03s | 14m 10s |

The first result was 50.8% below the starting main run and 53.1% below the
#194 PR run. The split removes serial waiting on the Python suite. The
same tests also ran faster on the candidate runners; that difference is
not credited to the split. Both runs reported 2,235 Python tests at 68%
branch coverage and 50 standalone browser tests with the same 26 skips.
The new timings show that storage and serving integration are still the
longest job. Its slowest tests exercise query cancellation, identity
qualification at scale, and a full recovery into an isolated database.

## Monitor and investigate

The separate [CI performance workflow](../.github/workflows/ci-performance.yml)
runs weekly or on demand, with read-only access. It does not run on the PR
critical path. Read its job summary or run
`python3 scripts/ci_performance.py --repo OWNER/REPO` with an authenticated
GitHub CLI (Python 3.11+). Pass `--event pull_request`, `--event push`, or
`--event schedule` to inspect one event. The report groups legacy full runs,
component plans, and full-verification reasons separately. It includes
per-step and per-job times, queue, runner time, skipped and failed job counts,
rerun costs, and cache outcomes. Go project cache results distinguish exact
matches, fallback restores and misses; Rust reports exact matches. Check
original job logs for individual test durations and installation details.

The advisory median/p95 targets are 3m/5m for component PRs and 15m/19m for
full CI. Warnings need five samples for a median and ten for a p95. Workflow
time and queue metrics use first-attempt successes; totals also track the
runner cost of cancelled, failed and retried attempts.

Immediately before component selection, the 24 latest completed runs per
event yielded these first-attempt successes with full checks. The report
sample was taken on November 17, 2026.

| Event | Samples | Wall p50 / p95 | Runner time p50 / p95 | Longest queue p50 / p95 |
| --- | ---: | ---: | ---: | ---: |
| PR | 15 | 801s / 983s | 1664s / 2021s | 3s / 194s |
| Main | 17 | 832s / 1168s | 1605s / 1949s | 3s / 385s |

[One warm PR run](https://github.com/sir-radar/match-forge/actions/runs/44139747767)
spent 100s on the fitting test and 40s on the censored-grid property test.
Storage integration was 585s at the PR median, including a 551s integration
step. uv and pnpm setup in the build job took 9s and 11s respectively; the
pinned Go tools cache hit on all 17 successful PR runs that restored it.
The initial two-runner storage experiment used median per-file sums of reported test durations of at
least one second from [that PR run](https://github.com/sir-radar/match-forge/actions/runs/44139747767)
and two main runs ([#316](https://github.com/sir-radar/match-forge/actions/runs/44135576164),
[#315](https://github.com/sir-radar/match-forge/actions/runs/44124975409)).
Including the observed Go/API stage on Storage A, measured work was 127.5s
and 127.3s respectively, with 356 test functions assigned to each. These sums
omit shorter tests and runner/setup overhead. Compare hosted workflow and
runner times to the baseline table when enough comparable runs accumulate.

To investigate a warning, compare the same event, job, test scope and cache
state on the same runner class. Check `created_at` against `started_at`
before blaming test code. In a slow job, check restore/install, build, pytest
durations, Playwright setup/test logs, migration lines and teardown in order.
A cancellation near the job deadline needs its logs checked for timeout;
GitHub's cancellation count alone does not identify the cause. Compare
before/after wall time and total runner time across multiple attempts before
changing budgets, cache policy or runner size.
