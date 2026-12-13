# Sourced, not run, from the repository root: loads .env, then this checkout's
# Compose project and, in a linked worktree, its own database, Redis namespace and ports.
# A missing .env is not an error here: a worktree needs none for its database, and
# callers check the variables they require.
matchforge_explicit=${MATCHFORGE_COMPOSE_PROJECT-}
set -a
[ ! -f .env ] || . ./.env
set +a
# A name in .env would be copied into every worktree; only the caller sets one.
MATCHFORGE_COMPOSE_PROJECT=$matchforge_explicit
. ./scripts/compose-project.sh
matchforge_compose_env . && . ./scripts/operating-env.sh
