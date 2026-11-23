#!/bin/sh
# The post-deployment operations service (launchd job com.matchforge.operations).
#
# It supervises the bounded operation worker independently of the release
# agent: the agent deploys, verifies and registers operations; this service
# executes them. It needs no agent process, so operations keep running while
# the agent builds, backs up, cuts over, fails or is turned off.
# The worker takes the operating-operation lock and defers to a conflicting
# MIGRATE/DEPLOY/VERIFY, so fencing is unchanged.
#
# Each worker run does one bounded step. Long commands run as detached jobs
# that outlive a run (scripts/release_operation_job.py); the worker follows,
# resumes and verifies them. After a cutover this service exits once the
# worker is idle and launchd (KeepAlive) starts the new release's copy.
set -u
umask 077

config=${1:?usage: run_operation_worker.sh CONFIG RELEASES_ROOT}
releases=${2:?Specify the releases directory}
supervisor_release=$(cd "$(dirname "$0")/.." && pwd -P) || exit 1
# Seconds between worker runs, the backoff ceiling after a failed run, and the
# longest one run may take before it is stopped.
worker_interval=${MATCHFORGE_WORKER_INTERVAL:-60}
worker_backoff_limit=${MATCHFORGE_WORKER_BACKOFF_LIMIT:-1800}
worker_timeout=${MATCHFORGE_WORKER_TIMEOUT:-3600}
supervise_interval=${MATCHFORGE_SUPERVISE_INTERVAL:-15}

workspace=$(
    "$supervisor_release/.venv/bin/python" -c \
        'import json, sys; print(json.load(open(sys.argv[1]))["workspace"])' "$config"
) || exit 1
heartbeat="$workspace/.local/release-agent/operation-worker.json"
# The agent touches this when it activates or adopts an operation, so newly
# deployed work starts at the next supervision check, not after the interval.
wake="$workspace/.local/release-agent/operation-wake"

worker=
worker_started=
worker_state=NOT_STARTED
worker_reason="Waiting for the first supervision check."
last_exit_at=
last_exit_status=
failures=0
next_start=0
sleeper=

now() { date +%s; }
iso() {
    date -u -r "$1" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ
}
json_time() {
    if [ -n "$1" ] && [ "$1" != 0 ]; then printf '"%s"' "$(iso "$1")"; else printf null; fi
}
json_number() {
    if [ -n "$1" ]; then printf '%s' "$1"; else printf null; fi
}

# The worker's lifecycle for services-status and Admin → Releases. Values are
# numbers, timestamps and fixed strings written here, never worker output.
write_heartbeat() {
    [ -d "${heartbeat%/*}" ] || return 0
    {
        printf '{"supervisor_pid": %s, "service": "com.matchforge.operations",' "$$"
        printf ' "checked_at": %s, "worker": "%s",' "$(json_time "$(now)")" "$worker_state"
        printf ' "worker_pid": %s, "started_at": %s,' \
            "$(json_number "$worker")" "$(json_time "$worker_started")"
        printf ' "last_exit_at": %s, "last_exit_status": %s,' \
            "$(json_time "$last_exit_at")" "$(json_number "$last_exit_status")"
        printf ' "consecutive_failures": %s, "next_start_at": %s, "reason": "%s"}\n' \
            "$failures" "$(json_time "$next_start")" "$worker_reason"
    } > "$heartbeat.$$.tmp" && mv "$heartbeat.$$.tmp" "$heartbeat"
}

stop_worker() {
    [ -n "$worker" ] || return 0
    if kill -0 "$worker" 2>/dev/null; then
        kill "$worker" 2>/dev/null
    fi
    wait "$worker"
    worker=
}

shutdown() {
    if [ -n "$sleeper" ]; then
        kill "$sleeper" 2>/dev/null
    fi
    # Detached command jobs are not children of this service and keep running.
    stop_worker
    worker_state=STOPPED worker_reason="The operations service stopped."
    write_heartbeat
    exit 0
}

# A wake request skips the routine interval, never a failure backoff.
woken() {
    [ -e "$wake" ] && [ "$failures" -eq 0 ] || return 1
    rm -f "$wake"
}

# Reap a finished worker, stop an overdue one, start the next run when due.
supervise_worker() {
    current=$(now)
    if [ -n "$worker" ] && ! kill -0 "$worker" 2>/dev/null; then
        if wait "$worker"; then status=0; else status=$?; fi
        worker= last_exit_at=$current last_exit_status=$status
        if [ "$status" -eq 0 ]; then
            failures=0 delay=$worker_interval
            worker_reason="The last run finished; the next run checks for eligible work."
        else
            failures=$((failures + 1))
            delay=$((worker_interval * (1 << (failures < 6 ? failures : 6))))
            [ "$delay" -le "$worker_backoff_limit" ] || delay=$worker_backoff_limit
            worker_reason="The last run exited with status $status; retrying after a backoff."
            echo "Operation worker exited with status $status; next run in $delay s." >&2
        fi
        next_start=$((current + delay))
    fi
    if [ -n "$worker" ] && [ $((current - worker_started)) -ge "$worker_timeout" ]; then
        echo "Operation worker exceeded $worker_timeout s; stopping it." >&2
        stop_worker
        failures=$((failures + 1)) last_exit_at=$current last_exit_status=124
        next_start=$((current + worker_backoff_limit))
        worker_reason="The last run exceeded its time limit and was stopped."
    fi
    if [ -n "$worker" ]; then
        worker_state=RUNNING
    elif ! active=$(cd "$releases/current" && pwd -P); then
        worker_state=WAITING worker_reason="No current release is installed."
    elif [ "$active" != "$supervisor_release" ]; then
        worker_state=WAITING worker_reason="Waiting for the new release's operations service."
        write_heartbeat
        # launchd starts the serving release's copy of this service.
        exit 0
    elif [ ! -f "$active/scripts/release_operation_worker.py" ]; then
        worker_state=WAITING worker_reason="The serving release has no operation worker."
    elif [ "$current" -lt "$next_start" ] && ! woken; then
        [ "$failures" -eq 0 ] && worker_state=WAITING || worker_state=BACKING_OFF
    else
        (
            cd "$active" || exit
            export PYTHONPATH="$active/python/football/src"
            exec ./.venv/bin/python -m scripts.release_operation_worker "$config"
        ) &
        worker=$! worker_started=$current worker_state=RUNNING
        worker_reason="Running one bounded operation step."
    fi
    write_heartbeat
}

pause() {
    sleep "$1" &
    sleeper=$!
    wait "$sleeper"
    sleeper=
}

trap shutdown TERM INT
while :; do
    supervise_worker
    pause "$supervise_interval"
done
