# CLAUDE.md

Guidance for Claude Code in this repository. [AGENTS.md](AGENTS.md) is the binding engineering guide and applies in full. This file adds Claude Code specifics and the rules for keeping documents consistent. If the two disagree, AGENTS.md wins; fix this file.

## What MatchForge is

A phase-gated football forecasting and simulation platform: Python for data and modelling, Rust for deterministic simulation, Go for serving and operations, SQL for schema, JSON Schema for cross-language contracts, Next.js for the web app. See [docs/architecture.md](docs/architecture.md).

## Which document wins

Highest first (this is AGENTS.md section 1; repeat nothing else from it here):

1. The repository owner's current instructions, then AGENTS.md.
2. Resolved owner decisions and decision events, [docs/project-status.json](docs/project-status.json), and the immutable evidence they cite.
3. ADRs, versioned contracts, schemas and migrations.
4. [PLAN.md](PLAN.md) and its follow-on roadmaps: the [post-redesign F0–F11 plan](MatchForge_Post_Redesign_Extensible_Football_Product_Implementation_Plan_v2_2026-11-09.md) and the [unified architecture investigation](docs/architecture/unified-redesign-2026-11-10/README.md).
5. Other repository documentation, then research proposals.

The original 21 September plan is archived in [docs/references/supplied-plan-2026-09-21.md](docs/references/supplied-plan-2026-09-21.md) and kept locally as the git-ignored `PLAN.OLD.md`. It is comparison material, not a second authority. A roadmap never authorizes work and never overrides a newer owner decision.

## Where each fact lives

Keep one owner per fact. Change the owner first, then the documents that summarize it.

| Fact                                           | Owner                                                               | Summaries to update afterwards                                    |
| ---------------------------------------------- | ------------------------------------------------------------------- | ----------------------------------------------------------------- |
| Gate, route, programme and authorization state | `docs/project-status.json` and the owner-decision evidence it lists | `docs/status/current-state.md`, then PLAN.md "Where things stand" |
| Sequence, invariants, gate definitions         | PLAN.md                                                             | `docs/README.md`                                                  |
| Engineering rules                              | AGENTS.md and `docs/*-engineering.md`                               | This file only if the authority order changes                     |
| Public API fields                              | `docs/api/openapi.yaml`                                             | `docs/frontend/api-requirements.md`                               |
| Provider access and acquisition                | `docs/source-acquisition.md`                                        | README and PLAN.md banners that link to it                        |
| Which docs exist                               | `docs/README.md`                                                    | none; add every new document to it                                |

## Do not edit these to make them agree

They record what was true on a date. If a later fact differs, record it in a new file or in the current-state docs.

- `docs/evidence/**` and `docs/governance/decision-events/**`
- Dated reports: `docs/*_REPORT.md`, `docs/MVP-*.md`, `docs/V4_*.md`
- `docs/references/**`

Present-tense wording inside a dated log (for example "now awaits an owner decision") describes that date. Mark the log as history and put current wording in the current-state section instead.

## Consistency checklist for documentation changes

1. Check each status claim against `docs/project-status.json`, not against another prose document.
2. Use the repository's exact identifiers for routes, decisions and statuses (`TERMINAL_FAIL_RUST_PARITY`, not a paraphrase).
3. Do not describe a proposal as approved, or an authorized protocol-scoped run as production enablement. Rust is the standing example: `rust_simulation_authorized` is `false`, while frozen V3–V5 Rust builds ran as evaluation evidence.
4. Add new documents to `docs/README.md` and link them from the document that owns their topic.
   Prefer a section in an existing document to a new file. When a feature is finished, retire its temporary documents in the same PR (AGENTS.md, Documentation lifecycle).
5. Relative links and anchors must resolve. `make docs-check` checks every maintained document.
6. Do not edit `docs/project-status.json` by hand to match prose; it needs an owner decision and `make project-status-check`.
7. Keep to one concern per commit and describe the inconsistency in the message.

For prose-only changes follow AGENTS.md section 12: review the diff and run `git diff --check` and `make docs-check`. Skip `make check` and integration unless a code, schema or status file changed.

## Working in this checkout

