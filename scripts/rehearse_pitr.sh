#!/bin/sh
# Run in a disposable, networkless PostgreSQL 18 + pgBackRest image as postgres.
set -eu
test -f /.dockerenv
test "$(id -un)" = postgres
test "$(postgres --version | cut -d' ' -f3 | cut -d. -f1)" = 18
case ${1:-} in
    ''|--retention) ;;
    *) exit 2 ;;
esac
umask 077
work=$(mktemp -d /tmp/matchforge-pitr.XXXXXX)
cfg="$work/backrest.conf"
cleanup() {
    result=$?
    if [ "$result" -ne 0 ]; then
        for log in "$work/source.log" "$work"/restore-*.log; do
            if [ -f "$log" ]; then tail -15 "$log" >&2; fi
        done
    fi
    for directory in "$work/source" "$work"/restore-*/; do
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


restore_probe() {
    restore_dir=$(mktemp -d "$work/restore-$1.XXXXXX")
    restore_target=$1
    expected_rows=$2
    shift 2
    started=$(date +%s)
    backrest --pg1-path="$restore_dir" --type=name --target="$restore_target"         --target-action=promote "$@" restore
    for option in "$@"; do
        case "$option" in
            --repo1-path=*) grep -F "${option#*=}" "$restore_dir/postgresql.auto.conf" >/dev/null ;;
        esac
    done
    pg_ctl -D "$restore_dir" -l "$restore_dir.log"         -o "-p 55433 -c archive_mode=off -c unix_socket_directories=$work/restore-socket"         -w start >/dev/null
    deadline=$((started + 120))
    # pg_ctl can report ready while PostgreSQL is still accepting hot-standby reads.
    until [ "$(restore_sql 'SELECT pg_is_in_recovery()')" = f ]; do
        test "$(date +%s)" -lt "$deadline"
        sleep 1
    done
    test "$(restore_sql "SELECT string_agg(id::text, ',' ORDER BY id) FROM recovery_probe")" = "$expected_rows"
    finished=$(date +%s)
    printf 'target=%s restored_rows=%s restore_wall_seconds=%s\n'         "$restore_target" "$expected_rows" "$((finished - started))"
    pg_ctl -D "$restore_dir" -m fast -w stop >/dev/null
}

restore_probe matchforge_before_delete 1,2
postgres --version
pgbackrest version
printf 'PITR=PASS source_rows=0 repository_KiB=%s\n' "$(du -sk "$work/repository" | cut -f1)"

if [ "${1:-}" != --retention ]; then
    exit 0
fi

backup_labels() { backrest info | awk '/full backup:/ { print $3 }'; }

first=$(backup_labels)
backrest --type=full backup
source_sql "INSERT INTO recovery_probe VALUES (3);"
middle_wal=$(source_sql "SELECT pg_walfile_name(pg_create_restore_point('retained_middle'));")
source_sql "SELECT pg_switch_wal();" >/dev/null
backrest --type=full backup
source_sql "INSERT INTO recovery_probe VALUES (4);"
source_sql "SELECT pg_create_restore_point('retained_latest');" >/dev/null
source_sql "SELECT pg_switch_wal();" >/dev/null
backrest check
backrest verify
before=$(backup_labels)
test "$(printf '%s\n' "$before" | wc -l | tr -d ' ')" = 3

# A stopped manager must reject expiration before it can mutate the repository.
backrest stop
if backrest expire >"$work/stopped-expire.log" 2>&1; then
    printf 'Expiration unexpectedly succeeded while stopped\n' >&2
    exit 1
fi
test "$(backup_labels)" = "$before"
backrest start
backrest --dry-run --log-level-console=info expire >"$work/expire-preview.log"
grep -F "$first" "$work/expire-preview.log" >/dev/null
test "$(backup_labels)" = "$before"
# Inject a write failure where the manager removes obsolete archive segments.
# The affected repository is a scratch copy. The running archive remains intact.
interrupted="$work/interrupted-repository"
cp -a "$work/repository" "$interrupted"
find "$interrupted/archive/rehearsal" -mindepth 2 -maxdepth 2 -type d -exec chmod 500 {} +
if backrest --repo1-path="$interrupted" expire >"$work/interrupted-expire.log" 2>&1; then
    printf 'Expected archive I/O error during scratch expiration\n' >&2
    exit 1
