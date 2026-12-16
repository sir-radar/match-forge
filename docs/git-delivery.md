# Git Delivery

## Purpose

This document defines the default Git workflow for implementation tasks.

Follow the user's requested delivery mode. Analysis, review, planning, research, or explicitly local-only work does not require automatic commit/push/PR delivery. However, every fresh push of a task branch requires a reviewable PR; later pushes update that PR.

## Startup inspection

Before editing:

```bash
git status --short
git branch --show-current
git log --oneline -n 10
git diff
git diff --cached
```

Determine:

- current branch;
- branch purpose;
- base branch;
- staged work;
- unstaged work;
- relevant untracked files;
- whether existing work belongs to the requested task.

Never:

- reset user work;
- overwrite it;
- reformat it incidentally;
- stash it without authorization;
- include it in unrelated commits;
- rewrite existing commits without authorization.

Use a separate branch for each task.

## Concurrent agents

Owner authorization `AUTHORIZE_PERMANENT_CONCURRENT_AGENT_DELIVERY_V1` (5 December 2026) applies to every task, agent, chat, machine and checkout. GitHub is the only coordination mechanism (`scripts/agent_tasks.py`, standard library and `gh`).

**Register before implementing.**

```bash
make agent-status                 # registrations, modes, branches, PRs, latest activity
make agent-start TASK="<task>" SCOPE=single|multi   # register or resume; prints the delivery mode
```

Run `make agent-start` inside the task's own worktree (below), never in the shared primary checkout: the registration cache is per checkout, and `agent-start` refuses a different `TASK` in a checkout that already holds one, so two sessions are never delivered as one task. Create the worktree from `origin/main`; if the task is then `INTEGRATION`, run `git switch --detach origin/$(make -s agent-base)` in it before the first commit.

A registration is an open Issue labelled `agent-task` whose body holds `task`, `mode`, `scope`, `status`, `branch`, `pr`, `integration_branch` and `mother_pr`; its latest activity is the Issue's update time. `make agent-start` remembers the Issue in the worktree's ignored `.local/agent-task.json` (or set `MATCHFORGE_AGENT_TASK=<n>`), so a restarted session resumes it. Record meaningful checkpoints with `make agent-checkpoint NOTE="…" [STATUS=… BRANCH=… PR=…]`; this also keeps the registration active. Finish with `make agent-done`.

Before implementing, check the registrations and open PRs for the same or overlapping work. Resume or adopt an equivalent change rather than duplicating it, and drop yours once an equivalent one has merged.

**Delivery mode.** Scope decides it: many independent single-PR tasks, at most one primary multi-PR programme.

