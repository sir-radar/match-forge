#!/bin/sh
# Run in a disposable, networkless PostgreSQL 18 + pgBackRest image as postgres.
set -eu
test -f /.dockerenv
test "$(id -un)" = postgres
test "$(postgres --version | cut -d' ' -f3 | cut -d. -f1)" = 18
umask 077
work=$(mktemp -d /tmp/matchforge-pitr.XXXXXX)
cfg="$work/backrest.conf"
cleanup() {
    result=$?
    if [ "$result" -ne 0 ]; then
        for log in "$work/source.log" "$work/restore.log"; do
            if [ -f "$log" ]; then tail -15 "$log" >&2; fi
        done
    fi
    for directory in "$work/source" "$work/restore"; do
        if [ -f "$directory/postmaster.pid" ]; then
            pg_ctl -D "$directory" -m immediate -w stop >/dev/null
        fi
    done
}
trap cleanup EXIT
mkdir "$work/source-socket" "$work/restore-socket" "$work/repository"
password=$(head -c 48 /dev/urandom | base64 | tr -d '\n')
cat >"$cfg" <<CONFIG
[global]
repo1-path=$work/repository
repo1-cipher-type=aes-256-cbc
repo1-cipher-pass=$password
repo1-retention-full=2
expire-auto=n
archive-timeout=30
log-level-console=error

[rehearsal]
pg1-path=$work/source
pg1-port=55432
pg1-socket-path=$work/source-socket
CONFIG
unset password
backrest() { pgbackrest --config="$cfg" --stanza=rehearsal "$@"; }
source_sql() { psql -X -w -h "$work/source-socket" -p 55432 -U postgres -d postgres -v ON_ERROR_STOP=1 -Atqc "$1"; }
restore_sql() { psql -X -w -h "$work/restore-socket" -p 55433 -U postgres -d postgres -v ON_ERROR_STOP=1 -Atqc "$1"; }
initdb --no-sync --auth=trust -D "$work/source" >/dev/null
cat >>"$work/source/postgresql.conf" <<CONFIG
listen_addresses = ''
port = 55432
unix_socket_directories = '$work/source-socket'
archive_mode = on
archive_command = 'pgbackrest --config=$cfg --stanza=rehearsal archive-push %p'
CONFIG
pg_ctl -D "$work/source" -l "$work/source.log" -w start >/dev/null
backrest stanza-create
backrest check
source_sql "CREATE TABLE recovery_probe (id integer PRIMARY KEY); INSERT INTO recovery_probe VALUES (1);"
backrest --type=full backup
source_sql "INSERT INTO recovery_probe VALUES (2);"
source_sql "SELECT pg_create_restore_point('matchforge_before_delete');" >/dev/null
source_sql "DELETE FROM recovery_probe;"
source_sql "SELECT pg_switch_wal();" >/dev/null
backrest check
backrest verify
test "$(source_sql 'SELECT count(*) FROM recovery_probe')" = 0

start=$(date +%s)
backrest --pg1-path="$work/restore" --type=name --target=matchforge_before_delete \
    --target-action=promote restore
pg_ctl -D "$work/restore" -l "$work/restore.log" \
    -o "-p 55433 -c archive_mode=off -c unix_socket_directories=$work/restore-socket" \
    -w start >/dev/null
deadline=$((start + 120))
# pg_ctl can report ready while PostgreSQL is still accepting hot-standby reads.
until [ "$(restore_sql 'SELECT pg_is_in_recovery()')" = f ]; do
    test "$(date +%s)" -lt "$deadline"
    sleep 1
done
test "$(restore_sql "SELECT string_agg(id::text, ',' ORDER BY id) FROM recovery_probe")" = "1,2"
finish=$(date +%s)
postgres --version
pgbackrest version
printf 'PITR=PASS source_rows=0 restored_rows=1,2 restore_wall_seconds=%s repository_KiB=%s\n' \
    "$((finish - start))" "$(du -sk "$work/repository" | cut -f1)"
