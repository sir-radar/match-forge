# Sourced, not run, from the repository root: loads .env, then this checkout's
# Compose project and, in a linked worktree, its own ports and database URL.
matchforge_explicit=${MATCHFORGE_COMPOSE_PROJECT-}
set -a
. ./.env
set +a
# A name in .env would be copied into every worktree; only the caller sets one.
MATCHFORGE_COMPOSE_PROJECT=$matchforge_explicit
. ./scripts/compose-project.sh
matchforge_compose_env . && . ./scripts/operating-env.sh