- `PRIMARY`, single-PR (`SCOPE=single` or omitted): every such task, whatever else is running. It works from `origin/main`, delivers one PR into `main` and merges it once verified (Merging below). It merges only its own PR; delivering a second branch expands it (below). Registrations made under the earlier one-primary policy are reclassified on their next agent command.
- `PRIMARY`, multi-PR programme (`SCOPE=multi`): the elected programme. A programme claims ownership by recording itself as `PRIMARY` with status `STARTING` and electing: a settled holder is never preempted, and among claims still starting the lowest Issue number wins (`agent-start` reads twice to confirm), so simultaneous claims resolve the same way for every agent. Active single-PR tasks never block the claim. The programme delivers its PRs to `main` like a single-PR task.
- `INTEGRATION`: a multi-PR programme that lost the election to another programme, or one started with `INTEGRATION=1`. `agent-start` creates or resumes `integration/<issue>-<task>` from `main` and its draft mother PR (label `mother-pr`). Base task worktrees on `origin/<integration branch>` (`make agent-base`), open child PRs against it, and merge verified child PRs yourself. Merge `origin/main` into the integration branch at meaningful checkpoints through a child PR.
- Expansion: delivering a second branch while a single-PR task's PR is open, or `make agent-scope SCOPE=multi`, reassesses programme ownership first. Without another programme the task becomes the primary programme and keeps delivering to `main`. Otherwise it becomes `INTEGRATION`: the mother PR is created and the open PR is retargeted to the integration branch as its first child, keeping its commits, reviews and conversation; merge the integration branch into that PR (`pr_delivery sync`) before merging it. Splitting one change into several single-PR registrations to avoid this is not allowed.
- Consolidation: `make agent-scope SCOPE=single` on a mother PR with no merged work retargets its one open child PR (if any) to `main`, closes the mother PR, deletes the integration branch and makes the task a `PRIMARY` single-PR task; no new PR is opened. A mother PR that already carries merged work stays the task's single delivery PR and keeps the owner's authorization.
- Both changes are idempotent: an interrupted run completes on the next `agent-scope`, `agent-start` or PR delivery.
- `PENDING`: ownership is unknown. Network failures, timeouts, rate limits, server errors and inconclusive answers (an incomplete response, or a task list that does not yet show the task's own registration) are retried with bounded exponential backoff and jitter; they never decide the mode. If ownership is still unknown, `agent-start` prints `PENDING` and creates no integration branch or mother PR. Work locally from `origin/main`; nothing is delivered (PR delivery and `agent-base` report the pending state). The next `agent-start`, `agent-base`, `agent-checkpoint`, `agent-merge` or PR delivery rechecks and completes the start once GitHub answers. A lost registration response is found again by its `nonce`, so retries never duplicate a registration or a mother PR.
- A `PRIMARY` registration with no activity for six hours is closed as `ABANDONED` by the next `agent-start` or `agent-status`, which releases programme ownership. Its branches and PRs stay for anyone to resume.

**Merging.** Agents merge only with `make agent-merge PR=<n>`, or with `make agent-merge-targeted PR=<n>` on targeted CI evidence ([pathways](#full-ci-and-targeted-ci-pathways)). For every PR into `main` it checks that the PR is the task's own (a PR another registration records is that task's to merge), that the exact head contains current `main`, and that the head is verified; it rereads ownership immediately before the merge (a programme must still hold primary ownership) and pauses without merging if GitHub cannot confirm it. A child PR must target the agent's own integration branch and contain its current tip. The merge runs `gh pr merge --merge --match-head-commit`; an ambiguous answer (a timeout or lost response) is checked against GitHub before anything is retried, and rerunning on a merged PR reports it as merged. Once the release agent has verified the deployment, the merged branch's worktrees, their development databases and its branches are removed ([deployed and abandoned worktrees](operations/storage-lifecycle.md#deployed-and-abandoned-worktrees)). A mother PR additionally needs the owner's `integration-authorized` label, added later than its latest commit.

- Verified means: no hosted check or status on that head is failing or pending, and signed local CI evidence (`make local-ci` from the PR worktree, or `make local-ci BASE=<main> HEAD=<head>`; [PR-delta verification](ci.md#pr-delta-verification)) for that head merged into current `main` ran every applicable job. Local CI runs every applicable job after a failure and signs the normalized failures each job reports. A failed job is accepted only when `main`'s own signed baseline failed the same job with every failure the PR shows; the delivery commands reproduce just the failed jobs on `main` when it has no verdict for them (`make local-ci BASE=<main> HEAD=<main> JOBS=<job,...>`): the pre-existing-failure rule of [Pull request delivery](../AGENTS.md#pull-request-delivery), checked rather than asserted. A job that did not run, a failure without recognizable failure lines, or a failure absent from the baseline blocks. Evidence is bound to the exact base and merge tree, so when `main` moves the PR integrates it and only the changed revision is verified again (local CI reuses unaffected jobs). Competing migration versions, shared-contract changes and protected operations are caught by that re-verification (`release-safety`, `make migration-safety-check`) on the integrated head.
- Ready for review: `make agent-ready PR=<n>` marks the task's own PR into `main` ready once its exact head contains current `main` and is verified. Mother PRs stay draft.

Agents never add the label, mark a mother PR ready, enable auto-merge or deploy integration changes otherwise. Release operations classified `APPROVAL_REQUIRED` keep their own owner approval in the release pipeline whatever path merged them.

**Completion.** A `PRIMARY` task merges its verified PR and runs `make agent-done`. When an `INTEGRATION` programme's work is done, merge current `main` into the integration branch, rerun the cumulative checks (affected tests, `make migration-safety-check` for migrations), set `make agent-done` (status `READY_FOR_INTEGRATION`) and post one merge-readiness summary on the mother PR asking for the label. After the owner labels it, `make agent-merge PR=<n>` merges it. The existing release, verification and cleanup procedures apply either way.

**Enforcement.** The Claude Code hook (`python3 -m scripts.agent_tasks hook`) reminds each session to register and denies raw `gh pr merge`, `gh pr ready` (use `make agent-ready`), merge or auto-merge API calls and adding `integration-authorized`. Draft status keeps the mother PR unmergeable on GitHub, and the release agent deploys only `main`, so integration branches and child PRs never deploy.

## One worktree per task

Start every new task in its own Git worktree, created detached from the latest base for its delivery mode: `origin/main` for the primary task, `origin/<integration branch>` in integration mode (`make agent-base`). Do not edit, switch branches or commit in the primary checkout; it stays on `main` with the owner's local files.

```bash
git fetch origin
git worktree add --detach .local/worktrees/<task> origin/$(make -s agent-base)
cd .local/worktrees/<task>
git switch -c <type>/<short-name>   # before the first commit
```

- Create worktrees under `.local/worktrees/<task>` (or `.claude/worktrees/<task>` when Claude Code creates one). Both are worktree roots that [storage lifecycle](operations/storage-lifecycle.md) tracks; worktrees elsewhere, such as `/tmp` or a scratchpad, are not cleaned up.
- Read-only work (analysis, review, investigation) may stay on the detached HEAD. Create the task branch before the first commit.
- Continuing a task that already has a worktree means working in that worktree, not creating a second one.
- The primary checkout's uncommitted files are not in the new worktree. Copy only the git-ignored local files the task needs (for example `.env`), and never commit them. The primary `.env` holds no operating database credential ([Operating database credentials](architecture.md#operating-database-credentials)); a worktree reads the operating database only through `make operating-sql`.
- Leave a worktree in place until its PR is merged; do not remove one with `--force`. After its merge is deployed and verified it is removed automatically with its development database, at most an hour later when a session is still open in it; an unmerged worktree is retired 7 days after its PR closes, or after 14 idle days with no PR ([deployed and abandoned worktrees](operations/storage-lifecycle.md#deployed-and-abandoned-worktrees)). Uncommitted and unique ignored files are kept for 30 days in `.local/recovery/worktrees/`, but commit and push anything worth keeping before the merge. Start the next task in a new worktree, or at least on a new branch.

## Local main synchronization

> The GitHub controller that performs this sync is stopped (Issue #446) and
> the release agent deploys from its own mirror, so this sync is optional and
> never blocks a merge or a release. The notes below apply only if the owner
> chooses to run the controller again.

Use `make github-controller-status` to see the last observed GitHub SHA,
local SHA, attempt time, last successful sync and pending reason. The
[controller commands and timing](ci.md#operate-the-github-controller) explain
how to inspect runtime health and logs.

- `UP_TO_DATE` means a clean, idle primary `main` already matched the observed
  SHA. This check is read-only and needs no release lock, so a running release
  cycle never turns an already-current checkout into a blocked one.
- `FAST_FORWARDED` means Git advanced the primary checkout and the service
  verified its final SHA.
- `BLOCKED` means the service found a dirty checkout, conflicting ignored
  file, unexpected worktree, sync pause or Git safety condition. Keep the local
  work and resolve the reason before retrying.
- `RETRY` means a fetch or local Git operation failed, or the release agent
  holds `agent.lock` while main must move. The next reconciliation retries.

Use linked worktrees for all task changes. Before intentional primary Git
maintenance, create `main-sync.pause` in the delivery state directory and wait
for status to show the sync pause. Remove that file when primary maintenance
ends. The next existing reconciliation retries a blocked or failed SHA and uses
the newest observed GitHub head. The controller also respects Git's native
locks and refuses conflicting work. If Git refuses during a fast-forward,
inspect `git status` before retrying. Keep release verification separate using
the release agent's deployed state and operating service version endpoints.

GitHub main having a merge and the primary checkout matching it are separate
facts: a `BLOCKED` sync never hides or undoes a successful merge.

## Owner manual merge fallback

Retired by [Issue #446](https://github.com/sir-radar/match-forge/issues/446).
The coding agent merges its validated PR, and the owner may merge with GitHub's **Merge pull request** button ([Merging](#merging)).
`make owner-merge` now only prints that policy; `make owner-merge-status PR=<number>`
still reads the record of a merge made earlier through the fallback.

## Pinned controller refresh

Not needed while the controller is stopped (Issue #446); no merge or release
waits for it. If the owner runs the controller again, refresh it from
a protected clone at merged main with the existing service account,
credentials and locked Python. The installer reads the GitHub main SHA,
stages its exact files, holds the lifecycle lock during launchd changes and
keeps an explicitly disabled job disabled. Use the installer command in
[Install and verify](ci.md#install-and-verify). Do not rerun settings setup
for a code refresh.

The installer and local-main sync accept `extensions.worktreeConfig` in the
shared repository config, so linked worktrees keep their own
`config.worktree`. The primary `.git/config.worktree` must be absent or have no
settings, and local includes, filters and URL rewrites still block. Errors name
the exact setting and file to fix.

For the first refresh from a controller without `reconcile.lock`, set or
retain the global `pause` and confirm any in-flight GitHub merge, branch
update or gate mutation has settled. Observe a completed paused reconciliation
or verify the outstanding changes on GitHub. Once the old process is drained,
pass `--legacy-drained` with the installer command as the service operator.
If an earlier merge could have completed, check its PR and GitHub main while
paused before proceeding. Remove a temporary pause only after verifying
the new pin. Preserve a pause that was already in place.

Run `make github-controller-status` from the primary checkout. Check that its
installed SHA matches the installer, launchd reports one PID with a fresh
heartbeat for that SHA, and reconciliation succeeds. Check local-main sync
separately. Confirm the release agent still reports the expected deployed SHA
and its API and web version probes agree. If launchd fails to load the pin,
keep delivery paused and check status and logs before retrying the refresh.
Application service controls do not restart this controller.

## One concern per branch

Implementation work should use a dedicated task branch unless the user explicitly requests otherwise.

Determine whether the current branch is:

```text
A. the correct existing task branch
B. the repository base branch
C. a branch for unrelated work
```

### Correct existing task branch

Continue on it.

Do not create a second branch merely for naming preference.

### Base branch

Create a dedicated task branch before committing implementation work.

Do not commit feature, fix, refactor, modelling, data, or migration work directly to the base branch unless explicitly requested.

### Unrelated branch

Do not mix tasks.

Create a new worktree for the task under the [one-worktree-per-task rule](#one-worktree-per-task) instead of switching the current checkout. Preserve uncommitted work and never stash it without authorization.

## Branch naming

Use the repository convention.

Where none exists, prefer:

```text
feat/<short-name>
fix/<short-name>
hotfix/<short-name>
refactor/<short-name>
perf/<short-name>
test/<short-name>
docs/<short-name>
chore/<short-name>
```

## Release declaration

Every ordinary PR adds one unique file at `infrastructure/release/operations/<id>.json`,
even when no post-deployment work is needed. Mother PRs and syncs carry one
declaration per merged change. Use the schema at
[`infrastructure/release/post-deployment-manifest.schema.json`](../infrastructure/release/post-deployment-manifest.schema.json).
For no follow-up, the declaration is `{"version":1,"classification":"NONE","operations":[]}`.
For required work, use a registered handler and the contract in
[post-deployment operations](operations/rollback-policy.md#post-deployment-operations).
The filename is the stable operation ID; there is no fixed `operation.json` file or generator. Create the declaration from the schema; use the exact `NONE` object above when no follow-up is needed.

Validate the exact committed base and head with
`python3 -m scripts.release_operations <base> <head>`. `make local-ci` runs the
release declaration checks for the PR delta, and CI and the release agent block a
missing, invalid or changed declaration. Keep merged declarations immutable.

## Before every commit

1. Review repository status.
2. Review the full task diff.
3. Review the staged diff.
4. Confirm every staged file belongs to the task.
5. Check new symbols for current consumers or explicit contract reasons.
6. Search for duplicate/superseded implementations.
7. Remove task-introduced dead or obsolete code.
8. Run configured lint, type, static-analysis, complexity, and unused-code checks.
9. Run `git diff --check`.
10. Run focused tests and relevant quality gates.
11. Check for secrets, local files, generated junk, temporary evidence, and debug artifacts.
12. Confirm the diff is the smallest complete implementation.

Do not knowingly commit failing work as complete.

Do not use `--no-verify` without authorization.

Prefer Conventional Commit subjects where consistent with repository practice.

Examples:

```text
feat(forecasting): add point-in-time match dataset
fix(backtest): prevent same-kickoff result leakage
test(calibration): cover chronological fit boundary
docs(governance): document baseline promotion contract
```

## Mandatory pre-PR self-review

Review the task requirements against the full diff and its normal entry points.
Check correctness, compatibility, duplicate or unused code, edge cases,
security, generated reports, and the tests that actually ran. Verify any
migrations, backfills, worker activation, provider and configuration changes,
deployment checks, and rollback dependencies. Identify missed requirements,
blockers, owner decisions and supported follow-up work. Fix implementation
blockers before opening a PR.

After focused verification and the initial review, commit the task. From its
dedicated worktree run:

```sh
uv run --locked python -m scripts.pr_delivery sync
```

This fetches the task's base (`main`, or its integration branch in integration
mode) once and merges its fetched SHA only when necessary.
If integration conflicts, resolve both sides deliberately, commit the
resolution, and rerun the affected tests. The saved synchronization record
allows resumption from the same fetched base. Retry a failed fetch or an actual
integration problem. Do not keep re-syncing after the PR is open; GitHub shows
a real conflict, which the author resolves by pushing a fix.

Review the resulting commit, including the integrated diff and changed behavior.
If the change adds or changes any migration or `.sql` file, run
`make migration-safety-check` on this integrated head and fix every failure
before opening or updating the PR; see
[backend engineering](backend-engineering.md#4-data-identity-and-persistence).
Record its base, head and result with the executed commands.
Write the assessment under the ignored `.local/pr-delivery/` directory using the
[versioned schema](../schemas/contracts/pr-self-review.schema.json). Use the
actual UTC review time, branch, head and fetched base. Name the agent and the
authenticated GitHub PR author. Record executed commands and their outcomes.
Use a stable kebab-case key per obligation. When an operational follow-up
matches a registered release operation, use its operation ID as the key and
`operation_id`. Separate severity from timing. Keep secrets out of all records.

```sh
uv run --locked python -m scripts.pr_delivery prepare .local/pr-delivery/review.json
uv run --locked python -m scripts.pr_delivery deliver   --title "$pr_title" --body-file .local/pr-delivery/pr-body.md
```

The prepare step validates the final head, base, trusted risk classification and
complete status. The deliver step pushes the branch, opens a ready PR and
publishes an immutable-format PR comment for the prepared assessment. No
additional model participates. Follow-up automation uses GitHub Issues.

If interrupted before prepare, leave the worktree, commits, reviewed evidence
and a short local handoff. If interrupted after prepare, confirm the same HEAD
and run deliver again. It resumes an existing open PR for the same branch.
The assessment records the agent's own review; it does not gate merging.
Re-publish a new assessment comment after an actual
manual conflict resolution or other material head change:

```sh
uv run --locked python -m scripts.pr_delivery publish "$pr_number" .local/pr-delivery/review.json
```

After a material revision, verify the affected behavior again and update the
PR description with the tests that ran. Avoid continual tracking or repeated
main synchronization after PR creation.

## Required completion state after a fresh push

Before final handoff:

```text
[ ] Intended task changes are committed.
[ ] No intended task changes remain unstaged.
[ ] No intended task changes remain staged but uncommitted.
[ ] The task branch is pushed.
[ ] The remote contains the final verified commit(s).
[ ] A pull request exists.
[ ] The pull request targets the correct base branch.
[ ] The title reflects the final change.
[ ] The body reflects the final diff.
[ ] Verification evidence is included.
[ ] The PR URL is available for handoff.
```

Unrelated pre-existing user changes may remain.

The requirement is:

```text
every fresh task-branch push
must have a reviewable pull request
```

not:

```text
the entire repository must be globally clean
```

## Delivery blockers

If commit, push, or PR creation is blocked by:

- authentication failure;
- missing remote;
- repository permissions;
- protected branch restrictions;
- unavailable GitHub tooling;
- unresolved conflicts;
- hooks/checks failing for reasons that cannot safely be fixed within task scope;
- unrelated dirty work that cannot safely be isolated;

then:

1. Complete every safe delivery step still possible.
2. Preserve all user work.
3. Report the exact failed command and error.
4. Report which delivery step remains incomplete.
5. Leave task changes in a recoverable, clearly identified branch state.

Do not describe the task as fully delivered when a required delivery step is blocked.

## Pull requests

For every fresh task-branch push:

1. Check whether a PR already exists for the branch.
2. Create a PR against the correct base branch when none exists; otherwise update the existing PR.
3. Ensure title and body describe the final diff.
4. Include actual verification commands and results.
5. Include contract/architecture impact where relevant.
6. Include limitations and out-of-scope work.
7. Update the PR body if later commits materially change the implementation.

Never generate a generic PR description from the task statement without inspecting the final implementation.

If PR creation is blocked after a fresh push, report the push and PR creation failure as a delivery blocker. Do not mark the task as delivered.

Use `docs/pr-template.md`.

## Merging

The coding agent merges its own validated PR with `make agent-merge PR=<n>`, which
checks the [delivery mode](#concurrent-agents) and runs `gh pr merge --merge`
([standing owner directive of 28 November 2026](evidence/owner-decision-agent-merge-2026-11-28.json),
superseding the owner-only merge of
[Issue #446](https://github.com/sir-radar/match-forge/issues/446)). It merges
only an exact head integrated with the latest `main` whose checks pass or whose
failures are shown to be pre-existing and unrelated; never with `--admin`, past
a conflict or a failing required check. It then verifies the deployment. The
owner may also merge with the **Merge pull request** button. No owner signature, passkey, review packet,
`make owner-approve`, `make pr-review-refresh`, `make ci-window` or running
GitHub controller is needed to merge. Those Make targets are retired and only
print this policy ([Issue #463](https://github.com/sir-radar/match-forge/issues/463));
AGENTS.md [Pull request delivery](../AGENTS.md#pull-request-delivery) is the
canonical statement for agents.

### Full-CI and targeted-CI pathways

An agent merges through one of two pathways (Issue #1252). Both share every gate
except the evidence: task ownership and route, the exact head containing current
`main`, the revalidation of ownership, no failing or pending hosted check, the
release declaration and migration checks the trusted runner applies, and the same
landing (`gh pr merge --merge --match-head-commit`). Neither starts CI on the
agent's behalf; each only reads signed evidence that its runner wrote.

| | Full CI | Targeted CI |
| --- | --- | --- |
| Evidence | `make local-ci BASE=<main> HEAD=<head>` | `make local-ci-targeted BASE=<main> HEAD=<head>` |
| Merge | `make agent-merge PR=<n>` | `make agent-merge-targeted PR=<n>` |
| Checks | Every job the classifier selects, with repository-wide format, lint, type, build and suite commands | The same selected jobs and test lists, with format, lint and type checks of the changed files only, `go vet`/`go test` of the changed packages, the architecture check and the focused integration lists |
| Failures | Accepted only when `main`'s signed baseline shows the same failure | None accepted |
| Eligibility | Every PR | Only a change the classifier can narrow: no full-scope reason, no `all` Python or focused integration selection, and no Rust, frontend, browser or serving job; anything else is `ineligible`, runs nothing and must use full CI. Mother PRs always use full CI |
| Recorded | `merged: #<n> <head> FULL_CI` on the task registration | `merged: #<n> <head> TARGETED_CI full_ci=NOT_RUN`, and the evidence itself says `full_ci: NOT_RUN` |

Targeted evidence is signed with the same key, bound to the same base and merge
tree, and kept in its own `evidence-targeted/` directory: it never satisfies
`make agent-merge` or seeds a full run's reuse, and full evidence never satisfies
`make agent-merge-targeted`. A new commit or a moved `main` changes the merge tree,
so earlier evidence is never found.

After either merge the same steps follow. The task registration records the
merge; the PR's worktrees and branches enter the
[worktree cleanup](operations/storage-lifecycle.md#deployed-and-abandoned-worktrees),
which retires them once the release is verified; and the release agent finds the
merge on `main` by itself and deploys it (there is no event to deliver). A rerun of
the same merge command after an interruption reports the merge, records it if it
was not recorded and resumes the cleanup; recording is idempotent and a failure to
record is reported without undoing the merge. A refused merge records nothing.

The `Protect main` ruleset keeps only native protections: no deletion, no
force push, changes through a PR (zero approvals, merge commits). GitHub's own
conflict detection still disables the button for a conflicting PR. No status
check is required, so a failing or missing optional check shows as
`UNSTABLE` but does not block merging. The `MatchForge delivery controller`
ruleset, which let only the GitHub App update `main`, is disabled, not deleted.
The `com.matchforge.ci-window-restore` LaunchAgent, which would have restored
`MatchForge Follow-Up Gate` and `Deterministic checks` on 1 December, is
unloaded. The release agent detects each merge on its own 60-second cycle and
deploys it without CI, an approval or a running controller
([Issue #448](https://github.com/sir-radar/match-forge/issues/448)). It still
blocks a release for a concrete safety failure, such as an understated
migration declaration, a missing backup or a failed health check.

Rollback (owner, Settings → Rules → Rulesets): re-enable `MatchForge delivery
controller` and add the `MatchForge Follow-Up Gate` status check back to
`Protect main`. This re-creates the controller dependency.

## Issue closure

A source Issue closes when the PR that completes it merges into `main`
([Issue #411](https://github.com/sir-radar/match-forge/issues/411)). GitHub does
this natively; no controller, workflow or extra step is involved.

- Write `Closes #N` (or `Fixes #N`, `Resolves #N`) for each Issue whose agreed
  scope and acceptance criteria this PR completes. Repeat the keyword for each
  Issue: `Closes #1, closes #2`. In `Closes #1 and #2` only #1 closes. A
  keyword closes even inside a code span, so quote past PRs without one.
- Write `Refs #N` for a partial step, an epic, an architecture decision, or an
  Issue that still needs activation, deployment or operating evidence. State the
  pending conditions next to it. `Refs`, `Tracks` and bare mentions never close
  anything. Do not move core acceptance criteria to a follow-up to close early.
- Never use a closing keyword for an Issue in another repository or for an
  App-owned obligation Issue (`<!-- matchforge-follow-up:v1 … -->`). Those close
  only with verified completion evidence through `scripts/pr_follow_ups.py`,
  which reads and changes App-owned obligation Issues only.
- After opening the PR, run `make issue-links-check PR=<number>` (or
  `BODY=<file>` before opening). It prints which Issues close on merge and which
  stay open, and fails on a missing, cross-repository or obligation link. It
  never writes to GitHub.

`make issue-closure-reconcile` is a bounded, rerunnable sweep of the most
recent merged PRs (`LIMIT`, default 200). Without `APPLY=1` it only reports.
With `APPLY=1` it closes an open Issue only when GitHub itself lists it as closed
by a PR merged into `main` and the native close did not happen, adding one audit
comment. It never reopens an Issue and skips one the owner reopened. Every
other open Issue a merged PR mentions is reported with its reason for review.
It uses the local `gh` login (or `GH_TOKEN`).

## Final handoff

Report at minimum:

```text
Branch: <branch>
Base branch: <base>
Final commit: <sha> <subject>
Push status: PUSHED | BLOCKED | EXPLICITLY_SKIPPED
PR: <url> | BLOCKED | EXPLICITLY_SKIPPED
Remaining task-related uncommitted changes: NONE | <details>
Unrelated preserved worktree changes: NONE | <details>
```

Also include, when applicable:

- changed modules;
- contract changes;
- tests added or updated;
- exact verification commands and results;
- migration/evaluation/artifact/reproduction evidence;
- known limitations;
- blockers and pre-existing failures.

Never claim a command ran unless it actually ran.
