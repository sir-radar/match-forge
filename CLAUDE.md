# MatchForge instructions for Claude Code

@AGENTS.md

The shared workflow index is [docs/agents/README.md](docs/agents/README.md). Keep Claude-specific setup here only; project engineering rules belong in `AGENTS.md`.

In particular, follow the canonical policies loaded from `AGENTS.md`:

- **Reuse-first development ([AGENTS.md#reuse-first-development](AGENTS.md#reuse-first-development)):** Investigate the existing codebase across relevant subsystem boundaries before proposing or implementing any change; prefer reusing, extending, or consolidating existing functionality over creating new implementations; include a proportionate Existing Functionality and Reuse Assessment in task plans.
- **Shared MF dev container ([AGENTS.md#shared-mf-dev-container](AGENTS.md#shared-mf-dev-container)):** Always use the existing running `mf-dev` containers (`mf-dev-postgres-1`, `mf-dev-redis-1`) with per-worktree database and Redis namespace isolation (`make agent-start` / `make dev-services-status`). Never create individual agent containers or duplicate PostgreSQL/Redis services, never stop or delete `mf-dev` containers or volumes, restrict destructive database operations to verified task-owned resources, and include the required environment summary in development/testing task reports.
