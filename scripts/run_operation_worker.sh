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
# longest one run may take before it is stopped. A run stopped at that limit
# resumes from its checkpoint after timeout_restart; only limits hit in a row
# back off (12 December 2026: every limit cost R08 an idle half hour). A worker
# that ignores the stop for stop_grace seconds is killed: its open transaction
# rolls back and its lock is released, so the next run cannot overlap it.
worker_interval=${MATCHFORGE_WORKER_INTERVAL:-60}
worker_backoff_limit=${MATCHFORGE_WORKER_BACKOFF_LIMIT:-1800}
worker_timeout=${MATCHFORGE_WORKER_TIMEOUT:-3600}
timeout_restart=${MATCHFORGE_WORKER_TIMEOUT_RESTART:-60}
stop_grace=${MATCHFORGE_WORKER_STOP_GRACE:-60}
pause_stop_grace=${MATCHFORGE_WORKER_PAUSE_STOP_GRACE:-15}
supervise_interval=${MATCHFORGE_SUPERVISE_INTERVAL:-15}

workspace=$(
    "$supervisor_release/.venv/bin/python" -c \
        'import json, sys; print(json.load(open(sys.argv[1]))["workspace"])' "$config"
) || exit 1
heartbeat="$workspace/.local/release-agent/operation-worker.json"
# The agent touches this when it activates or adopts an operation, so newly
# deployed work starts at the next supervision check, not after the interval.
wake="$workspace/.local/release-agent/operation-wake"
active_operation="$workspace/.local/release-agent/operation-worker-active.json"
pause_dir="$workspace/.local/release-agent/operation-pauses"
# One line per finished run: when, how long, how it ended and the idle time before it.
runs="$workspace/.local/release-agent/operation-worker-runs.jsonl"
runs_kept=2000

worker=
worker_started=
worker_state=NOT_STARTED
worker_reason="Waiting for the first supervision check."
last_exit_at=
last_exit_status=
failures=0
timeouts=0
idle_before=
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

record_run() {
    [ -d "${runs%/*}" ] || return 0
    {
        printf '{"started_at": %s, "ended_at": %s,' \
            "$(json_time "$worker_started")" "$(json_time "$last_exit_at")"
        printf ' "seconds": %s, "exit_status": %s, "idle_before_seconds": %s}\n' \
            "$((last_exit_at - worker_started))" "$last_exit_status" \
            "$(json_number "$idle_before")"
    } >> "$runs"
    if [ "$(wc -l < "$runs")" -gt $((runs_kept * 2)) ]; then
        tail -n "$runs_kept" "$runs" > "$runs.$$.tmp" && mv "$runs.$$.tmp" "$runs"
    fi
}

# base * 2^(count-1), at most the backoff limit.
backoff() {
    steps=$(($2 - 1))
    [ "$steps" -le 6 ] || steps=6
    delay=$(($1 * (1 << steps)))
    [ "$delay" -le "$worker_backoff_limit" ] || delay=$worker_backoff_limit
}

stop_worker() {
    [ -n "$worker" ] || return 0
    grace=${1:-$stop_grace}
    if kill -0 "$worker" 2>/dev/null; then
        kill "$worker" 2>/dev/null
        pkill -TERM -P "$worker" 2>/dev/null || true
        waited=0
        while [ "$waited" -lt "$grace" ] && kill -0 "$worker" 2>/dev/null; do
            sleep 1
            waited=$((waited + 1))
        done
        if kill -0 "$worker" 2>/dev/null; then
            echo "Operation worker ignored the stop for $grace s; killing it." >&2
            pkill -KILL -P "$worker" 2>/dev/null || true
            kill -9 "$worker" 2>/dev/null
        fi
    fi
    wait "$worker" 2>/dev/null || true
    worker=
    rm -f "$active_operation"
}

active_operation_paused() {
    [ -f "$active_operation" ] || return 1
    "$supervisor_release/.venv/bin/python" -c '
import json, os, re, stat, sys
from pathlib import Path

active_path, pause_dir, worker_pid = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
try:
    active = json.loads(active_path.read_text())
except (OSError, ValueError):
    sys.exit(1)
if not isinstance(active, dict) or active.get("pid") != worker_pid:
    sys.exit(1)
op_id = active.get("operation_id")
if not isinstance(op_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", op_id):
    sys.exit(1)
pause_path = pause_dir / f"{op_id}.json"
try:
    st = pause_path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or (st.st_mode & 0o077):
        sys.exit(1)
    form = json.loads(pause_path.read_text())
except (OSError, ValueError):
    sys.exit(1)
sys.exit(0 if isinstance(form, dict) and form.get("operation_id") == op_id else 1)
' "$active_operation" "$pause_dir" "$worker"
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
            failures=0 timeouts=0 delay=$worker_interval
            worker_reason="The last run finished; the next run checks for eligible work."
        else
            failures=$((failures + 1))
            delay=$((worker_interval * (1 << (failures < 6 ? failures : 6))))
            [ "$delay" -le "$worker_backoff_limit" ] || delay=$worker_backoff_limit
            worker_reason="The last run exited with status $status; retrying after a backoff."
            echo "Operation worker exited with status $status; next run in $delay s." >&2
        fi
        next_start=$((current + delay))
        record_run
    fi
    if [ -n "$worker" ] && active_operation_paused; then
        echo "Active operation pause requested; stopping operation worker." >&2
        stop_worker "$pause_stop_grace"
        current=$(now)
        failures=0 timeouts=0
        last_exit_at=$current last_exit_status=0
        next_start=0
        worker_reason="Stopped the running operation for a pause request; applying pause."
        record_run
    fi
    if [ -n "$worker" ] && [ $((current - worker_started)) -ge "$worker_timeout" ]; then
        echo "Operation worker exceeded $worker_timeout s; stopping it." >&2
        stop_worker
        # Stopping may take the grace period; the delay starts when the run has ended.
        current=$(now)
        failures=$((failures + 1)) timeouts=$((timeouts + 1))
        last_exit_at=$current last_exit_status=124
        backoff "$timeout_restart" "$timeouts"
        next_start=$((current + delay))
        if [ "$timeouts" -eq 1 ]; then
            worker_reason="The last run reached its time limit; it resumes from its checkpoint."
        else
            worker_reason="$timeouts runs in a row reached their time limit; backing off. Review the operation."
        fi
        record_run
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
        idle_before=
        [ -z "$last_exit_at" ] || idle_before=$((current - last_exit_at))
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
