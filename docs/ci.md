# Continuous integration

The [CI workflow](../.github/workflows/ci.yml) runs on pull requests, pushes to
`main`, and weekly. Only newer revisions of the same PR supersede a run. The
classifier checks documentation, shell syntax where applicable, migration
release safety, and the operation declaration. The comparison is between the
two exact Git trees: the merge preview and its first parent for PRs, and the
event's previous and current commits for pushes.

| Changed input | Direct and downstream consumers | Required jobs |
| --- | --- | --- |
| Prose, documentation JSON unreferenced in both revisions, new valid `NONE` release declaration | Documentation and release declaration validators | Baseline checks |
| `AGENTS.md`, delivery controller, reconciler signal, review schema, review tests, narrowly scoped local task ignore rules | Local delivery service, review validation, Follow-Up Gate | CI and delivery policy |
| CI performance report and workflow, selector regression tests | Actions reporting and CI policy | CI and delivery policy |
| Required workflow, aggregate, unclassified or pinned action change | CI policy and potentially every consumer | Full CI including workflow lint and gate tests |
| Python unit tests, normalization, reports, approved research and local scripts | Python package, unit tests and coverage | Python without the long numerical regressions |
| Isolated numerical modules and tests | Dixon–Coles and market model regressions | Python including numerical regressions |
| Forecast, dataset and temporal code | Worker, stored state, API and browser | Python including numerical, Go build, storage and live/browser checks |
| Other Python runtime code | Workers and persisted state consumed by Go and the web | Python, Go build, storage and live/browser checks |
| Go HTTP limits | Local HTTP server, readiness and serving contracts | Go and isolated PostgreSQL/Redis serving smoke and tests |
| Go tooling and independent tests | Go linters and unit tests, with DB checks for tests outside the HTTP-limit scope | Go, plus storage where applicable |
| Shared Go API | Go serving/storage, downstream web API and live browser | Go, storage and frontend/browser/live |
| Rust workspace | Cargo, Clippy and deterministic simulation | Rust |
| Frontend unit and lint tooling | TypeScript, lint, unit test and production build | Frontend |
| Next.js pages, components, styles and standalone browser specs | Next build and public/admin UI | Frontend and standalone Chromium, WebKit and accessibility |
| Frontend live contracts, live browser specs, dependency and runtime configuration | Next build, browser scenarios and real Go API | Frontend, standalone browser, Go build and live integration |
| Existing identity, feature or live integration test file | Stable manifest owner in both revisions | Delivery policy and the owning profile with its prerequisites |
| Release-agent decision modules | Preflight classification, isolated recovery, real backup/restore | Python, Go build and release/recovery |
| Migrations, backup, destructive/storage operations, deploy entrypoints, shared contracts or lockfile uncertainty | Release agent, database, workers, integration and deployed runtime | Full CI |
| Makefile | Changed targets and their static dependents in both revisions | Owner union for known leaf targets. Global, operational, aggregate changes or uncertain parses run full CI |
| Unknown paths, unavailable comparisons, non-prose deletions, renames or type changes | Unproven dependencies | Full CI |

The [classifier](../.github/scripts/classify-changes.sh) unions the scopes of
mixed changes. It traces script consumers from Go, Python application source,
the web, Compose, infrastructure and integration tests through references in
both Git revisions. Entry points with constructed names, unregistered scripts,
shared contracts, project status and decision/evaluation inputs are
conservative. Extend the classifier and its fixtures before making a narrow
route depend on a new dynamically constructed path.

The classification summary records each changed path, its owner and the
selected jobs, plus the policy version and compared SHAs. To reproduce a plan,
check out the run's tested Git object and run:

```sh
bash .github/scripts/classify-changes.sh BASE_SHA pr --explain
```

A push with exactly one two-parent merge whose first parent matches the event's
`before` may use the same path selection. The jobs run again on the **actual
merge SHA**, with a fresh `Deterministic checks` result. The branch's strict
up-to-date rule and merge previews provide pre-merge evidence. PR success is
never transferred to a different commit. Missing comparisons, a push that
doesn't match the expected merge shape, CI gate changes, and release/recovery
changes require full CI. If the comparison cannot be read, the migration gate
also blocks the push from authorizing a release. The release agent reads only the latest
completed push run for the exact merge SHA. The weekly full run also exercises
PITR, retention and archive failure in networkless disposable PostgreSQL.
Its result is named `Scheduled verification`.

