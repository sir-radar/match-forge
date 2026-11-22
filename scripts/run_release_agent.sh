#!/bin/sh
# Keep one bounded operation process beside independent release cycles.
set -u

config=${1:?usage: run_release_agent.sh CONFIG RELEASES_ROOT}
releases=${2:?Specify the releases directory}
supervisor_release=$(cd "$(dirname "$0")/.." && pwd -P) || exit 1
worker=
sleeper=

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
    stop_worker
    exit 0
}

release_cycle() (
    cd "$1" && exec ./.venv/bin/python -m scripts.release_agent --config "$config" cycle
)

trap shutdown TERM INT
while :; do
    # Resolve once. A cutover can atomically replace the current symlink.
    release=$(cd "$releases/current" && pwd -P) || release="$releases/current"
    if ! release_cycle "$release"; then
        # An older fallback agent cannot fence an operation during cutover.
        stop_worker
        echo "Release agent from current failed. Trying the previous release." >&2
        release_cycle "$releases/previous" || exit $?
        exit 0
    fi
    if [ -n "$worker" ] && ! kill -0 "$worker" 2>/dev/null; then
        wait "$worker" || echo "Operation worker exited before its next checkpoint." >&2
        worker=
    fi
    active=$(cd "$releases/current" && pwd -P) || exit 1
    # Stop worktree Compose stacks idle for five hours (scripts/worktree_services.py).
    # It runs at most every 15 minutes, only stops containers and never fails a cycle.
    if [ -f "$active/scripts/worktree_services.py" ]; then
        (cd "$active" && ./.venv/bin/python -m scripts.worktree_services reap --config "$config" --min-interval 900) ||
            echo "Idle worktree service check failed; retrying at the next cycle." >&2
    fi
    if [ -z "$worker" ] && [ "$active" != "$supervisor_release" ]; then
        # launchd will load the updated supervisor at its next start.
        exit 0
    fi
    if [ -z "$worker" ] && [ -f "$active/scripts/release_operation_worker.py" ]; then
        (
            cd "$active" || exit
            export PYTHONPATH="$active/python/football/src"
            exec ./.venv/bin/python -m scripts.release_operation_worker "$config"
        ) &
        worker=$!
    fi
    sleep 60 &
    sleeper=$!
    wait "$sleeper"
    sleeper=
done
