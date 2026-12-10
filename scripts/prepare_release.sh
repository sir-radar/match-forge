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
reuse_release=${MATCHFORGE_REUSE_RELEASE:-}
affected_components=${MATCHFORGE_AFFECTED_COMPONENTS-}

if ! printf '%s\n' "$commit" | grep -Eq '^[0-9a-f]{40}$' ||
    ! git --git-dir="$(git -C "$source" rev-parse --absolute-git-dir)" cat-file -e "$commit^{commit}"; then
    echo "Expected a full, locally available commit SHA." >&2
    exit 2
fi

component_affected() {
    # When MATCHFORGE_AFFECTED_COMPONENTS is unset or empty, do a full build.
    [ -n "$affected_components" ] || return 0
    case ",$affected_components," in
        *",$1,"*) return 0 ;;
        *) return 1 ;;
    esac
}

clone_tree() {
    rm -rf "$2"
    if cp -cR "$1" "$2" 2>/dev/null; then
        return 0
    fi
    rm -rf "$2"
    cp -a "$1" "$2"
}

artifacts_root="$releases/.artifacts"

store_artifact() {
    kind=$1
    key=$2
    path=$3
    target="$artifacts_root/$kind/$key"
    if [ ! -e "$target" ]; then
        mkdir -p "$artifacts_root/$kind"
        staging="$artifacts_root/$kind/.staging.$$.$key"
        rm -rf "$staging"
        mv "$path" "$staging"
        if mv "$staging" "$target" 2>/dev/null; then :; else rm -rf "$staging"; fi
    else
        rm -rf "$path"
    fi
    ln -s "$target" "$path"
}

link_or_seed_artifact() {
    kind=$1
    key=$2
    reuse_path=$3
    dst_path=$4
    target="$artifacts_root/$kind/$key"
    if [ -d "$target" ]; then
        ln -s "$target" "$dst_path"
        return 0
    fi
    if [ -n "$reuse_path" ] && [ -L "$reuse_path" ]; then
        resolved=$(readlink "$reuse_path")
        if [ -d "$resolved" ]; then
            ln -s "$resolved" "$dst_path"
            return 0
        fi
    fi
    if [ -n "$reuse_path" ] && [ -d "$reuse_path" ]; then
        mkdir -p "$artifacts_root/$kind"
        staging="$artifacts_root/$kind/.staging.$$.$key"
        clone_tree "$reuse_path" "$staging"
        if mv "$staging" "$target" 2>/dev/null; then :; else rm -rf "$staging"; fi
        ln -s "$target" "$dst_path"
        return 0
    fi
    return 1
}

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
reused_file="$release/.local/reused-artifacts.tsv"
: > "$reused_file"
record_stage() {
    finished=$(date +%s)
    printf '%s\t%s\n' "$1" "$((finished - started))" >> "$profile"
    started=$finished
}
record_reused() {
    printf '%s\t%s\n' "$1" "$2" >> "$reused_file"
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
            /^Pages (free|inactive|speculative|purgeable):/ { gsub(/\./, "", $NF); pages += $NF }
            END { print int(pages * size / 1048576) }'
    fi
}
available=$(available_mb 2>/dev/null || echo 0)
mode=PARALLEL
if [ -z "$reuse_release" ] || component_affected go || component_affected web || component_affected web_deps; then
    if [ "${available:-0}" -lt "${MATCHFORGE_PREPARE_PARALLEL_MIN_MB:-6144}" ]; then
        mode=SERIAL
    fi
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
    # uv installs from the shared cache in parallel using APFS reflinks/hardlinks,
    # which is much faster than single-threaded recursive cloning of an old .venv.
    if ! component_affected python_deps && UV_COMPILE_BYTECODE=false uv sync --locked --offline; then
        uv run --locked --no-sync python -c 'import scripts.manual_backup'
        record_reused python_env REUSED
        return 0
    fi
    UV_COMPILE_BYTECODE=false uv sync --locked
    uv run --locked --no-sync python -c 'import scripts.manual_backup'
    record_reused python_env BUILT
}
in_background python_environment python_environment
python_job=$!
if [ "$mode" = SERIAL ]; then
    finish_background python_environment "$python_job"
    python_job=
