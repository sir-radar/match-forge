# MatchForge instructions for Claude Code

@AGENTS.md

The shared workflow index is [docs/agents/README.md](docs/agents/README.md). Keep Claude-specific setup here only; project engineering rules belong in `AGENTS.md`.

In particular, follow the canonical policies loaded from `AGENTS.md`:

- **Reuse-first development ([AGENTS.md#reuse-first-development](AGENTS.md#reuse-first-development)):** Investigate the existing codebase across relevant subsystem boundaries before proposing or implementing any change; prefer reusing, extending, or consolidating existing functionality over creating new implementations; include a proportionate Existing Functionality and Reuse Assessment in task plans.
- **Shared MF dev container ([AGENTS.md#shared-mf-dev-container](AGENTS.md#shared-mf-dev-container)):** Always use the existing running `mf-dev` containers (`mf-dev-postgres-1`, `mf-dev-redis-1`) with per-worktree database and Redis namespace isolation (`make agent-start` / `make dev-services-status`). Never create individual agent containers or duplicate PostgreSQL/Redis services, never stop or delete `mf-dev` containers or volumes, restrict destructive database operations to verified task-owned resources, and include the required environment summary in development/testing task reports.
- **Database ownership-matrix registration ([AGENTS.md#database-ownership-matrix-registration](AGENTS.md#database-ownership-matrix-registration)):** Register every new migrated `football` table in `config/v3-ownership-matrix.json` in the same PR and changeset (and update on renames, removals, replacements, or writer changes), distinguish `matchforge_owner` object ownership from logical `writer` ownership, and pass `tests/test_v3_ownership_matrix.py`.
- **Release-operation declarations ([AGENTS.md#release-operation-declarations](AGENTS.md#release-operation-declarations)):** Add one uniquely named declaration at `infrastructure/release/operations/<id>.json` in every normal PR (including docs-only PRs; one per merged change in mother/sync PRs), use the exact `NONE` JSON when no post-deployment work is needed or a schema-valid `REQUIRED` declaration with registered handlers, treat merged declarations as immutable, and validate exact committed SHAs with `python3 -m scripts.release_operations <base> <head>` before opening a PR.