## Autonomous PR delivery

The [local delivery service](../scripts/pr_service.py) uses a private GitHub
App installed only on MatchForge. The PEM is owner-only under
`.local/pr-delivery/`, outside Git and GitHub Actions. The service mints
short-lived, repository-scoped tokens separately for reading, publishing checks,
writing Issues, and branch mutation. The [GitHub signal workflow](../.github/workflows/pr-delivery-events.yml)
runs without checkout, secrets or token privileges. The service polls for
signals and reconciles periodically if events are delayed.

The main ruleset requires strict `Deterministic checks` from GitHub Actions and
`MatchForge Follow-Up Gate` from the App. A separate update rule allows the App
to update main only through a PR. The protection ruleset has no bypass actors.
Merge commits preserve the existing release agent's provenance. The controller
uses a conditional merge API call after re-reading the current head, base,
required checks, active policy and mutable evidence. GitHub enforces branch
protection again. The controller cancels native auto-merge requests because
those requests cannot re-check mutable Issue and approval evidence at merge
time. Ordinary CI and the release agent continue using their existing checks.

A serialized cycle attempts at most one merge or stale-branch update. It gives
priority to ready, current PRs and waits for in-flight integration CI. An
upstream-only merge preserves an assessment only when its first-parent
history and exact before/after blob IDs and file modes match. An overlap,
direct implementation commit or changed patch needs a new assessment.
Conflicts remain visible in the gate with affected paths and recovery steps.

Every follow-up keeps a stable obligation fingerprint and PR/head sources.
The App retains Issue and notification records across retries. Critical records
include an implementation prompt and mention the owner once per escalation.
`BEFORE_MERGE` and `BEFORE_DEPLOYMENT` block merge until verified completion.
The release path supplies no general-purpose pre-deployment Issue gate.
Non-blocking and after-deployment Issues remain open until evidence is
published. The service reads operation milestones from the existing release
agent state and checks the source PR and exact merge. Completed registered
operations can close their bound Issue. Failed or blocked operations create or
update an Issue. The service never executes an operation from an Issue.

### Install and verify

Register a private App for this repository with Actions read and Checks,
Contents, Issues and Pull requests write. Save the key as `app.pem` and
`{"id":123,"slug":"app-slug"}` as `app.json` under the local state directory.
Both files require owner-only permissions. Install a public key for independent
owner decisions as `owner-approval.pub` in that directory. The owner keeps its
private signing capability separate from the agent's normal GitHub credential.
An absent key blocks high-risk decisions.

After the code is merged to main, run the following from a task worktree with
the repository's locked Python environment. `delivery_state`, `release_state`
and `trusted_python` are absolute paths to the delivery state directory,
release-agent `state.json` and a persistent Python executable with the locked
dependencies installed.

```sh
uv run --locked python -m scripts.pr_settings --state "$delivery_state"
uv run --locked python -m scripts.install_pr_delivery --state "$delivery_state"   --release-state "$release_state" --python "$trusted_python"
```

The installation copies code from the exact remote main commit into local state
and runs it independently through `launchd`. In shadow mode, exercise missing
and invalid assessments and read back a successful check from the App on a
real reviewed head. When the success is verified, activate and read back the
repository settings and rulesets:

```sh
uv run --locked python -m scripts.pr_settings --state "$delivery_state"   --activate-after-shadow "$verified_head"
```

High-risk work needs a detached SSH signature over the exact PR, head and
base. Generate the message with the following command. Have the owner sign
the resulting file with `ssh-keygen -Y sign -n matchforge-delivery -f "$owner_key"`.
Publish a PR comment with `<!-- matchforge-owner-decision:v1 -->` on its first
line followed immediately by the armored signature.

```sh
printf 'matchforge-delivery/v1\nsir-radar/match-forge\napprove\n%s\n%s\n%s\n'   "$pr_number" "$head_sha" "$main_sha" > "$decision_file"
```

To attest Issue completion, use the same signature namespace and sign the four
payload lines after the initial version and repository lines. The remaining
lines are `complete`, Issue number, obligation fingerprint and HTTPS evidence
URL, each terminated by a newline. Publish a comment as the owner with
`<!-- matchforge-completion:v1 -->`, the URL, and the armored signature.
Evidence can include a verified release or operation record.

### Pause and recover