fi
grep -i 'permission denied' "$work/interrupted-expire.log" >/dev/null
find "$interrupted/archive/rehearsal" -mindepth 2 -maxdepth 2 -type d -exec chmod 700 {} +
interrupted_labels=$(backrest --repo1-path="$interrupted" info | awk '/full backup:/ { print $3 }')
test "$interrupted_labels" = "$(printf '%s\n' "$before" | tail -n 2)"
restore_probe retained_middle 3 --repo1-path="$interrupted" --set="$(printf '%s\n' "$before" | tail -n 2 | head -n 1)"
restore_probe retained_latest 3,4 --repo1-path="$interrupted" --set="$(printf '%s\n' "$before" | tail -n 1)"
printf 'INTERRUPTED_EXPIRATION=PASS retained_chains=2 forced_archive_io_error=true\n'

before_bytes=$(du -sk "$work/repository" | cut -f1)
backrest expire
after=$(backup_labels)
after_bytes=$(du -sk "$work/repository" | cut -f1)
test "$after" = "$(printf '%s\n' "$before" | tail -n 2)"
test "$after_bytes" -lt "$before_bytes"
backrest verify
# A retry must not expire either retained chain.
backrest expire
test "$(backup_labels)" = "$after"
middle=$(printf '%s\n' "$after" | head -n 1)
latest=$(printf '%s\n' "$after" | tail -n 1)
restore_probe retained_middle 3 --set="$middle"
restore_probe retained_latest 3,4 --set="$latest"

# A separate disposable copy proves that the middle target really needs its WAL.
cp -a "$work/repository" "$work/missing-wal-repository"
segment=$(find "$work/missing-wal-repository/archive" -type f -name "$middle_wal-*" -print)
test -f "$segment"
mv "$segment" "$work/missing-segment"
if backrest --repo1-path="$work/missing-wal-repository"     archive-get "$middle_wal" "$work/should-not-exist" >"$work/missing-wal.log" 2>&1; then
    printf 'A known missing archive segment was returned\n' >&2
    exit 1
fi
test ! -e "$work/should-not-exist"
printf 'RETENTION=PASS retained_chains=2 reclaimed_KiB=%s missing_WAL_rejected=true\n'     "$((before_bytes - after_bytes))"

# PostgreSQL recycles WAL after successful archive/checkpoints. A stalled slot
# and failed archive must retain needed segments even after commits.
source_sql "CHECKPOINT;" >/dev/null
grep -Eq '[1-9][0-9]* recycled' "$work/source.log"
source_sql "SELECT slot_name FROM pg_create_physical_replication_slot('rehearsal_slot', true);" >/dev/null
source_sql "ALTER SYSTEM SET min_wal_size = '32MB';" >/dev/null
source_sql "ALTER SYSTEM SET max_wal_size = '32MB';" >/dev/null
source_sql "ALTER SYSTEM SET archive_command = '/bin/false';" >/dev/null
source_sql "SELECT pg_reload_conf();" >/dev/null
deadline=$(($(date +%s) + 30))
until [ "$(source_sql "SELECT current_setting('archive_command')")" = /bin/false ]; do
    test "$(date +%s)" -lt "$deadline"
    sleep 1
done
for probe in 10 11 12 13 14 15; do
    source_sql "INSERT INTO recovery_probe VALUES ($probe);" >/dev/null
    source_sql "SELECT pg_switch_wal();" >/dev/null
done
source_sql "CHECKPOINT;" >/dev/null
until [ "$(source_sql 'SELECT failed_count FROM pg_stat_archiver;')" -gt 0 ]; do
    test "$(date +%s)" -lt "$deadline"
    sleep 1
done
test "$(source_sql "SELECT count(*) FROM pg_replication_slots WHERE NOT active
    AND restart_lsn IS NOT NULL AND pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)>0;")" = 1
test "$(source_sql "SELECT EXISTS (
    SELECT FROM pg_ls_archive_statusdir() a JOIN pg_ls_waldir() w
    ON a.name = w.name || '.ready'
);")" = t
test "$(source_sql "SELECT sum(size) > pg_size_bytes(current_setting('max_wal_size'))
    FROM pg_ls_waldir() WHERE name ~ '^[0-9A-F]{24}$';")" = t
printf 'WAL_LIFECYCLE=PASS recycled=true archive_failure_retention=true inactive_slot_retention=true soft_limit_exceeded=true\n'