fi

built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
go_environment() {
    if ! component_affected go && [ -n "$reuse_release" ] &&
        [ -f "$reuse_release/.build/bin/football-api" ] &&
        [ -f "$reuse_release/.build/bin/matchforge-storage" ]; then
        mkdir -p .local/bin
        cp -p "$reuse_release/.build/bin/football-api" "$reuse_release/.build/bin/matchforge-storage" .local/bin/
        basename "$reuse_release" > .local/reused-go-sha
        record_reused go_bins REUSED
        return 0
    fi
    make build-go CODE_COMMIT_SHA="$commit" \
        API_BUILD_VERSION="matchforge-$commit" API_BUILD_TIME="$built_at"
    record_reused go_bins BUILT
}
in_background go_build go_environment
go_job=$!
if [ "$mode" = SERIAL ]; then
    finish_background go_build "$go_job"
    go_job=
fi

web_job=
web_deps_key=$(shasum -a 256 web/pnpm-lock.yaml | cut -d " " -f 1)
if ! component_affected web && ! component_affected web_deps && [ -n "$reuse_release" ] &&
    [ -f "$reuse_release/web/.next/BUILD_ID" ] && [ -d "$reuse_release/web/node_modules" ]; then
    begun=$(date +%s)
    reuse_web_id=$(cat "$reuse_release/web/.next/BUILD_ID")
    link_or_seed_artifact web-deps "$web_deps_key" "$reuse_release/web/node_modules" "$release/web/node_modules"
    link_or_seed_artifact web-build "$reuse_web_id" "$reuse_release/web/.next" "$release/web/.next"
    cat "$release/web/.next/BUILD_ID" > "$release/.local/reused-web-sha"
    printf 'REUSED\n' > "$release/.local/web-build-cache"
    record_reused web_deps REUSED
    record_reused web_build REUSED
    printf 'next_build\t%s\n' "$(($(date +%s) - begun))" >> "$profile"
    started=$(date +%s)
else
    web_runtime_deps() {
        if ! component_affected web_deps &&
            link_or_seed_artifact web-deps "$web_deps_key" "${reuse_release:+$reuse_release/web/node_modules}" "$release/web/node_modules"; then
            record_reused web_deps REUSED
            return 0
        fi
        make web-install
        store_artifact web-deps "$web_deps_key" "$release/web/node_modules"
        record_reused web_deps BUILT
    }
    in_background web_runtime_dependencies web_runtime_deps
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
    store_artifact web-build "$commit" "$release/web/.next"
    record_reused web_build BUILT
    record_stage next_build
fi

finish_background web_runtime_dependencies "$web_job"
finish_background go_build "$go_job"
finish_background python_environment "$python_job"
record_stage background_wait

if [ -f .local/reused-web-sha ]; then
    test "$(cat web/.next/BUILD_ID)" = "$(cat .local/reused-web-sha)"
else
    test "$(cat web/.next/BUILD_ID)" = "$commit"
fi
dirty=$(git status --porcelain)
test -z "$dirty"
mv .local .build
ln -s "$workspace/.local" .local
printf '%s\n' "$built_at" > .build/build-time
checksum_targets=".build/bin/football-api .build/bin/matchforge-storage .build/build-time web/.next/BUILD_ID"
[ -f .build/reused-web-sha ] && checksum_targets="$checksum_targets .build/reused-web-sha"
[ -f .build/reused-go-sha ] && checksum_targets="$checksum_targets .build/reused-go-sha"
# shellcheck disable=SC2086
shasum -a 256 $checksum_targets > .build/sha256
profile="$release/.build/preparation.tsv"
record_stage artifact_checks
printf '%s\n' "$release"
