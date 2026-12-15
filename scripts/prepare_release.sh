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

if ! printf '%s\n' "$commit" | grep -Eq '^[0-9a-f]{40}$'; then
    echo "Expected a full, locally available commit SHA." >&2
    exit 2
fi
source_git_dir=$(git -C "$source" rev-parse --absolute-git-dir)
if ! git --git-dir="$source_git_dir" cat-file -e "$commit^{commit}"; then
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

cleanup_staging() {
    rm -rf "$artifacts_root"/web-deps/.staging.$$.* "$artifacts_root"/web-deps/.corrupt.$$.* \
        "$artifacts_root"/web-build/.staging.$$.* "$artifacts_root"/web-build/.corrupt.$$.* \
        "$artifacts_root"/python-env/.staging.$$.* "$artifacts_root"/python-env/.corrupt.$$.* \
        2>/dev/null || true
}

write_artifact_meta() {
    meta_dir=$1
    meta_kind=$2
    meta_key=$3
    meta_compat=$4
    meta_build_id=$5
    {
        printf 'version=1\n'
        printf 'kind=%s\n' "$meta_kind"
        printf 'key=%s\n' "$meta_key"
        printf 'compat=%s\n' "$meta_compat"
        printf 'build_id=%s\n' "$meta_build_id"
        printf 'complete=1\n'
    } > "$meta_dir/.matchforge-artifact.meta"
}

verify_artifact() {
    v_kind=$1
    v_key=$2
    v_compat=$3
    v_build_id=$4
    v_dir=$5
    [ -d "$v_dir" ] || return 1
    [ -f "$v_dir/.matchforge-artifact.meta" ] || return 1
    expected_meta=$(
        printf 'version=1\nkind=%s\nkey=%s\ncompat=%s\nbuild_id=%s\ncomplete=1\n' \
            "$v_kind" "$v_key" "$v_compat" "$v_build_id"
    )
    actual_meta=$(cat "$v_dir/.matchforge-artifact.meta" 2>/dev/null || true)
    [ "$actual_meta" = "$expected_meta" ] || return 1
    if [ "$v_kind" = "web-build" ]; then
        [ -f "$v_dir/BUILD_ID" ] || return 1
        [ "$(cat "$v_dir/BUILD_ID" 2>/dev/null || true)" = "$v_build_id" ] || return 1
    elif [ "$v_kind" = "python-env" ]; then
        [ -f "$v_dir/pyvenv.cfg" ] || return 1
        [ -x "$v_dir/bin/python" ] || return 1
        pth_found=0
        for pth in "$v_dir"/lib/python*/site-packages/_matchforge_release.pth; do
            if [ -f "$pth" ]; then
                pth_found=1
                break
            fi
        done
        [ "$pth_found" -eq 1 ] || return 1
    fi
    return 0
}

publish_staged_artifact() {
    p_kind=$1
    p_key=$2
    p_compat=$3
    p_build_id=$4
    p_staging=$5
    p_target="$artifacts_root/$p_kind/$p_key"
    if mv "$p_staging" "$p_target" 2>/dev/null; then
        return 0
    fi
    if verify_artifact "$p_kind" "$p_key" "$p_compat" "$p_build_id" "$p_target"; then
        rm -rf "$p_staging"
        return 0
    fi
    corrupt="$artifacts_root/$p_kind/.corrupt.$$.$p_key"
    rm -rf "$corrupt"
    mv "$p_target" "$corrupt" 2>/dev/null || true
    rm -rf "$corrupt"
    if mv "$p_staging" "$p_target" 2>/dev/null; then
        return 0
    fi
    rm -rf "$p_staging"
    verify_artifact "$p_kind" "$p_key" "$p_compat" "$p_build_id" "$p_target"
}

store_artifact() {
    kind=$1
    key=$2
    compat=$3
    build_id=$4
    path=$5
    target="$artifacts_root/$kind/$key"
    if ! verify_artifact "$kind" "$key" "$compat" "$build_id" "$target"; then
        mkdir -p "$artifacts_root/$kind"
        staging="$artifacts_root/$kind/.staging.$$.$key"
        rm -rf "$staging"
        mv "$path" "$staging"
        write_artifact_meta "$staging" "$kind" "$key" "$compat" "$build_id"
        verify_artifact "$kind" "$key" "$compat" "$build_id" "$staging"
        publish_staged_artifact "$kind" "$key" "$compat" "$build_id" "$staging"
    else
        rm -rf "$path"
    fi
    ln -s "$target" "$path"
}

