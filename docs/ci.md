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
| Other Python source | Python, the Go integration build, storage, and live browser checks. Forecasting, dataset, and temporal changes also run the full numerical tests. |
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

#### Owner passkey approvals

Admin → Approvals shows the current high-risk review and links to GitHub's
diff and the submitted assessment. The review and authenticator prompt run
on the protected local origin at \`https://localhost:8443/admin/approvals\`.
Open the ordinary Admin at \`http://localhost:3000/admin/approvals\` so its
HttpOnly owner-session cookie can also reach the protected page. Begin with
**Load approvals** if the session is locked. Follow **Review changes** and,
after checking the title, exact head and live main SHAs, files and review
evidence, select **Approve with passkey**. **Reject with passkey** records
a denial for that exact review. **Defer** leaves the review open. If a
navigation omits the Strict cookie, use **Refresh owner session** on the
protected origin.

The short-lived owner session authorizes access to the page. Every decision
uses a fresh authenticator assertion with user verification required.
The signed challenge commits to protocol and policy version, repository,
decision, PR number, exact head and live main, the assessment and displayed
scope digests, issuance, expiry and a random nonce. An owner decision expires
with any binding change. GitHub strict branch freshness and the other
delivery gates still apply after approval.

The controller stores the original WebAuthn v2 assertion, its challenge
record, and the owner-certified public credential in its private SQLite
database. A transaction consumes the nonce, records the decision and updates
the counter together. The Follow-Up Gate rechecks the original signature on
each evaluation and again before a conditional merge. GitHub only receives
the verified scope fingerprint and outcome in the source-bound checks.
Device-bound counters must advance when used. Synced credentials may use
zero or non-monotonic counters and still require a fresh challenge. Changes
in backup eligibility fail verification. A revoked credential cannot
release the gate.

##### Trust and one-time activation

The installed delivery process, its executable and Python environment,
App keys, pinned owner public key, TLS key, and approval database belong
to a dedicated macOS service account. Keep them outside coding-agent
checkouts, with private permissions and protected parent directories.
Run the trusted installer from a protected clone and lockfile at merged
remote main. A directory mode of \`0700\` cannot isolate two processes
running as the same UID. Audit the actual agent UIDs before activation.
The owner keeps their SSH signing capability on a separate trusted system
or hardware explicitly requiring owner presence. Give coding agents
non-administrative repository credentials. Keep ruleset administration
with the owner.

The current delivery GitHub App can publish the legacy gate and request a
merge. Protect against theft of any of its tokens by requiring a second
strict check named \`MatchForge Owner Authorization\`, pinned to a separate
App. Install that App only on this repository with Checks write and
Metadata read. Give it no bypass or Contents write. Keep its PEM in the
protected service account. Preserve the existing \`Deterministic checks\`,
\`MatchForge Follow-Up Gate\`, merge rules, and PR-only delivery permission.
The browser and Go Admin session validator receive no App credentials.
PR content and comments are evidence written by untrusted actors. Only a
valid WebAuthn assertion or the independent SSH signature authorizes a
high-risk change. Both gates still require the existing checks.

1. As the owner, provision the isolated service account and separate App.
   Move the existing delivery App out of the agent account. Rotate its PEM
   and revoke the previous key after the isolated installation works. Share
   only read access to the operating release checkpoint with the service.
2. Under the service account, create \`authorization-app/app.json\` and
   \`authorization-app/app.pem\` with the same private format as the delivery
   App. Install a trusted TLS certificate with a DNS SAN of \`localhost\` as
   \`localhost.crt\`, with its key as \`localhost.key\`. Supply the certificate
   chain to the owner's browser and the Next.js server trust store. Never
   disable certificate verification. Place \`passkey.json\` in the protected
   delivery state with mode \`0600\` and these fields:

   - \`mode\` set to \`shadow\`.
   - \`origin\` set to \`https://localhost:8443\`.
   - \`owner_handle\` set to 32 random bytes encoded as unpadded Base64URL.
   - \`agent_uids\` set to the list of OS UIDs that run coding agents.
   - \`api\` set to the private Go API address, for example \`http://127.0.0.1:8080\`.
   - \`admin_origin\` set to Go's existing Admin origin, for example \`http://127.0.0.1:3000\`.
3. Install the controller and locked dependencies from merged main under
   the isolated service account. Confirm the App identity and both services'
   private bindings. Leave the existing rulesets enabled. Open **Manage
   owner passkeys**, enroll on the protected origin, then authorize the
   displayed credential message with the separate SSH signing capability.
   Each enrollment or removal needs that same independent authorization.
   Enroll a second authenticator before removing a working one if available.
4. Verify shadow mode with the protected origin and exact evidence. During
   activation set the global \`pause\`, enable the additional strict check
   from the independent App in the existing **Protect main** ruleset,
   read back the source and both existing checks, set \`mode\` to \`active\`,
   restart trusted delivery, and remove the pause. The App publishes the
   additional check for routine PRs without an owner decision.
5. Run one assessed high-risk canary with a physical passkey approval.
   Confirm both source-bound checks pass on the authorized head, the
   controller merges automatically, and the release agent reports
   \`ROLLOUT_COMPLETE\` for the merge SHA with the same served SHA. Record
   actual evidence before closing the rollout issue.

Use macOS Safari 18.4 or later or a current Chrome with WebAuthn JSON conversion support
and a configured Touch ID, passkey, or FIDO2 authenticator with user
verification. The trusted hostname is \`localhost\`. The IP
\`127.0.0.1\` is the listener address and is not the WebAuthn RP ID.
Test each browser and authenticator on the operating Mac before asserting
support. The ceremony server binds loopback only. Mobile approval is
disabled.

##### Troubleshooting and rollback

- If the owner prompt is canceled or times out, open the current review
  again. An expired or superseded challenge cannot release a gate.
- If the exact head or main changed, wait for the normal branch repair and
  fresh CI. Review and approve the new binding.
- If the page is unavailable, check the protected service, owner session,
  TLS trust and HTTPS hostname. For failed verification or prolonged
  approval, inspect the controller log and the exact GitHub check. Audit
  logs identify the PR, scope fingerprint, and outcome and exclude
  credential secrets and assertion bodies.
- On passkey outage or suspected compromise, set the global pause and
  inspect in-flight merges. Use \`mode: ssh-only\` in \`passkey.json\` and
  restart trusted delivery. Keep both App checks required. Resume after
  verifying the service can validate the documented owner-controlled SSH
  fallback. Preserve the latest protected approval database including its
  revocations. After restoring an older snapshot, remain paused and rotate
  the owner handle and re-enroll before enabling passkeys.
- Cross-origin requests cannot write. The protected origin checks Host,
  Origin, Fetch Metadata and the live owner session, serves no-store
  responses and forbids scripts from other origins and cross-origin
  framing. GitHub text renders as escaped text. An attacker with the
  existing browser session, issue comments or the delivery App alone can
  neither enroll a trusted key nor generate a valid passkey assertion.
  A fully compromised trusted browser, OS service account or independent
  App key requires incident recovery and key rotation.

The verifier is pinned in the Python lockfile. Its transaction and
relying-party checks follow the [WebAuthn specification](https://www.w3.org/TR/webauthn-3/),
the [passkey security guidance](https://cheatsheetseries.owasp.org/cheatsheets/Passkey_Security_Cheat_Sheet.html)
and [transaction authorization guidance](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html).

#### Emergency SSH approval

The emergency path uses a detached SSH signature over the exact PR, head and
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
