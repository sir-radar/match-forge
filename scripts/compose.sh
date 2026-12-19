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

if [ "$MATCHFORGE_COMPOSE_PROJECT" = "$MATCHFORGE_DEV_COMPOSE_PROJECT" ]; then
	# The shared development servers serve every worktree, so one worktree never
	# stops, recreates or removes them: up provisions its own database and Redis
	# namespace, and down --volumes drops only those.
	for argument in "$@"; do
		case "$argument" in -*) ;; *) command=$argument; break ;; esac
	done
	case "${command:-}" in
		up) exec python3 "$root/scripts/dev_services.py" up ;;
		down)
			case " $* " in
				*" -v "* | *" --volumes "* | *" --volumes=true "*) exec python3 "$root/scripts/dev_services.py" release ;;
			esac
			echo "compose: the development servers are shared and stay running; make clean drops this worktree's database" >&2
			exit 0 ;;
		exec | ps | logs | port | top | config | images | pull) ;;
		*)
			echo "compose: '${command:-}' would affect every worktree on the shared development servers; use make dev-services-status or make dev-services-restart" >&2
			exit 1 ;;
	esac
	if [ "$matchforge_kind" = explicit ]; then
		# An application restored from a recovery archive has no Git folder to find the
		# servers' state from, so its caller names that too.
		state=${MATCHFORGE_DEV_SERVICES_STATE:?outside a Git checkout, name the shared development servers state folder}
	else
		python3 "$root/scripts/dev_services.py" files
		state=$(git -C "$root" rev-parse --path-format=absolute --git-common-dir)
		state=${state%/.git}/.local/dev-services
	fi
	exec "$root/scripts/dev-compose.sh" "$state" "$MATCHFORGE_DEV_COMPOSE_PROJECT" "$@"
fi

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

if [ "$MATCHFORGE_COMPOSE_PROJECT" = "$MATCHFORGE_OPERATING_COMPOSE_PROJECT" ] && [ "${MATCHFORGE_PITR_ARCHIVE:-}" = on ]; then
	# Set in the operating settings at PITR activation (docs/recovery.md). It stays set,
	# or the next `up` would recreate PostgreSQL without its archive.
	set -- --file "$root/infrastructure/pitr/compose.pitr.yaml" "$@"
fi
if [ "$matchforge_kind" = worktree ]; then
	# Slower idle healthchecks for dedicated stacks (compose.worktree.yaml).
	set -- --file "$root/compose.worktree.yaml" "$@"
fi
exec docker compose --project-directory "$root" --file "$root/compose.yaml" --project-name "$MATCHFORGE_COMPOSE_PROJECT" "$@"
