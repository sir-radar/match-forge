# Sourced, not run, after scripts/compose-project.sh's matchforge_compose_env.
# The operating PostgreSQL credentials live outside every checkout, in an
# owner-only file (scripts/operating_access.py). Only the operating checkout and
# the release copies load it; a linked worktree never does, so a copied .env and
# a worktree's tools cannot reach the operating database by accident.
matchforge_operating_secrets() {
	[ "${matchforge_kind:-}" = operating ] || return 0
	matchforge_operating_file=${MATCHFORGE_OPERATING_ENV:-}
	if [ -z "$matchforge_operating_file" ]; then
		[ -n "${HOME:-}" ] || return 0
		matchforge_operating_file=$HOME/.config/matchforge/operating.env
	fi
	[ -f "$matchforge_operating_file" ] || return 0
	set -a
	. "$matchforge_operating_file"
	set +a
}
matchforge_operating_secrets
