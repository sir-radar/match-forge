# Sourced, not run. Names this checkout's Docker Compose project.
#
# football-forecasting is reserved for the operating stack: the primary checkout
# and the release copies, which are standalone clones. Every linked worktree gets
# its own project, mf-wt-<folder>-<12 hex of SHA-256 of its physical path>, so a
# `compose up`, `down` or `down --volumes` there can never recreate, stop or
# remove the operating PostgreSQL and Redis containers or their volumes.
#
# A linked worktree also gets ports derived from the same hash, and DATABASE_URL,
# POSTGRES_ADDR and REDIS_ADDR are rewritten to them, so its tools talk to its own
# stack. A worktree whose .env already sets its own ports and database declares
# MATCHFORGE_DEV_ISOLATED=true and keeps them; its project name is still its own.
#
# go/api/internal/storage/compose_project.go computes the same name; keep the two
# in step (tests/test_compose_isolation.py checks both).

MATCHFORGE_OPERATING_COMPOSE_PROJECT=football-forecasting

matchforge_compose_fail() {
	printf 'compose: %s\n' "$1" >&2
	return 1
}

# Prints "operating" or "worktree"; fails when the folder is not a Git checkout,
# because then nothing proves which stack it may own.
matchforge_checkout_kind() {
	matchforge_git_dir=$(git -C "$1" rev-parse --path-format=absolute --git-dir 2>/dev/null) &&
		matchforge_common_dir=$(git -C "$1" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) ||
		{ matchforge_compose_fail "$1 is not a Git checkout; cannot tell which Compose project it owns"; return 1; }
	if [ "$matchforge_git_dir" = "$matchforge_common_dir" ]; then
		echo operating
	else
		echo worktree
	fi
}

matchforge_worktree_hash() {
	printf '%s' "$1" | shasum -a 256 | cut -c1-12
}

matchforge_worktree_project() {
	matchforge_slug=$(basename "$1" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9\n' '-' | cut -c1-24)
	printf 'mf-wt-%s-%s\n' "$matchforge_slug" "$(matchforge_worktree_hash "$1")"
}

# Exports MATCHFORGE_COMPOSE_PROJECT for the checkout at $1 (default: the
# current directory) and, in a linked worktree, its own ports and connection URLs.
matchforge_compose_env() {
	matchforge_root=$(cd "${1:-.}" && pwd -P) || return 1
	# Outside a Git checkout (an application restored from a recovery archive)
	# only a project the caller names explicitly is used.
	if [ -n "${MATCHFORGE_COMPOSE_PROJECT:-}" ] && ! git -C "$matchforge_root" rev-parse --git-dir >/dev/null 2>&1; then
		matchforge_kind=explicit
	else
		matchforge_kind=$(matchforge_checkout_kind "$matchforge_root") || return 1
	fi
	# An explicit name (CI uses one per run) is honoured, except the reserved one
	# outside the operating checkout.
	if [ -n "${MATCHFORGE_COMPOSE_PROJECT:-}" ]; then
		case "$MATCHFORGE_COMPOSE_PROJECT" in
			*[!a-z0-9_-]* | [!a-z0-9]*) matchforge_compose_fail "invalid project name $MATCHFORGE_COMPOSE_PROJECT"; return 1 ;;
		esac
	elif [ "$matchforge_kind" = operating ]; then
		MATCHFORGE_COMPOSE_PROJECT=$MATCHFORGE_OPERATING_COMPOSE_PROJECT
	else
		MATCHFORGE_COMPOSE_PROJECT=$(matchforge_worktree_project "$matchforge_root")
	fi
	if [ "$matchforge_kind" = worktree ] && [ "$MATCHFORGE_COMPOSE_PROJECT" = "$MATCHFORGE_OPERATING_COMPOSE_PROJECT" ]; then
		matchforge_compose_fail "$MATCHFORGE_OPERATING_COMPOSE_PROJECT is reserved for the operating stack; a worktree cannot use it"
		return 1
	fi
	export MATCHFORGE_COMPOSE_PROJECT
	# Compose would otherwise prefer these over the name above.
	unset COMPOSE_PROJECT_NAME
	if [ "$matchforge_kind" = worktree ] && [ "${MATCHFORGE_DEV_ISOLATED:-}" != true ]; then
		matchforge_slot=$(( $(printf '%d' "0x$(matchforge_worktree_hash "$matchforge_root" | cut -c1-6)") % 14000 ))
		POSTGRES_PORT=$((20000 + 2 * matchforge_slot))
		REDIS_PORT=$((POSTGRES_PORT + 1))
		POSTGRES_ADDR=127.0.0.1:$POSTGRES_PORT
		REDIS_ADDR=127.0.0.1:$REDIS_PORT
		export POSTGRES_PORT REDIS_PORT POSTGRES_ADDR REDIS_ADDR
		if [ -n "${DATABASE_URL:-}" ]; then
			DATABASE_URL=$(printf '%s\n' "$DATABASE_URL" | sed "s#@[^/@]*/#@127.0.0.1:$POSTGRES_PORT/#")
			export DATABASE_URL
		fi
		# Operating role URLs (V3 role split) never reach a worktree's processes.
		for matchforge_url_name in $(env | sed -n 's/^\(MATCHFORGE_[A-Z0-9_]*_DATABASE_URL\)=.*/\1/p'); do
			unset "$matchforge_url_name"
		done
	fi
}
