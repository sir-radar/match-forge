#!/bin/sh
# Prepare a detached application build without starting or connecting to services.
set -eu
umask 077

commit=${1:?usage: prepare_release.sh COMMIT RELEASES_ROOT RUNTIME_WORKSPACE}
releases=$(cd "${2:?Specify a release directory}" && pwd -P)
workspace=$(cd "${3:?Specify the existing runtime workspace}" && pwd -P)
if [ ! -d "$workspace/.local" ] || [ -L "$workspace/.local" ]; then
    echo "Runtime workspace must have a real .local directory." >&2
    exit 2
fi
# Helpers come from this script's own checkout, never the commit being built.
helpers=$(cd "$(dirname "$0")" && pwd -P)
# The release agent passes its Git mirror and the operating toolchain.
source=${MATCHFORGE_RELEASE_SOURCE:-$(cd "$(dirname "$0")/.." && pwd -P)}
tools=$(cd "${MATCHFORGE_RELEASE_TOOLS:-$source/.tools}" && pwd -P)

if ! printf '%s\n' "$commit" | grep -Eq '^[0-9a-f]{40}$' ||
    ! git --git-dir="$(git -C "$source" rev-parse --absolute-git-dir)" cat-file -e "$commit^{commit}"; then
    echo "Expected a full, locally available commit SHA." >&2
    exit 2
fi

started=$(date +%s)
release="$releases/$commit"
mkdir "$release"
git -C "$release" init -q
git -C "$release" fetch -q --no-tags --depth=1 "$source" "$commit"
git -C "$release" -c advice.detachedHead=false checkout -q --detach "$commit"
ln -s "$tools" "$release/.tools"

# One dependency and build cache for all releases, beside them and outside any
# checkout. Dev builds keep their own caches in the workspace.
MATCHFORGE_CACHE_ROOT="$releases/.cache"
mkdir -p "$MATCHFORGE_CACHE_ROOT"
export MATCHFORGE_CACHE_ROOT

cd "$release"
printf '%s\n' '/.tools' '/.local' '/.build' >> .git/info/exclude
FOOTBALL_PROJECT_ROOT="$release"
export FOOTBALL_PROJECT_ROOT
. ./scripts/toolchain.sh
mkdir .local
profile="$release/.local/preparation.tsv"
record_stage() {
    finished=$(date +%s)
    printf '%s\t%s\n' "$1" "$((finished - started))" >> "$profile"
    started=$finished
}
record_stage checkout

# Python, Go and the web runtime dependencies build beside the Next.js build.
# Each job records its own duration, so stages overlap in the profile. If any
# step fails, the exit trap waits for the jobs, so nothing keeps writing into
# a release the agent is about to set aside.
#
# Parallel stages raise peak memory. When the host is already short of memory
# (#465 measured a 2,833 s build on a Mac with 26 GB of swap in use), the
# stages run one after another instead.
available_mb() {
    if [ -r /proc/meminfo ]; then
        awk '/^MemAvailable:/ { print int($2 / 1024) }' /proc/meminfo
    else
        vm_stat | awk '/page size of/ { size = $8 }
            /^Pages (free|inactive|speculative):/ { gsub(/\./, "", $NF); pages += $NF }
            END { print int(pages * size / 1048576) }'
    fi
}
available=$(available_mb 2>/dev/null || echo 0)
mode=PARALLEL
if [ "${available:-0}" -lt "${MATCHFORGE_PREPARE_PARALLEL_MIN_MB:-6144}" ]; then
    mode=SERIAL
fi
printf '%s\t%s\n' "$mode" "${available:-0}" > "$release/.local/preparation-mode"
echo "Preparation stages: $mode (${available:-0} MB of memory available)."
trap 'status=$?; wait; exit "$status"' EXIT
in_background() {
    name=$1
    shift
    (
        begun=$(date +%s)
        "$@" > "$release/.local/$name.log" 2>&1
        printf '%s\t%s\n' "$name" "$(($(date +%s) - begun))" >> "$profile"
    ) &
}
finish_background() {
    [ -n "$2" ] || return 0
    if wait "$2"; then result=0; else result=$?; fi
    cat "$release/.local/$1.log"
    rm -f "$release/.local/$1.log"
    return "$result"
}

python_environment() {
    # Python creates bytecode on import. Compiling every installed dependency
    # ahead of time adds a full environment scan before a release can start.
    UV_COMPILE_BYTECODE=false uv sync --locked
    uv run --locked --no-sync python -c 'import scripts.manual_backup'
}
in_background python_environment python_environment
python_job=$!
if [ "$mode" = SERIAL ]; then
    finish_background python_environment "$python_job"
    python_job=
fi

# CI builds the Python distribution and Rust workspace when applicable.
# The services run from the locked Python environment and the two Go binaries.
built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
in_background go_build make build-go CODE_COMMIT_SHA="$commit" \
    API_BUILD_VERSION="matchforge-$commit" API_BUILD_TIME="$built_at"
go_job=$!
if [ "$mode" = SERIAL ]; then
    finish_background go_build "$go_job"
    go_job=
fi
# The release's own node_modules serve next start; the build uses its own.
in_background web_runtime_dependencies make web-install
web_job=$!
if [ "$mode" = SERIAL ]; then
    finish_background web_runtime_dependencies "$web_job"
    web_job=
fi

# The persistent build directory keeps the webpack, SWC and TypeScript caches
# warm across releases (see scripts/release_web_build.sh).
MATCHFORGE_WEB_BUILD_STATUS="$release/.local/web-build-cache" \
    NEXT_PUBLIC_MATCHFORGE_BUILD_TIME="$built_at" \
    "$helpers/release_web_build.sh" "$commit" "$release" "$MATCHFORGE_CACHE_ROOT/web-build" \
    "$release/web"
record_stage next_build
finish_background web_runtime_dependencies "$web_job"
finish_background go_build "$go_job"
finish_background python_environment "$python_job"
record_stage background_wait

test "$(cat web/.next/BUILD_ID)" = "$commit"
dirty=$(git status --porcelain)
test -z "$dirty"
mv .local .build
ln -s "$workspace/.local" .local
printf '%s\n' "$built_at" > .build/build-time
shasum -a 256 .build/bin/football-api .build/bin/matchforge-storage .build/build-time web/.next/BUILD_ID > .build/sha256
profile="$release/.build/preparation.tsv"
record_stage artifact_checks
printf '%s\n' "$release"
