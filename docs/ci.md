# Continuous integration

The [CI workflow](../.github/workflows/ci.yml) runs on pull requests, pushes to
`main`, and nightly. Only newer revisions of the same PR supersede a run. The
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
| Python unit tests, normalization, reports, approved research and local scripts | Python package, unit tests and coverage | Python without the long numerical regressions; on a PR, unit tests and scripts run only their dependent tests |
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
| Existing integration test file with one stable manifest group, or a new one registered in exactly one group | Its shard (`critical`/`feature` core, `identity`, `recovery`, `live`) | Delivery policy and that shard with its prerequisites |
| Integration manifest rows only (`group tests/integration/test_*.py`) | The shards that gain or lose a test | Delivery policy and those shards |
| Migration whose only change is its `-- matchforge-release:` declaration line | Release agent rules, rechecked by release safety | CI and delivery policy |
| Release-agent decision modules | Preflight classification, isolated recovery, real backup/restore | Python (dependent tests on a PR), Go build and release/recovery |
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

On a pull request the `python_tests` output narrows the Python unit suite when
every Python owner is a top-level script or unit test module. The selected tests
are those that import, run or name the changed module, transitively through
`scripts/` and the unit test trees, plus repository-wide tests (tracked-file and
boundary checks). Anything else in the Python scope, a non-PR run or an
unparseable path selects `all`, which also enforces coverage. Formatting, lint,
types and the build always cover the whole tree.

### Focused integration verification

Focused verification is the default of `make local-ci` for every pull request
(standalone, child, mother and their synchronization PRs; policy 5 of
`scripts/ci_selection.py`). Each shard gets its own test list in the
`integration_focus` output, so a change without a known test set widens only the
shards it selects (`integration_tests` keeps the single list for hosted CI). The
Python unit suite narrows the same way (`python_tests`).

How a change selects tests:

- **Python source** (`python/football/src`): integration and unit test files that
  reach it through imports (absolute, relative, package ancestors), dotted module
  names in text (`python -m football.x`), the `football` console script, scripts
  and test helpers, plus the repository-wide unit tests. A module the Go API
  spawns reaches every test that starts the API. Storage modules also run the
  recovery shard and the Go database suites.
- **Tests**: a changed or newly registered test selects itself and its importers;
  an integration helper selects the tests that import it.
- **Go**: Go checks, the core shard's Go database suites (`GO_DATABASE_TESTS=1`,
  `scripts/storage-integration.sh` and `scripts/integration.sh`), the integration
  tests that start the Go API and the web clients. Go storage, backup and release
  code also runs the recovery shard in full.
- **New migrations**: every running shard applies all migrations; the core shard
  runs with the Go database suites; tests and code that name an object the
  migration's schema statements create, alter, drop or grant (not its data
  statements or function bodies), catalog-wide tests and unit tests that read
  migration files. Release-safety checks the SQL. Too many readers selects every
  storage shard in full.
- **Scripts**: a script the runtime reaches (not a comment mention) is treated as
  each runtime file that runs it, plus its importers' unit tests. Other Python
  operations scripts run their unit tests and the recovery shard in full.
- **Data and contracts** (`config/`, `data/`, `docs/project-status.json`,
  schemas, release registries, other files): whatever names the file, or its
  directory without naming another entry of it, is classified as changed. Unread
  inputs run the repository-wide unit tests.
- **Release declarations**: `NONE` selects nothing; any other runs the release
  tooling's unit tests. `release-safety` always validates them.

Comprehensive CI remains for genuinely system-wide or unbounded changes: the
Makefile's shared rules, the integration harness (`conftest.py`,
`isolation_site/`, `scripts/storage-integration.sh`), shell and SQL tools under
`scripts/`, `.github` actions, `compose*.yaml`, `infrastructure/` outside
migrations and release registries, `pyproject.toml` and `uv.lock`, deleted or
retyped inputs, inputs with more than 60 readers, an unavailable comparison, and
main and scheduled runs. Local CI logs the plan before any job starts: selected
jobs, each shard's test count and every full-scope reason (`path: owner -> scope`),
also written to the run's `.plan.txt` and recorded in its evidence.

Signed local CI evidence records each shard's list; a shard result is reused only
for a later run whose list it covers, and an unexecuted test is never reported as
passed. When `main` advances, the run classifies the change from the earlier
merge tree: a job it does not select is reused whole, and a Python or shard job
it selects reruns only the earlier-verified tests the change can affect (recorded
as `partial` in the evidence).

#### PR-delta verification

Run `make local-ci` with no arguments from the PR's worktree. It merges
`origin/main` into the branch when the branch lacks it, renumbers the branch's
own migrations after main's newest when another PR merged a later version first
(`make migration-reorder`: files, their `test_migration_<version>.py` and every
reference in changed files and `scripts/storage-integration-tests.txt`, in one
commit; a merge conflict stops it for the author), then verifies `origin/main`
against `HEAD`. `BASE` and `HEAD` still verify explicit commits.

- **`main` moves:** a run is never cancelled or restarted because main's SHA
  changed. The next run reuses every signed job whose inputs are unchanged and
  reruns only the jobs and tests the new main commits can affect, plus
  `release-safety` and the migration checks on the integrated tree.
- **Interrupted runs:** after every job the runner rewrites a signed `running`
  checkpoint. A rerun of the same base and merge tree adopts its successful and
  reused jobs and runs only the rest.
- **Earlier evidence:** candidates rank by same merge tree, same head, a head
  this one descends from (an earlier push, or a merged child PR's head for its
  mother PR), then same base. A mother PR therefore reuses its children's
  verified jobs and tests only what their combination changes.
