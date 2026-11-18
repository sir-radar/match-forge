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

# Python creates bytecode on import. Compiling every installed dependency
# ahead of time adds a full environment scan before a release can start.
UV_COMPILE_BYTECODE=false uv sync --locked
uv run --locked --no-sync python -c 'import scripts.manual_backup'
record_stage python_environment

# CI builds the Python distribution and Rust workspace when applicable.
# The services run from the locked Python environment and the two Go binaries.
built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
make build-go CODE_COMMIT_SHA="$commit" API_BUILD_VERSION="matchforge-$commit" API_BUILD_TIME="$built_at"
record_stage go_build
make web-install
record_stage web_dependencies
NEXT_PUBLIC_MATCHFORGE_BUILD_SHA="$commit" NEXT_PUBLIC_MATCHFORGE_BUILD_TIME="$built_at" make web-build
record_stage next_build
# The webpack, SWC and type-check caches serve only the build and would miss
# in the next release anyway: webpack keys them to absolute paths, and each
# release builds in its own directory. Keep .previewinfo and .rscinfo, which
# hold this build's keys.
rm -rf web/.next/cache/webpack web/.next/cache/swc web/.next/cache/.tsbuildinfo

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
