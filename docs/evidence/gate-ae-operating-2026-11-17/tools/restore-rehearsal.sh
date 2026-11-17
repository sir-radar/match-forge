#!/bin/sh
# Full restore of before-apply.dump into a network-isolated PostgreSQL 18.6 container.
set -eu
D=$(cd "$(dirname "$0")" && pwd)
N=matchforge-gate-ae-restore
docker rm -f $N >/dev/null 2>&1 || true
docker run -d --name $N --network none -e POSTGRES_USER=football -e POSTGRES_DB=football \
  -e POSTGRES_HOST_AUTH_METHOD=trust -v "$D":/evidence:ro postgres:18.6-bookworm \
  -c max_wal_size=8GB -c fsync=off -c synchronous_commit=off >/dev/null
until docker exec $N pg_isready -U football -q; do sleep 2; done; sleep 3
until docker exec $N pg_isready -U football -q; do sleep 2; done
date -u +%FT%TZ > "$D/restore_started"
docker exec $N sh -c "cd /evidence && sha256sum before-apply.dump" > "$D/restore-sha.txt"
docker exec $N pg_restore -U football -d football --no-owner -j 6 /evidence/before-apply.dump > "$D/restore.log" 2>&1 || echo "pg_restore exit $?" >> "$D/restore.log"
date -u +%FT%TZ > "$D/restore_finished"
Q="select n.nspname||'.'||c.relname from pg_class c join pg_namespace n on n.oid=c.relnamespace where c.relkind='r' and n.nspname not in ('pg_catalog','information_schema') order by 1"
docker exec $N psql -U football -d football -Atc "$Q" > "$D/restore-tables.txt"
docker exec football-forecasting-postgres-1 psql -U football -d football -Atc "$Q" > "$D/operating-tables.txt"
docker exec $N psql -U football -d football -Atc "select max(version_id) from goose_db_version where is_applied" > "$D/restore-migration.txt"
docker exec $N psql -U football -d football -At -F '|' -f /evidence/census.sql > "$D/restore-census.txt" 2>&1
echo done