- **Stale or missing evidence never passes:** `make agent-ready` and
  `make agent-merge` accept only a finished run signed for the exact current
  base merged with the head, in which every planned job succeeded, was reused
  or failed as a pre-existing baseline failure. A `running`, `error`, unplanned
  or targeted (`JOBS=`) record blocks, as does a missing job.

The comprehensive regression runs overnight instead of on every pull request, and
can also be run explicitly with `make local-ci-full` (no change-based exclusions,
no cross-run reuse, checkpointed continuation of an interrupted run of the same
tree, and low heavy-job priority so routine PR verification is never blocked).
While local CI is the CI (`ZERO_SPEND_CI_WINDOW`), the delivery service starts
`pr_local_ci nightly` for the current `main` once per main commit, between 01:00
and 05:59 host time and only while no pull request verification is running. It
is main's signed full baseline (every job, every integration test), so it also
serves the pre-existing-failure comparison. A failing or erroring run is written
to `nightly-regression.json` in the local CI state, and `make agent-status` and
every agent session start report it until a later main passes; the next agent
remediates it first ([AGENTS.md](../AGENTS.md#pull-request-delivery)). With hosted
CI on, the hosted `Scheduled verification` run plays the same role.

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
completed push run for the exact merge SHA. The nightly full run also exercises
PITR, retention and archive failure in networkless disposable PostgreSQL.
Its result is named `Scheduled verification`.

#### Combined coverage

The owner authorized combined unit and integration coverage on 6 December 2026
(#903). The floor stays at the `fail_under` value in main's `pyproject.toml`
(62%) and now applies to statement and branch coverage measured across the unit
suite and the real-PostgreSQL integration shards together. Unit tests keep
covering pure logic and integration tests cover database code.

`make local-ci` measures every Python test it already runs; it adds no runs.
A host-written pytest plugin ([`scripts/ci_coverage.py`](../scripts/ci_coverage.py))
records arcs per test file. After each `python` and `integration-*` job, the
host stores a content-addressed artifact. The artifact names the Git blob of
each measured source and test file, the coverage version, and the dependency
lock. Integration artifacts also name the migration tree. The signed job record
lists the artifact digests.

A job is reused only when every artifact it names is present and unaltered.

The `coverage` job combines artifacts and counts overlapping coverage once:

- Each test file counts from the newest artifact that ran its current blob. A
  rerun supersedes earlier results, and changed or deleted tests stop counting.
- Execution counts only for source files whose blob is unchanged, so edited or
  deleted code is never credited with stale results.
- An artifact with another coverage version, another dependency lock or, for
  integration, another migration tree is set aside.
- coverage.py computes the total over every source file in the merge tree. A
  file that no evidence measured counts as uncovered.

| Run | Requirement |
| --- | --- |
| Full baseline or nightly regression of main | Evidence from every measured job; total at or above the floor |
| Pull request | Its own and reused evidence, added to the evidence of the newest verified main commit. The total must stay at or above the floor and within 0.1 points of the last full baseline (timing-dependent lines vary between runs). Changed statements must meet the floor. |

A merged pull request leaves main with the tree it verified, so its verdict becomes
the next baseline. A full run is needed only to start the chain or to refresh it
(`make local-ci-full` or the nightly regression).

Missing evidence, a missing baseline or an unreadable artifact fails the job as
`coverage incomplete` or `coverage unverifiable`. The verdict is already relative
to main, so the merge gate blocks on any coverage failure without reproducing it on
the base. It also refuses evidence that ran measured jobs without a `coverage`
verdict, such as a run by an older runner. `make test-coverage` reports unit
coverage without enforcing the floor, because integration tests cover database code.

## Autonomous PR delivery

> Retired on 21 November 2026 (Issues #446, #448, #463). The coding agent merges
> its validated PR in GitHub (owner directive of 28 November 2026) and the
> release agent deploys the merge; see
> [Merging](git-delivery.md#merging) and AGENTS.md
> [Pull request delivery](../AGENTS.md#pull-request-delivery). The sections
> below describe retired tooling as history. They are not instructions: no PR
> needs an owner approval, review refresh, passkey, SSH signature, review
> packet, CI window or running controller.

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

A serialized cycle requests at most one clean branch update or one merge.
Branch freshness runs first for open, same-repository PRs against main,
including drafts. The controller checks exact Git ancestry, GitHub
mergeability, linked worktree activity and branch permissions. It uses
GitHub's update-branch API with the expected head SHA. Missing assessments,
follow-ups, pending CI and pending owner authorization are evaluated at the
merge gate. A global delivery pause or `matchforge:pause` holds updates.
Dirty, locked or unpublished work in the PR's linked checkout holds the update
until it is safe. Use the pause label during an intentional author hold.

`make github-controller-status` shows branch ancestry and review state for
each open PR, including the last head/base, timestamp, author and next action.
`UPDATING` means GitHub accepted or may have received a request. `UPDATED`
means the controller verified that the new head contains main and descends
from the requested head through upstream merges. GitHub errors retry with
backoff, at most three attempts for a given head and base. If exhausted,
inspect GitHub branch access and the service logs before repairing the branch.

`CONFLICT_NEEDS_REPAIR` records a durable handoff to the PR author in controller
status. Fetch current main, resolve the listed paths in the PR worktree,
preserve the intended changes, run focused tests and push normally. A new head
is reconciled automatically.
The controller does not force-push or dispatch coding agents.

### Refresh a PR review

Retired (Issue #463). `make pr-review-refresh` and `make pr-review-status` now
only print the current delivery policy. Revise a PR by pushing new commits and
updating its description with the tests that ran.

### Hosted CI switch

`make github-ci-off` turns off only GitHub-hosted CI: the `Deterministic checks`
requirement and billable job eligibility. Local verification, self-review, the
source-bound App checks, owner authorization for high-risk changes, database
safeguards and release verification stay on. Merges and releases then require
passing CI run locally on the exact code (`ZERO_SPEND_CI_WINDOW`). It was built
for [Issue #393](https://github.com/sir-radar/match-forge/issues/393), when the
Actions allowance ran out, and is reusable for later quota or GitHub outages.

```sh
make github-ci-status            # mode, drift, time left, local CI and launchd health
make github-ci-verify            # same, non-zero exit on drift or a fail-closed error
make github-ci-off UNTIL_UTC=2026-12-01T00:00:00Z REASON="Actions quota exhausted"
make github-ci-off HOURS=24 REASON="GitHub Actions quota unavailable" SIGNATURE=request.txt.sig
make github-ci-on                # restore hosted CI now
```

**Authorization.** A window needs a one-line reason and an absolute expiry at
most 14 days away. The Issue #393 grant covers windows ending at
2026-12-01T00:00Z. Any other window needs the owner's SSH signature: the first
`github-ci-off` writes `github-ci-off-request.txt` in the state directory and
stops with `OWNER_SIGNATURE_REQUIRED`. The owner signs it with
`ssh-keygen -Y sign -n matchforge-delivery -f "$owner_key"` and the operator
repeats the command with `SIGNATURE=`. The signature covers expiry and reason
and is checked against the delivery controller's owner key on every use, so a
forged or extended activation record is rejected. Restoring hosted CI needs no
signature.

**Policy.** The owner-only record `.local/ci-window/active` holds the window.
It is valid only while it verifies and both the host clock and a fresh GitHub
time sample are inside it; admission stops 30 seconds before the expiry. Any
failure means strict mode. The controller also requires GitHub's live rules to
have dropped only `Deterministic checks`.

**Transitions.** `off` checks the restore LaunchAgent and local CI health
(sandbox, tools, Docker, evidence key), snapshots the hosted configuration,
pauses merges and waits for a release cycle boundary, disables Actions for the
repository (every trigger, including reruns and schedules), removes only
`Deterministic checks` from `Protect main`, verifies every other rule against
the snapshot and only then writes the window. `on` drains the same way and
restores the exact snapshot. Both are idempotent: repeating `off` with the
same expiry and reason, or `on` in hosted mode, changes nothing. Concurrent
commands are refused (`TRANSITIONING`). An interrupted `off` leaves strict,
fail-closed rules; repeating it finishes. Every transition is appended to
`audit.jsonl`. The running services read the window on every cycle, so no
launchd restart is needed to switch.

The temporary window uses a fresh GitHub response timestamp to verify the
host clock. The probe calls the public `GET /rate_limit` endpoint, which
remains available when the primary REST quota is exhausted. The verifier
still closes the gate if it cannot establish current trusted time.

**Local verification.** `scripts/pr_local_ci.py` is trusted host code. For a
reviewed head and live `main` it computes the merge tree with
`git merge-tree`, creates a deterministic merge-preview commit and a linked
worktree (its own Compose project and ports), and selects jobs with the host's
copy of the [classifier](../.github/scripts/classify-changes.sh). Migration
release safety, the operation declaration and diff hygiene are checked with
host code, never the candidate's copy. Locked dependencies install with
network access. The selected jobs then run the same commands as the workflow
inside `sandbox-exec`: no internet, no keychain or GitHub token, no reads of
`~/.config/matchforge`, the delivery App key or the evidence key, no writes
outside the checkout and verifier caches, and no connections to the operating
PostgreSQL, Redis, API or web ports. Integration shards create and drop their
own disposable PostgreSQL. The Python lane (baseline, policy, unit tests) runs
beside the native lane (Go and Rust, then the core, identity, recovery and serving
shards, started together longest first); the frontend, browser and live jobs
follow alone. Shards share the checkout's Compose stack, started once before
them, but use their own PID-suffixed databases, temporary directories and API
ports; the host's heavy-job slots bound how many run at once.
The first failure stops the run.

The runner writes HMAC-signed evidence keyed by `main` SHA and merge tree: the
plan, each job's result and duration, the runner digest and the log path. A
merge, or GitHub's branch update, that produces the same tree against the same
`main` reuses it whole. Otherwise the runner adopts single successful jobs from
any authenticated, finished or interrupted record of this host, runner digest and
runner configuration (`config.json` digest) when the trusted classifier, applied
to the change between that record's merge tree and this one, selects no such job,
the earlier run had each reused job's own required plan flags (`JOB_FLAGS`) and,
for Python and integration shards, at least its tests. Every record is screened;
up to 40 are compared, the same head first, then the same `main`, then the
newest, so a PR rebased onto a moved `main` reruns only what the move affected.
The evidence marks them `reused` with their source.
Baseline, release safety and dependencies (only for environments needed by
non-reused jobs) run as required, as do the Go build and frontend build when a
running job needs their outputs. Failed, tampered, targeted-baseline or
unclassifiable records are never reused. Concurrent runs across independent
worktrees proceed in parallel in isolated `work/<tree>-<pid>` checkouts and
temp directories, bounded by host heavy-job slots (`scripts/host_resources.py`)
with brief locks only for shared Git mirror and cache seeding operations; a
duplicate request for the same `(base, head)` still avoids running twice.

A failed PR job is accepted only as pre-existing (`make agent-ready`,
`make agent-merge`). When `main`'s signed baseline has no verdict for that job,
the delivery command reproduces only the failed jobs on `main`'s own tree with
the same runner, sandbox and configuration (`make local-ci BASE=<main>
HEAD=<main> JOBS=<job,...>`), with their build prerequisites, and adds the
verdicts to that baseline. Concurrent requests for the same reproduction wait
for one run. A failure with no named test or finding still blocks. Crashed checkouts are removed after five hours
and logs after seven days. Before each run, the runner removes any Compose stack (containers,
network, volumes) still rooted in a verification checkout, since only a killed run leaves one. A failing job is `CI_FAILED`; an infrastructure
error is `LOCAL_CI_ERROR` and retries after ten minutes.

Browser jobs (`browser`, `integration-live`) may reach the internet, as hosted
runners can, because the pages load Google Fonts; every other denial applies.
Known differences from hosted CI: dependency advisory inventories are not
recorded, macOS replaces the Ubuntu runner image, and actionlint runs without
shellcheck when it is not installed (the job log says so).

**Controller.** In the window the controller requests local evidence for the
merge preview of each candidate into live `main` instead of reading Actions
runs. `CI_WAITING` starts the runner; its completion wakes the controller.
Self-review freshness, follow-up Issues, owner authorization for high-risk
changes, stale-decision checks and the source-bound `MatchForge Follow-Up Gate`
are unchanged. The gate summary names the local evidence. Without the signal
workflow, the controller's event cursor is the newest Issue or PR update.

**Release agent.** In the window the `CI` checkpoint verifies the merged PR and
the merge commit's parents, then requires local evidence for the merge
commit's tree against its first parent. The release authorization records
`ci_source: LOCAL`. Backup, migration classification, restore rehearsal,
deployment and probe gates are unchanged. A cutover that has not switched
services when the window ends needs hosted evidence.

**Expiry and restoration.** Code stops accepting local evidence at the expiry
even if nothing else runs. The `com.matchforge.ci-window-restore` LaunchAgent
runs every five minutes. After the expiry it removes the window, restores the
exact `Protect main` rule and reads it back, re-enables Actions, then
dispatches one one-minute `pr-delivery-events.yml` run. If GitHub still refuses
the job for billing, Actions go off again, the owner is notified (macOS
notification and a comment on Issue #393), and it probes again an hour later.
The spending limit stays at $0, so a refused probe costs nothing. Merges and
releases wait in strict mode throughout.

| State | Merges | Releases |
| --- | --- | --- |
| `HOSTED_CI_ON` | Hosted `Deterministic checks` | Hosted push run |
| `LOCAL_CI_ONLY_UNTIL <UTC>` | Signed local evidence | Signed local evidence |
| `EXPIRED_RESTORE_PENDING` | Blocked: `RULESET_NOT_ACTIVE` | Waiting for hosted CI |
| `ERROR_FAIL_CLOSED` | Blocked | Waiting for hosted CI |
| `DRIFT_DETECTED` | Blocked unless the live rules match the mode | As the mode |
| `TRANSITIONING` | Paused | Drained |
| GitHub outage (any mode) | `API_RETRY` | `remote: UNAVAILABLE`, retried |
| Local test failure | `CI_FAILED` | `CI_FAILED` |

**Installation** (once per host, from reviewed code):

```sh
make ci-window COMMAND=setup ARGS="--workspace $PWD --owner-key .local/pr-delivery/owner-approval.pub --port 55433 --port 56379 --port 8080 --port 3000"
make ci-window COMMAND=launchd ARGS="--source $HOME/.local/share/matchforge/releases/current --python $HOME/.local/share/matchforge/releases/current/.venv/bin/python"
launchctl bootstrap "gui/$(id -u)" .local/ci-window/com.matchforge.ci-window-restore.plist
```

`setup` records the workspace, the job `PATH`, the owner key and the operating
ports the sandbox must not reach, and creates the evidence signing key. Install
the controller using the [installer below](#install-and-verify) with
`--ci-window <state>` and add
`"ci_window": "<state>"` to `~/.config/matchforge/release-agent.json`.

After restoration, a commit merged while hosted CI was off and not yet released
can get hosted checks on a `ci-recovery/<sha>` branch:
`gh workflow run ci.yml --ref "ci-recovery/$sha"`. Record the post-reset
canary with `make ci-window COMMAND=canary SHA=<sha>`.

#### CI_NONBLOCKING (Issue #410, ends by 2026-12-01T00:00:00Z)

Since [Issue #448](https://github.com/sir-radar/match-forge/issues/448) the
release agent no longer reads this policy, local CI or hosted CI: the owner's
manual merge authorizes release (see the
[release agent steps](operations/rollback-policy.md#automated-releases)). The
text below describes the PR controller, which is stopped.

`CI_NONBLOCKING_UNTIL <UTC>` layers on an active `LOCAL_CI_ONLY_UNTIL` window.
GitHub rules and Actions stay exactly as in that window. While it is valid the
controller and release agent neither require nor start full-suite CI: the
Follow-Up Gate summary says `CI policy: not required during authorized window`
and names the signed policy, and the release authorization records
`"ci": "NOT_REQUIRED"`, `ci_source: nonblocking_owner_window`, the policy, its
expiry and the merge tree. No test result is claimed. Self-review, follow-ups,
high-risk owner approval, App checks, backups, migration approvals, preflights,
probes and rollback are unchanged.

Activation needs a new owner SSH signature over a distinct action
(`ci-nonblocking`), the expiry, the policy revision `issue-410/v1` and the
reason. Issue #393 grants and window signatures cannot authorize it.

```bash
make ci-nonblocking-on REASON="Issue #410 owner direction"
```

The first call writes `ci-nonblocking-request.txt` in the state directory and
prints the `ssh-keygen -Y sign` command for the owner. Repeat with
`SIGNATURE=<state>/ci-nonblocking-request.txt.sig`. `make ci-nonblocking-off`
ends it at once and revokes that signature. Controller and release agent
recheck the record and trusted time before the green gate, merge and cutover;
an invalid, revoked or expiring record falls back to signed local CI. The
restore LaunchAgent deletes the record at its expiry before restoring hosted
CI. `make github-ci-status` shows the mode, policy, required checks and the
installed controller and release revisions.

Installed code changes only through the pinned installers: the controller
through `scripts.install_pr_delivery` (exact-commit bootstrap needs the
owner's authorization) and the release agent through a normal release. While
the serving release predates CI_NONBLOCKING, `scripts.install_release_bootstrap
--state <release state> --ci-window <state> --commit <sha>` runs only the
release cycle from that exact commit. It needs the owner's SSH signature over
the commit and the serving release it replaces, and refuses when the
dependencies differ. It hands back to the serving release's own supervisor as
soon as a release containing `OWNER_MANUAL_MERGE` (#448) serves. `--restore` reinstates the original
launchd job. The operation worker does not run during the bootstrap, so a
registered release operation waits for it to end.

### Operate the GitHub controller

Run these from the repository root on the macOS GUI session that owns the
trusted installation.

```sh
make github-controller-status
make github-controller-logs GITHUB_CONTROLLER_LOG_LINES=80
make github-controller-logs GITHUB_CONTROLLER_LOG_FOLLOW=1
make github-controller-start
make github-controller-restart
make github-controller-stop
make services-status
```

Start enables and loads the installed pin. Stop unloads it and disables
launchd relaunch after login or reboot. This stops automatic PR merges and
follow-up reconciliation. Restart checks for a fresh heartbeat from the new
launchd PID and installed pin. All three preserve the delivery `pause` file
and per-PR `matchforge:pause` labels. Start never installs the App or changes
GitHub settings. The log command reads 50 recent lines by default and displays
recognized controller messages. Set `GITHUB_CONTROLLER_LOG_LINES` to 1–1000 to
choose the window. Follow mode runs until interrupted.

Use `services-status` for a read-only view of API, web, release agent, and
GitHub controller. Its release section lists the deployed SHA and release ID,
the latest merge the agent has seen on GitHub `main`, the local checkout's
SHA (releases never use it) and each newer merge with its state and blocked
or failure reason. A stopped controller is expected since #446. Its host
section shows memory pressure, swap use and paging over two seconds, the
heavy-job slots in use, and the running worktree Compose stacks with their idle
time ([idle worktree services](operations/storage-lifecycle.md#idle-worktree-services)).

The build, test, integration, restore-test, web build and test, and benchmark
targets run through `scripts/host_resources.py gate`. That gives them host-wide
slots, one per 8 GiB of RAM, so two on the 16 GB Mac; `MATCHFORGE_HEAVY_SLOTS`
overrides the count. A job in a linked worktree waits while every slot is taken
or memory pressure is critical. It also waits while pressure is elevated and the
host is writing pages to swap. Reading old swap back in does not count. A running `pg_dump`, `pg_restore` or `restic` takes one slot.
Waiters are served first come, first served: each holds a ticket in
`heavy-jobs/queue/` and takes a slot only when no older live waiter could, and a
ticket whose process died is removed. Each slot holder gets an equal share of the
CPUs (`cpus / slots`) for Cargo, Go, uv and pytest workers, so two heavy jobs
never oversubscribe the host; under elevated pressure the share is halved.
A stuck slot holder cannot block the queue for good: after `MATCHFORGE_HEAVY_MAX_WAIT`
seconds (default 1800) the head of the queue may borrow the single overflow slot
(`heavy-jobs/overflow/`) and run with half its share. The wait limit never overrides
memory pressure, and at most one job runs beyond the slot count. Every admission (label, wait, slot count,
outcome) is appended to `heavy-jobs/waits.jsonl`, which rotates at about 1 MB.
Release copies and the operating checkout never wait and keep the whole host.
Nested targets reuse their parent's slot.
`services-start` and `services-stop` manage only the
application and release jobs. Controller status shows the installed pin,
launchd state and PID, heartbeat and local delivery mode, then labels each
concern separately. A fresh heartbeat confirms only process liveness. A pause
can coexist with a healthy, loaded process.

- `reconciliation:` is `HEALTHY` after a completed cycle within 15 minutes.
  `DEGRADED` names the consecutive failures, the sanitized cause (GitHub route,
  status, cause, attempts and elapsed time, or the Git fetch failure class) and
  the next automatic retry. `BLOCKED` names the controller gate code.
  `STALLED` means the current phase made no progress for 10 minutes; it names
  the phase, PR, elapsed time, the processes with `reconcile.lock` open and the
  recovery action. Every bounded operation ends well inside that limit.
- `local main:` reports primary checkout sync (see
  [Local main synchronization](git-delivery.md#local-main-synchronization)).
- `release agent:` and `release:` report the deployed SHA, the agent's target,
  processes with `agent.lock` open and the latest release. `BLOCKED (Admin:
  Intervention required)` prints the failed release's recorded outcome and
  recovery action. `WORKING` becomes `STALLED` after two hours.

An open lock file reported by `lsof` is not proof that its holder owns the
`flock`. Status never takes the release lock.

GitHub reads retry up to four times with jittered backoff for timeouts,
connection failures, 429 and 5xx. Mutations are sent once. After an
unconfirmed merge the controller reads the PR back from GitHub and reports
`MERGE_UNCONFIRMED` rather than sending it again. Mirror fetches run within one
180-second budget, retry only transient transport failures and abort a stalled
transfer after 30 seconds below 1 KB/s. Before any controller merge, the PR is
also checked against the release agent's migration rules in every CI mode. A
change the release agent would refuse is held as `MIGRATION_RELEASE_UNSAFE`.
That gate does not apply to the owner's native GitHub merges
([Merging](git-delivery.md#merging)). For those, the release agent's assessment
is still the fail-closed check, and `release:` status reports its cause.

Stop, restart and pinned refresh take the controller's reconciliation lock
before unloading. If a cycle is in flight, let it finish and retry. If a crash
or an earlier forced stop leaves a merge outcome uncertain, use the existing
global pause and inspect the PR merge result and GitHub main before resuming.
Never manually repeat an uncertain merge or remove a held lock file.

### Owner manual merge

Retired (Issue #446). The coding agent merges validated PRs, and the owner
may use GitHub's **Merge pull request** button; `make owner-merge` now only prints the current delivery policy.
`make owner-merge-status PR=<n>` still reads the audit record of a merge made
earlier through this fallback.

### Synchronize the primary checkout

After a successful controller merge, the service attempts sync in that same
cycle using the GitHub merge SHA and its read client. It also uses each full
reconciliation's authenticated GitHub main observation and existing mirror
fetch. This catches external merges and direct commits. The existing signal
cursor is checked about every 45 seconds. An external merge may also have to
wait for its existing CI signal. Full reconciliation normally runs at least
every 300 seconds, plus up to one cursor interval and time spent in a cycle.
No new workflow runs, new polling service or additional API requests are
needed. A controller merge can add one bounded fetch to the existing mirror.
Local object import uses the mirror without credentials or a network fetch.
Startup re-observes main. Offline errors use the existing 30–300 second
backoff. Sleep, network problems and checkout blocks extend those intervals.

Sync uses the configured physical primary checkout. It updates the checked-out
`main` through a verified fast-forward when the index and working tree are
clean and local history is an ancestor of GitHub main. It checks Git metadata
and worktree placement, defers a fast-forward while a release cycle holds its
lock, reports an already-current checkout without that lock, and never
forces an overwrite. A blocked or failed sync does not block PR reconciliation.
The release agent still controls releases, migrations, backups and service
cutovers. GitHub main observed, primary checkout updated and operating release
deployed are separate facts. Use the [Git delivery runbook](git-delivery.md#local-main-synchronization)
for sync states and recovery.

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
dependencies installed. `primary_checkout` is the physical absolute path to
the primary worktree. Use `pwd -P` from that checkout.

```sh
uv run --locked python -m scripts.pr_settings --state "$delivery_state"
uv run --locked python -m scripts.install_pr_delivery --state "$delivery_state" \
  --release-state "$release_state" --python "$trusted_python" --primary "$primary_checkout"
```

The installation copies code from the exact remote main commit into local state
and runs it independently through `launchd`. The job keeps the installer's `PATH`
without the active virtualenv's entries, so a task worktree's `.venv/bin` is
never persisted. Application releases do not refresh
this pin. Pass `--ci-window "$ci_window_state"` when installing or refreshing a
controller that participates in the hosted CI switch. For upgrades, follow [Pinned controller refresh](git-delivery.md#pinned-controller-refresh).
In shadow mode, exercise missing
and invalid assessments and read back a successful check from the App on a
real reviewed head. When the success is verified, activate and read back the
repository settings and rulesets:

```sh
uv run --locked python -m scripts.pr_settings --state "$delivery_state"   --activate-after-shadow "$verified_head"
```

#### Owner approvals

Retired (Issue #446). No PR needs an owner decision, and Admin → Approvals now
only explains the GitHub merge policy. `make owner-approve` and
`make owner-reject` print that policy and change nothing. The setup, trust and
recovery notes below remain so the installed keys and passkeys can be
inspected, revoked or rolled back.

##### Setup

Run `make owner-auth-setup` in your own terminal from a current main
checkout. Each step checks whether it is already done, so rerun the same
command after any interruption. It stops and names the step that needs you:

1. macOS administrator approval for `sudo`. Setup creates the hidden
   `_matchforge` service account, root-owned code and runtime under
   `/Library/MatchForge/owner-auth`, private state for the service, a
   `localhost` TLS certificate trusted in the System keychain and by the
   Next.js server (`NODE_EXTRA_CA_CERTS` in the runtime environment), and
   the `com.matchforge.owner-auth` LaunchDaemon. Installing new authority code
   restarts the service. If GitHub is unreachable, setup keeps the code
   installed earlier from remote main and continues with the local steps.
2. One local Touch ID enrollment, the same step as `make owner-auth-enroll`.
   It needs no GitHub, Admin session or API, so it works offline. The
   terminal pairs with the service through a one-time secret and opens
   `https://localhost:8443/admin/approvals/enroll`. Create the passkey with
   Touch ID there, check that the terminal shows the page's check code, and
   type `enroll` to sign the credential with your owner SSH key. Then confirm
   once more with Touch ID on the page. That assertion reads the credential
   back from the service database and proves it works; it approves nothing.
   An interrupted run resumes the same session for fifteen minutes, also
   across a service restart. Add a second authenticator with
   `make owner-auth-enroll ANOTHER=1`.
3. Two GitHub clicks. Setup opens GitHub's App manifest page for a new
   private **Owner Authorization** App with Checks write and read-only
   Contents, Issues, Metadata and Pull requests. Then install it on this
   repository only. The private key goes straight into the service state,
   and setup restarts the service so it starts publishing checks.
4. Activation. When any routine PR shows a passing
   `MatchForge Owner Authorization` check from the new App, run
   `make owner-auth-setup ACTIVATE=1`. It refuses to run until
   `make owner-auth-enroll` has finished its final Touch ID check. It
   pauses delivery, adds that check,
   pinned to the App, to the strict **Protect main** ruleset, reads it back,
   switches the delivery controller to require it and resumes.

Until activation the delivery controller verifies SSH decisions itself and
passkey decisions are recorded in shadow. `make owner-auth-passkeys` lists enrolled
passkeys by check code and `make owner-auth-revoke ID=<check code>` removes
one with your owner SSH signature. Both work with GitHub offline.
`make owner-sign-enrollment` now signs revocations only. Setup reinstalls the delivery
controller from exact main when it is out of date.

##### Trust boundary

Coding agents and the delivery controller share the owner's UID, because
the controller runs sandboxed local CI on PR code. Anything in that UID,
including the delivery App key, is treated as agent-reachable. Owner
authority therefore lives only in `_matchforge`, which never runs PR code:
the Owner Authorization App key, the passkey database, the pinned owner SSH
public key and the TLS key. The service refuses to start under a UID listed
as an agent UID or with group- or world-writable state. It publishes
`MatchForge Owner Authorization` for every open PR: success for routine
changes, and for high-risk changes only after verifying the original
WebAuthn assertion or SSH signature against the exact current scope.
GitHub requires that check from that App, so a stolen delivery App
credential, a PR comment, an owner-session cookie or an agent edit cannot
release a high-risk merge. `MatchForge Follow-Up Gate`, the CI checks for
the current CI mode, merge rules and release safeguards still apply.

The SSH fallback requires owner presence: the key must have a passphrase or
be a hardware `sk-` key, must not be loaded in `ssh-agent`, and must match
the pinned public key. The retired approval command refused to run without an
interactive terminal or inside a coding-agent environment. A same-UID agent
could still fake a terminal, so the passphrase or touch is the real
control. A coding-agent credential with repository admin can edit rulesets;
`make owner-auth-doctor` reports it until agents use a non-admin token.

Use Safari 18.4 or later or a current Chrome on the operating Mac. The
WebAuthn RP ID is `localhost`; the listener is loopback only and mobile
approval is disabled. Every decision needs a fresh user-verified assertion
on a two-minute challenge bound to the scope and a single-use nonce.

##### Recovery

- Canceled or expired prompt, or a changed head or main: open the review
  again. Stale decisions never apply.
- GitHub outage or rate limit: the retired approval command retried publication
  briefly and otherwise says nothing was approved. The authority keeps the
  required check failing until it can verify; nothing merges meanwhile.
  The protected page waits at most six seconds for GitHub, retries once in
  the background, then names the cause (timeout, refused App credentials,
  rate limit) and shows the last queue read in the past ten minutes, or
  none. Passkey enrollment, listing and removal stay available through
  `make owner-auth-enroll`, `make owner-auth-passkeys` and
  `make owner-auth-revoke`. PR decisions always
  read GitHub live and fail closed with *No decision was recorded*.
- `localhost TLS` step fails. Setup checks the service's certificate and
  key (named-curve P-256 key, matching pair, `DNS:localhost` only,
  CA:FALSE, server-auth, not expiring within 30 days) and macOS acceptance
  before it writes to the System keychain, reuses a valid pair on rerun, and
  removes only superseded MatchForge localhost certificates after the new
  one is trusted. Trust is `trustRoot` limited to the SSL policy and the
  name `localhost`. The error names the certificate's SHA-256 fingerprint
  and read-only check commands; rerun `make owner-auth-setup` after fixing
  the cause. Do not add trust by hand. Setup before Issue #425 wrote keys
  with explicit EC parameters, which the keychain rejects as an
  invalid key; a rerun replaces that pair.
- `make owner-auth-enroll` stops. *Not answering at https://localhost:8443*:
  run `make owner-auth-doctor`; `make owner-auth-setup` restarts the service.
  *Predates local enrollment*: run `make owner-auth-setup` once while GitHub
  is reachable to install current main. *Session expired* or *not paired*:
  rerun the command; it opens a new session. If the service restarts during
  a session, the command reports it and continues. A canceled Touch ID
  prompt changes nothing; select the button again. No partial step is
  trusted: a credential counts only after your SSH signature verifies.
- Passkey outage or suspected compromise: run `make owner-auth-rollback`.
  It pauses delivery, removes only the added owner check, returns the
  controller to verifying SSH decisions itself, and resumes. The Follow-Up
  Gate and CI checks stay required; the database is preserved. Rerun
  `make owner-auth-setup ACTIVATE=1` after repair. After restoring an older
  database snapshot, rotate `owner_handle` and re-enroll before activation.
- For the global pause and in-flight merges, see [Pause and recover](#pause-and-recover).

The verifier is pinned in the Python lockfile. Its transaction and
relying-party checks follow the [WebAuthn specification](https://www.w3.org/TR/webauthn-3/),
the [passkey security guidance](https://cheatsheetseries.owasp.org/cheatsheets/Passkey_Security_Cheat_Sheet.html)
and [transaction authorization guidance](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html).

#### Issue completion attestation

Owner-signed completion and CI window decisions keep the version 1 SSH
format. Use the namespace `matchforge-delivery` with the pinned owner key.
To attest Issue completion, sign `matchforge-delivery/v1`, the repository,
then `complete`, the Issue number, the obligation fingerprint and the HTTPS
evidence URL, each terminated by a newline. Publish a comment as the owner with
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
The floor for [combined coverage](#combined-coverage) is `fail_under` in
`pyproject.toml`. In full hosted runs, the ordinary and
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
shared tables remain serial within each runner. Each test process migrates one
head database once; `isolated_database()` and `head_database()` hand every test
a clone of it instead of replaying all migrations, while pinned-version tests
still migrate their own. Form-policy tests clone their own empty template. The isolation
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

## December 2026 local CI baseline

Measured for #949 from the 122 signed local CI evidence records of 21 November to 7 December 2026, their run logs, and two runs of the unit suite on `main` d5b53545 (8-core, 16 GB Mac).

| Job | Runs | Median | p90 |
| --- | ---: | ---: | ---: |
| `python` (unit suite under coverage) | 26 | 1,012 s | 1,588 s |
| `integration-identity` | 19 | 837 s | 1,195 s |
| `integration-core` | 24 | 758 s | 1,152 s |
| `integration-recovery` | 19 | 474 s | 774 s |
| `policy` | 63 | 200 s | 269 s |
| `integration-live` | 9 | 197 s | 282 s |
| `browser` | 10 | 154 s | 224 s |
| `frontend` | 54 | 70 s | 102 s |

Only 3 of the 122 records finished `success`; 83 ended `failure` and 35 were left `running` by an interrupted runner. The failures were mostly not regressions:

1. **Shared temporary directory.** The Python and native lanes ran pytest at the same time with one `TMPDIR`. pytest keeps only the three newest `pytest-of-<user>/pytest-<n>` trees, so a later shard deleted a running job's files: 496 `FileNotFoundError` lines. Each job now gets its own `TMPDIR`.
2. **A standing `lint-go` failure.** A `cyclop` finding in `serving_database_test.go` failed 50 of 101 Go jobs, and each failure forced a baseline reproduction. `main` fixed it on 7 December (034cfb9b).
3. **Duplicate policy suites.** The eight policy suites ran in the `policy` job and again in the unit job. The unit job now leaves them to the `policy` job; they test `scripts/`, outside the coverage source.

The unit suite (4,280 tests) took 1,116 s serially but used only 633 s of CPU and 393 MB of memory: it waits on Git and other subprocesses. 1,477 tests in `tests/` (scripts and operations) took 951 s; the 2,803 package tests took 86 s. `test_release_agent.py` alone took 312 s, 63 s of it one history check that grew with every merge (now 24 s). With six pytest-xdist workers the suite took 382 s with the same memory per process, so `make test-coverage` runs six workers (`PYTEST_WORKERS`) and combines their coverage. A dependency-selected run of eight or more test files also uses six workers under the heavy-job gate; smaller selections run in one process.

After Go and Rust, the core shard runs alone, because its Go storage suites size and delete every database on the shared server; concurrent shards made them fail (a database dropped between listing and sizing). Identity and recovery then start together; the heavy-job gate decides how many run. Measured during a run, a shard used about 130 MB on the host and its Postgres 50–245 MB, while the host had 37% memory free with about 7 GB compressed and four other worktree Compose stacks up: host memory, mostly not CI's, is the binding constraint, so the slot count stays at one per 8 GiB.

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


### Reliability and quota

Use the weekly report to find repeated failed steps, first observed signatures,
same-head duplicate runs and success after a prior failed attempt. Run the
report locally when a new signature needs immediate triage. Inspect the linked
job and all attempts before deciding whether a case is a regression, a race,
an environment failure or a billing refusal. A newer head on the same PR
supports a superseded cancellation. Confirm it in the attempt's logs where
available. The report keeps cancellations and skipped jobs separate.

Runner minutes sum job execution timestamps. The PR estimate rounds each
started Linux job up to a full minute. GitHub's per-job usage endpoint can
return zero for executed jobs or be unavailable. The report marks that billing
data unavailable. Use the workflow's **Usage** view or the owner account's
billing export for billed usage. With a current owner billing figure, append
`--account-minutes-used USED --account-minutes-included INCLUDED` to print
warnings at 70%, 85% and 95%. The scheduled report uses its read-only repository
token and has no account billing credential.

When GitHub refuses to start a required job for billing, the controller
reports `CI_BUDGET_BLOCKED` and keeps the check pending. Match the
annotation to the latest run and exact attempt. An executed test failure
remains a failure. There is no automatic Actions rerun. The release agent does
not read CI; the verified merge of a PR authorizes a release (#448).

Failed standalone browser jobs retain traces and screenshots for three days.
Disposable integration jobs retain test names, timings and result categories
for the same period. They strip exception text, captured output and properties
from JUnit XML. The browser artifacts use synthetic inputs and disposable
services. Never attach environment files, credential files or operating data.

[Issue #387](https://github.com/sir-radar/match-forge/issues/387) records the
30-run failure census and repeat commands. [PR #385](https://github.com/sir-radar/match-forge/pull/385)
contains the hosted selection benchmarks. Its delivery-only comparison saved
40.17 measured runner-minutes (41.35 to 1.18). Its comprehensive comparison
cut wall time (21m 27s to 10m 49s) while using 2.17 more runner-minutes.
Treat these as individual observations and continue tracking selective and
comprehensive runs separately.
