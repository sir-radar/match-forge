#!/bin/sh
# Runs Docker Compose for this checkout's own project (scripts/compose-project.sh).
# Use it instead of `docker compose`: compose.yaml refuses to load without the
# project name this sets.
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
explicit=${MATCHFORGE_COMPOSE_PROJECT-}
if [ -f "$root/.env" ]; then
	set -a
	. "$root/.env"
	set +a
fi
# A name in .env would be copied into every worktree; only the caller sets one.
MATCHFORGE_COMPOSE_PROJECT=$explicit
. "$root/scripts/compose-project.sh"
matchforge_compose_env "$root"
. "$root/scripts/operating-env.sh"

# The operating database and Redis volumes are authoritative. Nothing run
# through this wrapper removes them; an operator who truly means to must do it
# by hand with Docker.
# Global options take values, so any removal word with any volume flag counts:
# refusing too much here is harmless, removing the volumes is not.
if [ "$MATCHFORGE_COMPOSE_PROJECT" = "$MATCHFORGE_OPERATING_COMPOSE_PROJECT" ]; then
	removes= volumes=
	for argument in "$@"; do
		case "$argument" in
			down | rm) removes=1 ;;
			-v | --volumes | --volumes=*) volumes=1 ;;
		esac
	done
	if [ -n "$removes" ] && [ -n "$volumes" ]; then
		printf 'compose: refusing to remove volumes of the operating project %s\n' "$MATCHFORGE_COMPOSE_PROJECT" >&2
		exit 1
	fi
fi

if [ "$matchforge_kind" = operating ] && [ "${MATCHFORGE_PITR_ARCHIVE:-}" = on ]; then
	# Set in the operating settings at PITR activation (docs/recovery.md). It stays set,
	# or the next `up` would recreate PostgreSQL without its archive.
	set -- --file "$root/infrastructure/pitr/compose.pitr.yaml" "$@"
fi
if [ "$matchforge_kind" = worktree ]; then
	# Slower idle healthchecks for disposable stacks (compose.worktree.yaml).
	set -- --file "$root/compose.worktree.yaml" "$@"
fi
exec docker compose --project-directory "$root" --file "$root/compose.yaml" --project-name "$MATCHFORGE_COMPOSE_PROJECT" "$@"
