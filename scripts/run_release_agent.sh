#!/bin/sh
# Supervise the release agent's cycles and, beside them, one bounded operation
# worker. The worker is started, restarted and timed independently of the
# release cycle (#465): a long PREPARE no longer keeps activated post-deployment
# operations from running. The worker still takes the operating-operation lock
# and defers to a conflicting MIGRATE/DEPLOY/VERIFY, and the release agent keeps
# its own agent, backup and operation locks, so nothing about fencing changes.
set -u
umask 077

config=${1:?usage: run_release_agent.sh CONFIG RELEASES_ROOT}
releases=${2:?Specify the releases directory}
supervisor_release=$(cd "$(dirname "$0")/.." && pwd -P) || exit 1
# Seconds between worker runs, the backoff ceiling after a failed run, and the
# longest one run may take before it is stopped. Each run does one bounded step.
worker_interval=${MATCHFORGE_WORKER_INTERVAL:-60}
worker_backoff_limit=${MATCHFORGE_WORKER_BACKOFF_LIMIT:-1800}
worker_timeout=${MATCHFORGE_WORKER_TIMEOUT:-3600}
supervise_interval=${MATCHFORGE_SUPERVISE_INTERVAL:-15}
cycle_interval=${MATCHFORGE_CYCLE_INTERVAL:-60}

workspace=$(
    "$supervisor_release/.venv/bin/python" -c \
        'import json, sys; print(json.load(open(sys.argv[1]))["workspace"])' "$config"
) || exit 1
heartbeat="$workspace/.local/release-agent/operation-worker.json"

cycle=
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
        printf '{"supervisor_pid": %s, "checked_at": %s, "worker": "%s",' \
            "$$" "$(json_time "$(now)")" "$worker_state"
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
    # The agent turns SIGTERM into a normal exit and stops its build group.
    if [ -n "$cycle" ]; then
        kill "$cycle" 2>/dev/null
        wait "$cycle"
    fi
    stop_worker
    worker_state=STOPPED worker_reason="The release agent job stopped."
    write_heartbeat
    exit 0
}

release_cycle() (
    cd "$1" && exec ./.venv/bin/python -m scripts.release_agent --config "$config" cycle
)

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
        # A cutover replaced the serving release; its own supervisor runs the
        # worker once launchd restarts this job after the cycle.
        worker_state=WAITING worker_reason="Waiting for the new release's supervisor."
    elif [ ! -f "$active/scripts/release_operation_worker.py" ]; then
        worker_state=WAITING worker_reason="The serving release has no operation worker."
    elif [ "$current" -lt "$next_start" ]; then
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
    # Resolve once. A cutover can atomically replace the current symlink.
    release=$(cd "$releases/current" && pwd -P) || release="$releases/current"
    release_cycle "$release" &
    cycle=$!
    while kill -0 "$cycle" 2>/dev/null; do
        supervise_worker
        pause "$supervise_interval"
    done
    if wait "$cycle"; then cycle_status=0; else cycle_status=$?; fi
    cycle=
    if [ "$cycle_status" -ne 0 ]; then
        # An older fallback agent cannot fence an operation during cutover.
        stop_worker
        worker_state=STOPPED worker_reason="The release agent failed; the worker is stopped."
        write_heartbeat
        echo "Release agent from current failed. Trying the previous release." >&2
        release_cycle "$releases/previous" || exit $?
        exit 0
    fi
    supervise_worker
    active=$(cd "$releases/current" && pwd -P) || exit 1
    # Stop worktree Compose stacks idle for five hours (scripts/worktree_services.py,
    # Issue #468). At most every 15 minutes; it only stops containers and never
    # fails a cycle.
    if [ -f "$active/scripts/worktree_services.py" ]; then
        (cd "$active" && ./.venv/bin/python -m scripts.worktree_services reap \
            --config "$config" --min-interval 900) ||
            echo "Idle worktree service check failed; retrying at the next cycle." >&2
    fi
    if [ -z "$worker" ] && [ "$active" != "$supervisor_release" ]; then
        # launchd will load the updated supervisor at its next start.
        exit 0
    fi
    pause "$cycle_interval"
done
