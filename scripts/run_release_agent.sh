#!/bin/sh
# Run the release agent's cycles (launchd job com.matchforge.release-agent).
#
# The agent deploys, verifies readiness and registers post-deployment
# operations; it never executes them. The separate operations service
# (scripts/run_operation_worker.sh, com.matchforge.operations) does, so
# operations keep running while a cycle builds, backs up or cuts over, and when
# this job is stopped. Each cycle makes sure that service is installed and
# loaded. The worker takes the operating-operation lock and defers to a
# conflicting MIGRATE/DEPLOY/VERIFY, and the agent keeps its own agent, backup
# and operation locks, so fencing is unchanged.
set -u
umask 077

config=${1:?usage: run_release_agent.sh CONFIG RELEASES_ROOT}
releases=${2:?Specify the releases directory}
supervisor_release=$(cd "$(dirname "$0")/.." && pwd -P) || exit 1
cycle_interval=${MATCHFORGE_CYCLE_INTERVAL:-15}

cycle=
sleeper=

shutdown() {
    if [ -n "$sleeper" ]; then
        kill "$sleeper" 2>/dev/null
    fi
    # The agent turns SIGTERM into a normal exit and stops its build group.
    if [ -n "$cycle" ]; then
        kill "$cycle" 2>/dev/null
        wait "$cycle"
    fi
    exit 0
}

release_cycle() (
    cd "$1" && exec ./.venv/bin/python -m scripts.release_agent --config "$config" cycle
)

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
    wait "$cycle"
    cycle_status=$?
    cycle=
    if [ "$cycle_status" -ne 0 ]; then
        # A legacy agent could start a cutover without checking the Admin hold.
        if ! grep -q '^DEPLOYMENT_PAUSE = ' "$releases/previous/scripts/release_agent.py"; then
            echo "Release agent from current failed. Previous agent does not support deployment pauses." >&2
            exit "$cycle_status"
        fi
        echo "Release agent from current failed. Trying the previous release." >&2
        release_cycle "$releases/previous" || exit $?
        exit 0
    fi
    active=$(cd "$releases/current" && pwd -P) || exit 1
    # Stop worktree Compose stacks idle for five hours (scripts/worktree_services.py,
    # Issue #468). At most every 15 minutes; it only stops containers and never
    # fails a cycle.
    if [ -f "$active/scripts/worktree_services.py" ]; then
        (cd "$active" && ./.venv/bin/python -m scripts.worktree_services reap \
            --config "$config" --min-interval 900) ||
            echo "Idle worktree service check failed; retrying at the next cycle." >&2
    fi
    # Retire worktrees whose pull request is merged, with their development database
    # (scripts/worktree_cleanup.py, Issue #1203). At most once a minute; what fails
    # stays recorded and is retried. It never fails a cycle.
    if [ -f "$active/scripts/worktree_cleanup.py" ]; then
        (cd "$active" && ./.venv/bin/python -m scripts.worktree_cleanup reconcile \
            --config "$config" --min-interval 60) ||
            echo "Merged worktree cleanup failed; retrying at the next cycle." >&2
    fi
    if [ "$active" != "$supervisor_release" ]; then
        # launchd will load the updated supervisor at its next start.
        exit 0
    fi
    pause "$cycle_interval"
done
