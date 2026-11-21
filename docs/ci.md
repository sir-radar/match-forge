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
own disposable PostgreSQL. Python and native lanes run in parallel; integration
shards follow. The first failure stops the run.

The runner writes HMAC-signed evidence keyed by `main` SHA and merge tree: the
plan, each job's result and duration, the runner digest and the log path. A
merge, or GitHub's branch update, that produces the same tree against the same
`main` reuses it. Nothing else does. One runner runs at a time and a request is
never run twice concurrently. Crashed checkouts are removed after five hours
and logs after seven days. A failing job is `CI_FAILED`; an infrastructure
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
soon as a CI_NONBLOCKING release serves. `--restore` reinstates the original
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
GitHub controller. `services-start` and `services-stop` manage only the
application and release jobs. Controller status shows the installed pin,
launchd state and PID, heartbeat, last successful reconciliation, last
reconciliation error, and local delivery mode. A fresh heartbeat confirms
process activity. Use the reconciliation result and PR checks to verify merge
health. A pause can coexist with a healthy, loaded process.

Stop, restart and pinned refresh take the controller's reconciliation lock
before unloading. If a cycle is in flight, let it finish and retry. If a crash
or an earlier forced stop leaves a merge outcome uncertain, use the existing
global pause and inspect the PR merge result and GitHub main before resuming.
Never manually repeat an uncertain merge or remove a held lock file.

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
and worktree placement, skips while a release cycle holds its lock and never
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
and runs it independently through `launchd`. Application releases do not refresh
this pin. Pass `--ci-window "$ci_window_state"` when installing or refreshing a
controller that participates in the hosted CI switch. For upgrades, follow [Pinned controller refresh](git-delivery.md#pinned-controller-refresh).
In shadow mode, exercise missing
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
