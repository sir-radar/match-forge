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
source=$(cd "$(dirname "$0")/.." && pwd -P)
tools=$(cd "$source/.tools" && pwd -P)

if ! printf '%s\n' "$commit" | grep -Eq '^[0-9a-f]{40}$' ||
    ! git -C "$source" cat-file -e "$commit^{commit}"; then
    echo "Expected a full, locally available commit SHA." >&2
    exit 2
fi

release="$releases/$commit"
mkdir "$release"
git -C "$release" init -q
git -C "$release" fetch -q --no-tags --depth=1 "$source" "$commit"
git -C "$release" -c advice.detachedHead=false checkout -q --detach "$commit"
ln -s "$tools" "$release/.tools"

cd "$release"
printf '%s\n' '/.tools' '/.local' '/.build' >> .git/info/exclude
FOOTBALL_PROJECT_ROOT="$release"
export FOOTBALL_PROJECT_ROOT
. ./scripts/toolchain.sh
uv sync --locked --compile-bytecode
uv run --locked --no-sync python -c 'import scripts.manual_backup'
make build CODE_COMMIT_SHA="$commit" API_BUILD_VERSION="matchforge-$commit"
make web-install
NEXT_PUBLIC_MATCHFORGE_BUILD_SHA="$commit" make web-build

test "$(cat web/.next/BUILD_ID)" = "$commit"
dirty=$(git status --porcelain)
test -z "$dirty"
mv .local .build
ln -s "$workspace/.local" .local
shasum -a 256 .build/bin/football-api .build/bin/matchforge-storage > .build/sha256
printf '%s\n' "$release"
