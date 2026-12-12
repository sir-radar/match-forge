#!/bin/sh
# Refuse to continue when DATABASE_URL has pending Goose migrations.
#
# Dev and sync targets call this instead of applying migrations. The release agent
# applies migrations to the operating database; `make migrate` is for development
# databases and refuses one that has the scoped roles.
set -eu

migrations_dir=${1:?usage: check-migrations-current.sh MIGRATIONS_DIR}
: "${DATABASE_URL:?Set DATABASE_URL in .env}"

# Goose prints the status table on stderr.
if ! status=$(goose -dir "$migrations_dir" postgres "$DATABASE_URL" status 2>&1); then
	printf '%s\n' "$status" >&2
	echo "error: could not read migration status for DATABASE_URL." >&2
	exit 1
fi

pending=$(printf '%s\n' "$status" | grep -E 'Pending[[:space:]]+--' || true)
if [ -n "$pending" ]; then
	{
		echo "error: DATABASE_URL has pending migrations; refusing to start."
		printf '%s\n' "$pending"
		echo
		echo "The release agent applies migrations to the operating database after their"
		echo "PR merges. For a development database, run:"
		echo
		echo "    make migrate"
		echo
		echo "Inspect the state with: make migration-status"
	} >&2
	exit 1
fi