Create `pause` in the delivery state directory for a global stop. Apply the
`matchforge:pause` label to a PR for a per-PR stop. The service continues
recording evidence and cancels any armed native request. For an emergency
during a request already in flight, disable repository auto-merge and inspect
GitHub's final state before resuming. The file `settings-before.json` holds the
original repository settings and rulesets for comparison. To recover a partial
activation, keep the pause file and rerun activation after reconciling the
settings snapshot with current GitHub state. Never restore always-bypass entries
or remove required checks as a recovery shortcut. Resume by removing the pause
file after rules and credentials read back correctly. Reinstall trusted code
from the current main commit when updating the controller itself.

Both browser paths use the same digest-pinned Playwright image. Update both
image references when changing the version locked in `web/pnpm-lock.yaml`.
The standalone browser job runs Chromium and WebKit inside the image. The live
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

The aggregate independently recalculates the selection from the event and
checkout. It requires an exact match to the classifier outputs and the
declared workflow dependencies. Every selected job must finish successfully.
The gate rejects missing results, unexpected execution and unexpected skips.
The Python branch coverage floor is 67%. In full runs, the ordinary and
numerical suites run concurrently and both must succeed before coverage is
combined. The numerical suite keeps all existing fits and property tests.

[The integration test manifest](../scripts/storage-integration-tests.txt)
assigns every Python integration file once.

| Profile | Coverage |
| --- | --- |
| Core (`critical` and `feature`) | Migration behavior, canonical storage and database invariants, ingestion and service-state fixtures, storage/Redis Go tests, isolated API smoke and Go serving |
| Identity and history (`identity`) | Identity, reconciliation, historical acquisition and qualifications |
| Release and recovery (`recovery`) | PostgreSQL and Restic backups/restores, release preflight, retention and destructive storage operations |
| Live (`live`) | Real-API Chromium and PostgreSQL-backed browser/contract tests |

Each runner owns its Compose project and a token-verified disposable database.
The Python integration runner replays migrations twice. Test groups using
shared tables remain serial within each runner. Form-policy tests migrate one
empty disposable template and use a separate clone per test. The isolation
guard verifies ownership before cloning. The release/recovery job
installs checksum-pinned Restic and runs the existing real release rehearsal
in addition to the recovery manifest. They cover different entrypoints:
release-agent continuation and artifact verification versus storage recovery
and lifecycle invariants. `make integration` still covers all manifest groups.
Use the dedicated disposable environment described in
[Testing](testing.md).

Frontend compile/type/lint/unit/build runs on the hosted runner. The
standalone Chromium/WebKit and live Chromium jobs consume the same
revision-bound Next build in parallel with one another. Standalone tests
still run accessibility checks. Both browser paths use the same digest-pinned
Playwright image. Go packages tests' binaries and Goose only when an
integration job needs them. Go cache fallback keys include lockfile and
toolchain inputs. Caches and same-run artifacts provide build inputs, never
test results. Advisory artifacts are retained for seven days.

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

## Issue #378 baseline

The 30 most recent completed CI runs in the November 20 audit included 18
successes, seven failures and five cancellations. Nine successful main runs
had a median wall time of 912s and median runner time of 1,749s. The two
successful documentation PR runs finished in 30s and 34s. Successful storage
jobs across the sample had a median of 782s and p95 of 1,142s. Python was
272s/633s, frontend with standalone browsers was 297s/520s, Go was 73.5s/195s,
and Rust was 26s/62s. The median longest runner queue for main was 3s.
Storage, rather than runner allocation, was the critical path in the
successful full runs.

[PR #377](https://github.com/sir-radar/match-forge/actions/runs/44686829034)
took 1,287s wall and 2,481 runner-seconds with the old full selection.
[Another main sample](https://github.com/sir-radar/match-forge/actions/runs/44686019810)
shows 1,082s in storage alone. These examples are individual observations.

To compare observed hosted runs with the same path ownership and cache
conditions, use the individual run table:

```sh
python3 scripts/ci_performance.py --repo sir-radar/match-forge \
  --baseline-run BASELINE_RUN_ID --candidate-run CANDIDATE_RUN_ID
```

The release-agent ledger can optionally supply verified merge-to-healthy
timestamps with `--release-state /path/to/state.json`. The report reads the
file and does not contact the database. It uses the verified service time,
including releases delivered together. GitHub runner timestamps alone cannot
measure local deployment.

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
