# Sourced, not run. Names this checkout's Docker Compose project.
#
# football-forecasting is reserved for the operating stack: the primary checkout
# and the release copies, which are standalone clones.
#
# A linked worktree of the primary checkout uses the shared development servers,
# project mf-dev, with its own database and Redis namespace. `compose.sh up`
# provisions them (scripts/dev_services.py) and writes the settings to
# matchforge-dev.env in the worktree's Git directory; they are loaded here and
# replace whatever .env says. Until then the connection settings name a database
# that does not exist, so nothing reaches the operating one by accident.
#
# A dedicated stack, mf-wt-<folder>-<12 hex of SHA-256 of its physical path> with
# ports from the same hash, remains for verification checkouts of the local CI
# mirror, which must not share a server with anything else. A caller may also name
# a project (CI uses one per run), and a worktree whose .env sets its own ports and
# database declares MATCHFORGE_DEV_ISOLATED=true and keeps them.
#
# go/api/internal/storage/compose_project.go computes the same dedicated name; keep
# the two in step (tests/test_compose_isolation.py checks both).

MATCHFORGE_OPERATING_COMPOSE_PROJECT=football-forecasting
MATCHFORGE_DEV_COMPOSE_PROJECT=mf-dev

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

# Operating role URLs (V3 role split) never reach a worktree's processes.
matchforge_unset_role_urls() {
	for matchforge_url_name in $(env | sed -n 's/^\(MATCHFORGE_[A-Z0-9_]*_DATABASE_URL\)=.*/\1/p'); do
		unset "$matchforge_url_name"
	done
}

# Connection settings of a worktree on the shared development servers.
matchforge_shared_env() {
	POSTGRES_PORT=15432
	REDIS_PORT=16380
	POSTGRES_ADDR=127.0.0.1:$POSTGRES_PORT
	REDIS_ADDR=127.0.0.1:$REDIS_PORT
	POSTGRES_DB=mf_dev_run_make_up_first
	POSTGRES_USER=$POSTGRES_DB
	POSTGRES_PASSWORD=unprovisioned
	DATABASE_URL="postgresql://$POSTGRES_USER:$POSTGRES_PASSWORD@$POSTGRES_ADDR/$POSTGRES_DB?sslmode=disable"
	export POSTGRES_PORT REDIS_PORT POSTGRES_ADDR REDIS_ADDR
	export POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD DATABASE_URL
	if [ -f "$matchforge_git_dir/matchforge-dev.env" ]; then
		set -a
		. "$matchforge_git_dir/matchforge-dev.env"
		set +a
	fi
	matchforge_unset_role_urls
}

# A worktree that keeps its own settings must not keep the operating ones.
matchforge_refuse_operating_port() {
	matchforge_operating_port=$(sed -n 's/^POSTGRES_PORT=\([0-9]*\).*/\1/p' "${matchforge_common_dir%/.git}/.env" 2>/dev/null | tail -n 1)
	[ -n "$matchforge_operating_port" ] || return 0
	case "${POSTGRES_PORT:-} ${POSTGRES_ADDR:-} ${DATABASE_URL:-} " in
		"$matchforge_operating_port "* | *":$matchforge_operating_port "* | *":$matchforge_operating_port/"*)
			matchforge_compose_fail "this worktree's .env names the operating PostgreSQL port $matchforge_operating_port; remove MATCHFORGE_DEV_ISOLATED to use the shared development servers"
			return 1 ;;
	esac
}

# Exports MATCHFORGE_COMPOSE_PROJECT for the checkout at $1 (default: the
# current directory) and, in a linked worktree, its own connection settings.
matchforge_compose_env() {
	matchforge_root=$(cd "${1:-.}" && pwd -P) || return 1
	# Outside a Git checkout (an application restored from a recovery archive)
	# only a project the caller names explicitly is used.
	if [ -n "${MATCHFORGE_COMPOSE_PROJECT:-}" ] && ! git -C "$matchforge_root" rev-parse --git-dir >/dev/null 2>&1; then
		matchforge_kind=explicit
	else
		matchforge_kind=$(matchforge_checkout_kind "$matchforge_root") || return 1
		matchforge_git_dir=$(git -C "$matchforge_root" rev-parse --path-format=absolute --git-dir)
		matchforge_common_dir=$(git -C "$matchforge_root" rev-parse --path-format=absolute --git-common-dir)
	fi
	# An explicit name (CI uses one per run) is honoured, except the reserved one
	# outside the operating checkout.
	if [ -n "${MATCHFORGE_COMPOSE_PROJECT:-}" ]; then
		case "$MATCHFORGE_COMPOSE_PROJECT" in
			*[!a-z0-9_-]* | [!a-z0-9]*) matchforge_compose_fail "invalid project name $MATCHFORGE_COMPOSE_PROJECT"; return 1 ;;
		esac
	elif [ "$matchforge_kind" = operating ]; then
		MATCHFORGE_COMPOSE_PROJECT=$MATCHFORGE_OPERATING_COMPOSE_PROJECT
	elif [ "${MATCHFORGE_DEV_ISOLATED:-}" != true ] && [ "${matchforge_common_dir##*/}" = .git ]; then
		MATCHFORGE_COMPOSE_PROJECT=$MATCHFORGE_DEV_COMPOSE_PROJECT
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
	[ "$matchforge_kind" = worktree ] || return 0
	if [ "$MATCHFORGE_COMPOSE_PROJECT" = "$MATCHFORGE_DEV_COMPOSE_PROJECT" ]; then
		matchforge_shared_env
	elif [ "${MATCHFORGE_DEV_ISOLATED:-}" = true ]; then
		matchforge_refuse_operating_port
	else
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
		matchforge_unset_role_urls
	fi
}