link_or_seed_artifact() {
    kind=$1
    key=$2
    compat=$3
    build_id=$4
    reuse_path=$5
    dst_path=$6
    target="$artifacts_root/$kind/$key"
    if verify_artifact "$kind" "$key" "$compat" "$build_id" "$target"; then
        ln -s "$target" "$dst_path"
        return 0
    fi
    if [ -e "$target" ] || [ -L "$target" ]; then
        corrupt="$artifacts_root/$kind/.corrupt.$$.$key"
        rm -rf "$corrupt"
        mv "$target" "$corrupt" 2>/dev/null || true
        rm -rf "$corrupt"
    fi
    if [ -n "$reuse_path" ] && [ -L "$reuse_path" ]; then
        resolved=$(readlink "$reuse_path")
        if verify_artifact "$kind" "$key" "$compat" "$build_id" "$resolved"; then
            ln -s "$resolved" "$dst_path"
            return 0
        fi
        return 1
    fi
    if [ -n "$reuse_path" ] && [ -d "$reuse_path" ]; then
        if [ "$kind" = "web-build" ]; then
            [ -f "$reuse_path/BUILD_ID" ] || return 1
            [ "$(cat "$reuse_path/BUILD_ID" 2>/dev/null || true)" = "$build_id" ] || return 1
        fi
        mkdir -p "$artifacts_root/$kind"
        staging="$artifacts_root/$kind/.staging.$$.$key"
        clone_tree "$reuse_path" "$staging"
        write_artifact_meta "$staging" "$kind" "$key" "$compat" "$build_id"
        verify_artifact "$kind" "$key" "$compat" "$build_id" "$staging" || {
            rm -rf "$staging"
            return 1
        }
        publish_staged_artifact "$kind" "$key" "$compat" "$build_id" "$staging" || return 1
        verify_artifact "$kind" "$key" "$compat" "$build_id" "$target" || return 1
        ln -s "$target" "$dst_path"
        return 0
    fi
    return 1
}

started=$(date +%s)
release="$releases/$commit"
git clone -q --shared --no-checkout "$source_git_dir" "$release"
git -C "$release" -c advice.detachedHead=false checkout -q --detach "$commit"
test "$(git -C "$release" rev-parse HEAD)" = "$commit"
ln -s "$tools" "$release/.tools"

# One dependency and build cache for all releases, beside them and outside any
# checkout. Dev builds keep their own caches in the workspace.
MATCHFORGE_CACHE_ROOT="$releases/.cache"
mkdir -p "$MATCHFORGE_CACHE_ROOT"
export MATCHFORGE_CACHE_ROOT

