# Agent workflow index

This page points coding agents to MatchForge's shared instructions and the existing workflows they must use.

## Shared instructions and discovery

| Agent | Entry point | How it loads the shared guide |
| --- | --- | --- |
| Antigravity | Root `GEMINI.md` and `AGENTS.md` | Antigravity automatically loads both as workspace rules. Root files are always active; no `.agents/rules` frontmatter is needed. See [Antigravity Rules](https://antigravity.google/docs/rules/). |
| Claude Code | Root `CLAUDE.md` | The supported `@AGENTS.md` import loads the canonical guide into Claude's context. Use `/context all` to inspect loaded files. See [Claude Code memory](https://code.claude.com/docs/en/memory). |
| Other compatible agents | Root `AGENTS.md` | Read the shared guide before editing. |

Tracked root instruction files are present in each fresh Git worktree. Do not depend on ignored local instruction or skill files as shared project guidance. `.claude/settings.json` also contains Claude Code session and tool hooks for task registration and operating-database access.

## Start a task

1. Read `AGENTS.md` and this index. Check `make agent-status` for current registrations and delivery modes.
2. Before proposing or implementing code changes, follow [Reuse-first development](../../AGENTS.md#reuse-first-development) (investigate existing implementations across subsystems, prefer reuse/extension/consolidation, and include a proportionate Existing Functionality and Reuse Assessment in task plans).
3. Follow [one worktree per task](../git-delivery.md#one-worktree-per-task): create a detached worktree from the correct base, then create a task branch there.
4. Run `make agent-start TASK="<task>" SCOPE=single|multi` in that worktree before implementation. It records the task and provisions that worktree's development database and Redis namespace on the shared `mf-dev` containers. Follow its printed delivery mode and [concurrent agent workflow](../git-delivery.md#concurrent-agents).

## Focused testing

Use [Testing and Verification](../testing.md#preferred-agent-verification-commands) for the exact command table. The default PR check is `make local-ci` with no arguments. It integrates the current base and selects affected tests and quality checks. The [CI guide](../ci.md#focused-integration-verification) explains its selection and reuse behavior.

## Development PostgreSQL and Redis

The [README Compose projects section](../../README.md#compose-projects) describes the actual services and database isolation. All agents must follow [Shared MF dev container](../../AGENTS.md#shared-mf-dev-container): use the existing running `mf-dev` containers (`mf-dev-postgres-1` on `127.0.0.1:15432` and `mf-dev-redis-1` on `127.0.0.1:16380`) with a separate per-worktree PostgreSQL database, non-superuser role, and Redis namespace (`mf:<id>:*`). `make agent-start` calls `make up`; `make dev-services-status` shows service health and worktree database ownership. `make dev-reset` recreates only the current worktree's database and clears its Redis namespace.

Never create per-task containers or duplicate PostgreSQL/Redis stacks, never stop, recreate, or delete `mf-dev` containers or volumes, and restrict destructive database operations to verified task-owned resources. If `mf-dev` is stopped or unhealthy, diagnose via `make dev-services-status` and `docker logs` and report rather than creating replacement containers. Development and testing task reports must briefly summarize `mf-dev` status, reused services, worktree isolation, confirmation that no new containers were created, and cleanup.

Connection settings are kept in `matchforge-dev.env` in the worktree's Git directory and loaded by `scripts/compose-project.sh` and `scripts/load-env.sh`. Use repository Make targets to load them; do not print or commit the file. PR verification uses its own isolated CI checkout and disposable databases. Its harness sets `TEST_DATABASE_URL` for the test process, so an unset interactive-shell variable is expected. See [database isolation](../testing.md#database-isolation).

Do not start another PostgreSQL or Redis service to work around a missing shell variable. Do not point tests at the operating database or any worktree development database. The guarded integration harness creates and cleans its own disposable target, which can use the existing development service without touching another worktree database.

## Release and PR handoff

Every normal PR includes one uniquely named declaration at `infrastructure/release/operations/<id>.json`; mother and sync PRs include one for each merged change. The schema is [`post-deployment-manifest.schema.json`](../../infrastructure/release/post-deployment-manifest.schema.json); the canonical procedure and `NONE` example are in [post-deployment operations](../operations/rollback-policy.md#post-deployment-operations). There is no fixed filename called `operation.json` or declaration generator: create `<id>.json` under the existing directory. Copy the `NONE` example for no follow-up; for `REQUIRED`, use the schema and a handler already registered in the release code.

After committing the declaration, validate the exact base and head with `python3 -m scripts.release_operations <base> <head>`. `make local-ci` runs the release checks for the PR delta; CI and the release agent also reject missing or invalid declarations. For the targeted pathway, run `make local-ci-targeted` only when eligible, then use `make agent-merge-targeted PR=<n>` as described in [Git delivery](../git-delivery.md#full-ci-and-targeted-ci-pathways). That merge command consumes signed evidence; it does not run tests on the agent's behalf.

## Reference documents

| Topic | Canonical source |
| --- | --- |
| Architecture and language boundaries | [Architecture](../architecture.md), [backend engineering](../backend-engineering.md), [frontend engineering](../frontend-engineering.md) |
| Testing and migrations | [Testing guide](../testing.md), [migration rules](../backend-engineering.md#4-data-identity-and-persistence) |
| Worktrees, registration, PRs and release handoff | [Git delivery](../git-delivery.md), [PR template](../pr-template.md), [review checklist](../review-checklist.md) |
| Release declaration schema and lifecycle | [Post-deployment operations](../operations/rollback-policy.md#post-deployment-operations), [JSON Schema](../../infrastructure/release/post-deployment-manifest.schema.json) |
| Deployed worktree cleanup | [Storage lifecycle](../operations/storage-lifecycle.md#deployed-and-abandoned-worktrees) |
