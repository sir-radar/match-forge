# MatchForge instructions for Antigravity

Read and follow the full root [AGENTS.md](AGENTS.md). It is the canonical engineering guide shared with other coding agents. Use [the agent workflow index](docs/agents/README.md) for the testing, environment, release and handoff procedures.

- Before implementation, run `make agent-status`, create a task worktree from the correct base, create its branch, and register there with `make agent-start TASK="<task>" SCOPE=single|multi`. Follow the printed delivery mode.
- Discover the existing `mf-dev` PostgreSQL and Redis services with `make dev-services-status`. `make agent-start` provisions this worktree's separate database and Redis namespace. Do not assume PostgreSQL is missing because `TEST_DATABASE_URL` is unset in your shell; the integration harness supplies it.
- Prefer `make local-ci` for change-aware PR verification. Use the existing focused Make targets in `docs/testing.md`; run `make local-ci-targeted` and `make agent-merge-targeted PR=<n>` only when the classifier says it is eligible.
- Every normal PR needs a uniquely named release declaration at `infrastructure/release/operations/<id>.json`; mother and sync PRs carry one per merged change. Use the established `NONE` declaration when no follow-up operation is needed. Never omit these artifacts.
- Finish the established PR and release handoff in `docs/git-delivery.md`; do not replace the repository's declaration or verification mechanisms.