- `.env`, `CURRENT_TASK*.md`, `TASKS_TO_CONTINUE.md` and `PLAN.OLD.md` are git-ignored local files. Never commit them, and never put secrets or local paths from them into tracked files.
- Use the Edit tool for single changes and avoid `sed -i`; it behaves differently on macOS.
- Set up [automatic cleanup for temporary dumps and backups](AGENTS.md#clean-up-temporary-dumps-and-backups) before creating them so they are deleted after their last use, including after failed runs.
- Run tests, builds, integration suites, migrations and other long commands under AGENTS.md "Long-running commands": Bash with `run_in_background: true`, output in `.local/logs/` or the task-output file, then wait for the completion notification without `sleep` or polling. Report exit status, counts, duration and failures only. Subagent and session briefs must require the same.
- Before implementing, run `make agent-status`, then `make agent-start TASK="<task>"` inside the task's worktree (never the primary checkout), and follow the printed mode ([Concurrent agents](docs/git-delivery.md#concurrent-agents)): every single-PR or unknown-scope task is `PRIMARY` and delivers one verified PR into `main` with `make agent-merge PR=<n>` (`make agent-ready PR=<n>` marks it ready). Only a multi-PR programme competing with the primary programme is `INTEGRATION`: child PRs into its integration branch and a mother PR that needs the owner's `integration-authorized` label. `PENDING` means ownership is unconfirmed: work locally, deliver nothing, and rerun any agent command to recheck.
- Start every new task in its own worktree detached from the task's base (`make agent-base`; `git worktree add --detach .local/worktrees/<task> origin/<base>`), never in the primary checkout. Create a task branch in it (for example `docs/<topic>`) before the first commit. Commit each logical stage separately, push, and open a PR following [docs/git-delivery.md](docs/git-delivery.md) and [docs/pr-template.md](docs/pr-template.md).
- Reasoning effort follows [the effort policy](docs/engineering/model-routing.md#reasoning-effort), which the project hooks enforce. Delegate status, CI and deployment checks to `mf-ops-monitor` instead of reasoning about them here, pick the `mf-*` subagent that matches the work, and switch this session's effort for the rest of a turn with the `effort-<level>` skills at task boundaries. You may pass the Agent tool's `effort` when the work needs a level other than the subagent's default; the hook enforces risk floors.
- Ask the owner only in the cases listed in [AGENTS.md, Autonomous execution](AGENTS.md#autonomous-execution). Do not ask for facts the repository already holds.
- Merge your own validated PR with `make agent-merge PR=<n>` (the hook blocks raw `gh pr merge`), then verify the deployment ([AGENTS.md, Pull request delivery](AGENTS.md#pull-request-delivery)). Do not ask the owner to merge.
- Finish a phase gate or Wayfinder map by reporting the result and stopping, unless a standing owner authorization covers the next phase. The V3 programme (#575) has one: pick the next eligible phase yourself and continue in its dependency order, recording each checkpoint in `CURRENT_TASK_STATUS.md` and #575. Never end a turn by asking which phase to start, whether to merge or deploy, or whether to continue.

## Token Efficiency and Execution Rules

- Do not use subagents.
- Limit active context to 400,000 tokens where supported. Compact proactively and preserve essential execution state.
- Resume rather than restart. Reuse existing implementations, investigations, evidence and checkpoints.
- Implement only outstanding requirements.
- Use targeted searches and file reads. Avoid repeated repository scans and rereading unchanged files.
- Reuse existing architecture, contracts, utilities and infrastructure.
- Prioritize end-to-end and real PostgreSQL integration tests over excessive unit testing. Run focused regressions and required broader acceptance checks.
- Do not repeat successful verification unless relevant code, dependencies or execution conditions change.
- Summarize logs, test outputs and investigations. Avoid verbose tool output.
- Keep documentation, PR descriptions, commits and progress reports concise.
- Maintain a compact, authoritative `CURRENT_TASK_STATUS.md` checkpoint.
- After merging a PR, immediately proceed to the next eligible task without waiting for or continuously monitoring deployment.
- Collect production evidence only when required for activation, safety or acceptance.
- Continue independent eligible work when another task is blocked.
- Do not request redundant approvals for already authorized actions.
- Avoid unnecessary alternative implementations, speculative refactoring and parallel architectures.
- Follow the shortest safely executable critical path.
- Never sacrifice correctness, data integrity, security, required verification or permanent recurrence prevention for token efficiency.
- Automatic post-merge cleanup: Immediately after confirming a successful PR merge, delete its associated Git worktree, obsolete local branch, task-specific Docker containers, temporary databases, and redundant temporary artifacts. Preserve unmerged work, shared infrastructure, persistent data, and required verification evidence. Do not accumulate unused execution environments or defer cleanup unnecessarily.

# Mandatory Finding-to-Resolution Accountability

Every agent must durably record all discovered defects, bottlenecks, architectural weaknesses, edge cases and incomplete requirements in the existing task or programme register.

For every finding, record:

- Root cause, supporting evidence and system-wide impact.
- Required corrective action and recurrence-prevention mechanism.
- Owning task, implementation PR, regression tests and dependencies.
- Implementation, deployment and production-verification status.
- Remaining blockers and recovery path.

Automatically implement safely actionable findings within the current authorized scope. Register out-of-scope findings as linked actionable tasks without losing them.

Resume unresolved findings from durable checkpoints across sessions and agents. Avoid duplicate investigations, tickets and implementations.

Do not consider a finding resolved merely because it was documented, a fix was proposed, tests passed or a PR merged. Closure requires verified effectiveness in the applicable environment and actual production remediation where necessary.

Before completing any programme, reconcile all findings against their implementation and verification evidence. No finding may silently disappear, remain indefinitely deferred or exist solely in conversation logs.

Reuse existing GitHub issues, execution registers and checkpoint mechanisms. Do not introduce unnecessary tracking infrastructure.