cd "$release"
printf '%s\n' '/.tools' '/.local' '/.build' '/.venv' >> .git/info/exclude
FOOTBALL_PROJECT_ROOT="$release"
export FOOTBALL_PROJECT_ROOT
. ./scripts/toolchain.sh
mkdir .local
profile="$release/.local/preparation.tsv"
reused_file="$release/.local/reused-artifacts.tsv"
: > "$reused_file"
log_event() {
    printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1"
}
record_stage() {
    finished=$(date +%s)
    stage_duration=$((finished - started))
    printf '%s\t%s\n' "$1" "$stage_duration" >> "$profile"
    log_event "stage=$1 status=FINISHED duration=${stage_duration}s"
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
if [ -z "$reuse_release" ] || component_affected web; then
    if [ "${available:-0}" -lt "${MATCHFORGE_PREPARE_PARALLEL_MIN_MB:-6144}" ]; then
        mode=SERIAL
    fi
elif component_affected go || component_affected web_deps; then
    if [ "${available:-0}" -lt "${MATCHFORGE_PREPARE_LIGHT_PARALLEL_MIN_MB:-1536}" ]; then
        mode=SERIAL
    fi
fi
printf '%s\t%s\n' "$mode" "${available:-0}" > "$release/.local/preparation-mode"
echo "Preparation stages: $mode (${available:-0} MB of memory available)."
trap 'status=$?; wait; cleanup_staging; exit "$status"' EXIT
in_background() {
    name=$1
    shift
    log_event "stage=$name status=STARTED"
    (
        begun=$(date +%s)
        set +e
        (
            set -e
            "$@"
        ) > "$release/.local/$name.log" 2>&1
        rc=$?
        set -e
        elapsed=$(($(date +%s) - begun))
        if [ "$rc" -eq 0 ]; then
            printf '%s\t%s\n' "$name" "$elapsed" >> "$profile"
            log_event "stage=$name status=FINISHED duration=${elapsed}s"
        else
            log_event "stage=$name status=FAILED exit=$rc duration=${elapsed}s"
        fi
        exit "$rc"
    ) &
}
finish_background() {
    [ -n "$2" ] || return 0
    if wait "$2"; then result=0; else result=$?; fi
    cat "$release/.local/$1.log"
    rm -f "$release/.local/$1.log"
    return "$result"
}

install_python_release_pth() {
    pth_venv=$1
    pth_line='import os, pathlib, sys; _r = os.environ.get("FOOTBALL_PROJECT_ROOT") or os.environ.get("MATCHFORGE_REPO_ROOT") or str(pathlib.Path(sys.prefix).parent); _s = os.path.join(_r, "python", "football", "src"); (sys.path.insert(0, _s) if os.path.isdir(_s) and _s not in sys.path else None); (sys.path.insert(1, _r) if os.path.isdir(os.path.join(_r, "scripts")) and _r not in sys.path else None)'
    pth_written=0
    for site_dir in "$pth_venv"/lib/python*/site-packages; do
        if [ -d "$site_dir" ]; then
            printf '%s\n' "$pth_line" > "$site_dir/_matchforge_release.pth"
            pth_written=1
        fi
    done
    [ "$pth_written" -eq 1 ]
}

uv_version=$(uv --version)
python_interp=$(uv python find 2>/dev/null || true)
if [ -n "$python_interp" ] && [ -x "$python_interp" ]; then
    python_ver=$("$python_interp" --version 2>/dev/null || printf '%s' "$python_interp")
else
    python_ver=${python_interp:-unknown}
fi
python_deps_key=$(
    {
        uname -sm
        printf '%s\n' "$uv_version"
        printf '%s\n' "$python_ver"
        printf 'python-env-v1-no-dev\n'
        for f in pyproject.toml uv.lock; do
            [ -f "$f" ] && cat "$f"
        done
    } | shasum -a 256 | cut -d " " -f 1
)

python_smoke_check() {
    if [ -d "$release/python/football/src/football" ] && [ -f "$release/scripts/manual_backup.py" ]; then
        "$release/.venv/bin/python" -c 'import football, scripts.manual_backup'
    elif [ -f "$release/scripts/manual_backup.py" ]; then
        "$release/.venv/bin/python" -c 'import scripts.manual_backup'
    fi
}

python_environment() {
    # Content-addressed, production-only (--no-dev --no-install-project) Python
    # environments shared across releases via .artifacts/python-env/<key>.
    # _matchforge_release.pth resolves python/football/src and scripts/ from
    # each release's own directory (via FOOTBALL_PROJECT_ROOT or sys.prefix),
    # so releases sharing one .venv stay strictly isolated to their commit.
    #
    # The key covers every input of the environment (platform, uv, Python,
    # pyproject.toml, uv.lock), so a verified environment under it is reused even
    # on a full build or a python_deps change. The serving release, its operation
    # worker and detached operation jobs run from it: deleting it to rebuild the
    # same key failed the worker with exit 126 (13 December 2026, 32 rebuilds in
    # four days). A broken one is replaced only after its successor is built.
    target="$artifacts_root/python-env/$python_deps_key"
    if verify_artifact python-env "$python_deps_key" "$python_deps_key" "" "$target"; then
        ln -s "$target" "$release/.venv"
        if python_smoke_check; then
            record_reused python_env REUSED
            return 0
        fi
        rm -f "$release/.venv"
    fi
    mkdir -p "$artifacts_root/python-env"
    staging="$artifacts_root/python-env/.staging.$$.$python_deps_key"
    rm -rf "$staging"
    if component_affected python_deps ||
        ! UV_PROJECT_ENVIRONMENT="$staging" UV_COMPILE_BYTECODE=false uv sync --locked --no-dev --no-install-project --offline; then
        rm -rf "$staging"
        UV_PROJECT_ENVIRONMENT="$staging" UV_COMPILE_BYTECODE=false uv sync --locked --no-dev --no-install-project
    fi
    install_python_release_pth "$staging"
    write_artifact_meta "$staging" python-env "$python_deps_key" "$python_deps_key" ""
    verify_artifact python-env "$python_deps_key" "$python_deps_key" "" "$staging"
    # Only now move the broken environment aside, so its users lose it for the
    # length of two renames rather than a whole uv sync.
    if [ -e "$target" ] || [ -L "$target" ]; then
        corrupt="$artifacts_root/python-env/.corrupt.$$.$python_deps_key"
        rm -rf "$corrupt"
        mv "$target" "$corrupt" 2>/dev/null || true
    fi
    publish_staged_artifact python-env "$python_deps_key" "$python_deps_key" "" "$staging"
    rm -rf "$artifacts_root/python-env/.corrupt.$$.$python_deps_key"
    ln -s "$target" "$release/.venv"
    python_smoke_check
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
    lock_sha=""
    if [ -f uv.lock ]; then
        lock_sha=$(shasum -a 256 uv.lock | cut -d " " -f 1)
    fi
    make build-go CODE_COMMIT_SHA="$commit" \
        DEPENDENCY_LOCK_SHA256="$lock_sha" \
        BUILD_WORKTREE_STATE=clean \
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
node_version=$(node --version)
pnpm_version=$(cd web && pnpm --version)
web_deps_key=$(
    {
        uname -sm
        printf '%s\n%s\n' "$node_version" "$pnpm_version"
        cat web/package.json web/pnpm-lock.yaml
    } | shasum -a 256 | cut -d " " -f 1
)
web_build_compat_key=$(
    {
        printf '%s\n%s\n' "$node_version" "$pnpm_version"
        cat web/package.json web/pnpm-lock.yaml web/tsconfig.json web/next.config.*
        printf '%s\n' "${MATCHFORGE_BUILD_FINGERPRINT:-}"
    } | shasum -a 256 | cut -d " " -f 1
)
web_build_compat_short=$(printf '%s' "$web_build_compat_key" | cut -c 1-16)
web_reused=0
if ! component_affected web && ! component_affected web_deps && [ -n "$reuse_release" ] &&
    [ -f "$reuse_release/web/.next/BUILD_ID" ] && [ -d "$reuse_release/web/node_modules" ]; then
    begun=$(date +%s)
    log_event "stage=next_build status=STARTED mode=REUSE"
    reuse_web_id=$(cat "$reuse_release/web/.next/BUILD_ID")
    reuse_web_key="${reuse_web_id}-${web_build_compat_short}"
    if link_or_seed_artifact web-deps "$web_deps_key" "$web_deps_key" "" "$reuse_release/web/node_modules" "$release/web/node_modules" &&
        link_or_seed_artifact web-build "$reuse_web_key" "$web_build_compat_key" "$reuse_web_id" "$reuse_release/web/.next" "$release/web/.next"; then
        cat "$release/web/.next/BUILD_ID" > "$release/.local/reused-web-sha"
        printf 'REUSED\n' > "$release/.local/web-build-cache"
        record_reused web_deps REUSED
        record_reused web_build REUSED
        elapsed=$(($(date +%s) - begun))
        printf 'next_build\t%s\n' "$elapsed" >> "$profile"
        log_event "stage=next_build status=FINISHED duration=${elapsed}s mode=REUSE"
        started=$(date +%s)
        web_reused=1
    else
        rm -f "$release/web/node_modules" "$release/web/.next"
        log_event "stage=next_build status=REUSE_REJECTED"
    fi
fi
if [ "$web_reused" -eq 0 ]; then
    web_runtime_deps() {
        if ! component_affected web_deps &&
            link_or_seed_artifact web-deps "$web_deps_key" "$web_deps_key" "" "${reuse_release:+$reuse_release/web/node_modules}" "$release/web/node_modules"; then
            record_reused web_deps REUSED
            return 0
        fi
        make web-install
        store_artifact web-deps "$web_deps_key" "$web_deps_key" "" "$release/web/node_modules"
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
    next_cpus=${MATCHFORGE_NEXT_BUILD_CPUS:-}
    if [ -z "$next_cpus" ]; then
        if [ "${available:-0}" -lt 4096 ]; then
            next_cpus=2
        elif [ "${available:-0}" -lt 6144 ]; then
            next_cpus=3
        fi
    fi
    next_node_options=${NODE_OPTIONS:-}
    case " $next_node_options " in
        *" --max-old-space-size="*) ;;
        *)
            if [ "${available:-0}" -lt 6144 ]; then
                next_node_options="${next_node_options:+$next_node_options }--max-old-space-size=3072"
            fi
            ;;
    esac
    started=$(date +%s)
    log_event "stage=next_build status=STARTED mode=BUILD"
    if MATCHFORGE_WEB_BUILD_STATUS="$release/.local/web-build-cache" \
        NEXT_PUBLIC_MATCHFORGE_BUILD_TIME="$built_at" \
        MATCHFORGE_NEXT_BUILD_CPUS="$next_cpus" \
        NODE_OPTIONS="$next_node_options" \
        "$helpers/release_web_build.sh" "$commit" "$release" "$MATCHFORGE_CACHE_ROOT/web-build" \
        "$release/web"; then
        store_artifact web-build "${commit}-${web_build_compat_short}" "$web_build_compat_key" "$commit" "$release/web/.next"
        record_reused web_build BUILT
        record_stage next_build
    else
        rc=$?
        log_event "stage=next_build status=FAILED exit=$rc duration=$(($(date +%s) - started))s"
        exit "$rc"
    fi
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
