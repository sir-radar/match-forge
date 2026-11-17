#!/bin/sh
# launchd entry point: one release cycle from the serving release's agent code.
# If that code cannot run, the previous release's agent still releases a fix.
set -u

config=${1:?usage: run_release_agent.sh CONFIG RELEASES_ROOT}
releases=${2:?Specify the releases directory}
status=1
for name in current previous; do
    release="$releases/$name"
    [ -x "$release/.venv/bin/python" ] || continue
    (cd "$release" && ./.venv/bin/python -m scripts.release_agent --config "$config" cycle)
    status=$?
    [ "$status" -eq 0 ] && exit 0
    echo "Release agent from $name exited with $status." >&2
done
exit "$status"
