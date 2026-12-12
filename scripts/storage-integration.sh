#!/bin/sh

set -eu

FOOTBALL_PROJECT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
export FOOTBALL_PROJECT_ROOT
. "$FOOTBALL_PROJECT_ROOT/scripts/toolchain.sh"
cd "$FOOTBALL_PROJECT_ROOT"

shard=${INTEGRATION_SHARD:-all}
case "$shard" in
	all|storage|core|identity|recovery|live) ;;
	*) printf 'Unknown integration shard: %s\n' "$shard" >&2; exit 8 ;;
esac

set --
while read -r group test_file; do
	case "$group" in
		critical|feature|identity|recovery|live|storage) ;;
		*) printf 'Unknown integration test group: %s\n' "$group" >&2; exit 8 ;;
	esac
	case "$shard:$group" in
		all:*|storage:critical|storage:feature|storage:identity|storage:recovery|storage:storage|\
		core:critical|core:feature|identity:identity|recovery:recovery|live:live)
			# INTEGRATION_TESTS (ci_selection's focused list) keeps only affected tests.
			case " ${INTEGRATION_TESTS:-all} " in
				" all "|*" $test_file "*) set -- "$@" "$test_file" ;;
			esac ;;
	esac
done < scripts/storage-integration-tests.txt
focused=0
case "${INTEGRATION_TESTS:-all}" in all) ;; *) focused=1 ;; esac
[ "$#" -gt 0 ] || [ "$focused" -eq 1 ] || { printf 'Integration shard is empty: %s\n' "$shard" >&2; exit 8; }

# Before any database exists: the selected tests' build artifacts and tools.
./scripts/integration-preflight.sh "$@"

[ -f .env ] || { printf 'Missing .env\n' >&2; exit 8; }
. ./scripts/load-env.sh
: "${POSTGRES_USER:?Set POSTGRES_USER in .env}"
: "${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD in .env}"
: "${POSTGRES_PORT:?Set POSTGRES_PORT in .env}"

TEST_DATABASE="football_storage_test_$$"
DATABASE_CREATED=0
TEST_DATA_ROOT=

test_database_suffix=${TEST_DATABASE#football_storage_test_}
case "$test_database_suffix" in
	''|*[!0-9]*) printf 'Unsafe storage test database name: %s\n' "$TEST_DATABASE" >&2; exit 8 ;;
esac

cleanup() {
	# Drop databases tests created but an interrupted run never dropped, then the run's own.
	if [ -n "${MATCHFORGE_DISPOSABLE_DATABASE_TOKEN:-}" ]; then
		uv run python -m tests.integration.database_isolation sweep "$TEST_DATABASE_URL" || true
	fi
	if [ "$DATABASE_CREATED" -eq 1 ]; then
		./scripts/compose.sh exec -T postgres dropdb --if-exists --force -U "$POSTGRES_USER" "$TEST_DATABASE" >/dev/null 2>&1
	fi
	if [ -n "$TEST_DATA_ROOT" ]; then
		rm -rf "$TEST_DATA_ROOT"
	fi
}

trap cleanup EXIT HUP INT TERM

TEST_DATA_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/matchforge-storage-test.XXXXXX")

TEST_DATABASE_URL="postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@127.0.0.1:${POSTGRES_PORT}/$TEST_DATABASE?sslmode=disable"
export TEST_DATABASE_URL

if [ "${INTEGRATION_FRESH_MIGRATIONS:-0}" = 1 ]; then
	./scripts/compose.sh exec -T postgres createdb -U "$POSTGRES_USER" "$TEST_DATABASE"
	DATABASE_CREATED=1
	# Mark the new database disposable for this run and record the cluster's protected
	# identities. Every test connection is then checked by stable identity, not by name.
	isolation_exports=$(MATCHFORGE_TEST_OWNER_PID=$$ uv run python -m tests.integration.database_isolation prepare "$TEST_DATABASE_URL" "${DATABASE_URL:-}")
else
	ADMIN_URL="postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@127.0.0.1:${POSTGRES_PORT}/postgres?sslmode=disable"
	TEMPLATE_DB=$(uv run python -m tests.integration.database_isolation ensure-template "$ADMIN_URL" infrastructure/migrations)
	isolation_exports=$(MATCHFORGE_TEST_OWNER_PID=$$ uv run python -m tests.integration.database_isolation prepare-template "$ADMIN_URL" "$TEST_DATABASE" "$TEMPLATE_DB" "${DATABASE_URL:-}")
	DATABASE_CREATED=1
fi
set -a
eval "$isolation_exports"
set +a
DATABASE_URL="$TEST_DATABASE_URL"
export DATABASE_URL

if [ "${INTEGRATION_FRESH_MIGRATIONS:-0}" = 1 ]; then
	goose -dir infrastructure/migrations postgres "$TEST_DATABASE_URL" up
	goose -dir infrastructure/migrations postgres "$TEST_DATABASE_URL" up
fi
if [ "$#" -gt 0 ]; then
	[ "$focused" -eq 0 ] || printf 'Focused run: %s integration test file(s) in shard %s\n' "$#" "$shard"
	workers=${INTEGRATION_PYTEST_WORKERS:-${PYTEST_XDIST_AUTO_NUM_WORKERS:-2}}
	if [ "$shard" != live ] && [ "$#" -ge 4 ] && [ "$workers" -gt 1 ] 2>/dev/null; then
		if [ "$workers" -gt "$#" ]; then
			workers=$#
		fi
		worker_exports=$(uv run python -m tests.integration.database_isolation clone-workers "$TEST_DATABASE_URL" "$workers")
		set -a
		eval "$worker_exports"
		set +a
		MATCHFORGE_INTEGRATION_WORKER_DBS=1 DATABASE_URL="$TEST_DATABASE_URL" FOOTBALL_DATA_ROOT="$TEST_DATA_ROOT" \
		uv run pytest -q -n "$workers" --dist loadfile "$@"
	else
		DATABASE_URL="$TEST_DATABASE_URL" FOOTBALL_DATA_ROOT="$TEST_DATA_ROOT" \
		uv run pytest -q "$@"
	fi
else
	printf 'Focused run: no affected integration tests in shard %s; migrations applied\n' "$shard"
fi

uv run python -m tests.integration.database_isolation verify
# Full runs keep the Go storage tests; a focused run adds them when the plan sets
# GO_DATABASE_TESTS=1 (Go, migration or storage changes).
if { [ "$focused" -eq 0 ] || [ "${GO_DATABASE_TESTS:-0}" = 1 ]; } && { [ "$shard" = all ] || [ "$shard" = storage ] || [ "$shard" = core ]; }; then
	(cd go/api && TEST_REDIS_ADDR="${REDIS_ADDR:-}" go test ./internal/storage ./internal/app -run "TestDatabase|TestStorageDatabase|TestStorageAdmin|TestReadCacheRedis")
fi

printf 'Fresh-database migration and canonical storage invariants passed\n'
