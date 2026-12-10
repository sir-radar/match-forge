#!/bin/sh
# Build one commit's Next.js app in a persistent directory and copy the output
# into its release.
#
# Webpack keys its cache by absolute paths, so a cache inside each release
# directory never hits. Building every release at the same path keeps the
# webpack, SWC and TypeScript caches valid. The build is still compiled for
# this exact commit: BUILD_ID and the embedded build SHA come from it, Git
# proves the checked-out sources are that commit, and a change to anything
# that is not tracked by those caches' own invalidation (toolchain, lockfile,
# config, build variables) starts from an empty cache.
set -eu

commit=${1:?usage: release_web_build.sh COMMIT SOURCE_REPOSITORY BUILD_DIRECTORY RELEASE_WEB}
source=${2:?Specify a Git repository that holds the commit}
build=${3:?Specify the persistent build directory}
target=${4:?Specify the release web directory}
status_file=${MATCHFORGE_WEB_BUILD_STATUS:-/dev/null}

if [ ! -d "$build/.git" ]; then
    rm -rf "$build"
    mkdir -p "$build"
    git -C "$build" init -q
    git -C "$build" sparse-checkout set web
fi
# Fetch only this commit. Checkout rewrites changed files only, so unchanged
# sources keep their timestamps for webpack's snapshot checks.
git -C "$build" fetch -q --no-tags --depth=1 "$source" "$commit"
git -C "$build" -c advice.detachedHead=false checkout -q -f --detach "$commit"
# Remove everything Git does not track except the dependencies and caches.
git -C "$build" clean -q -ffdx \
    -e /web/node_modules/ -e /web/.next/ -e /web/tsconfig.tsbuildinfo
test "$(git -C "$build" rev-parse HEAD)" = "$commit"
# Every tracked file matches the commit (untracked files were just removed).
test -z "$(git -C "$build" status --porcelain --untracked-files=no)"

cd "$build/web"
key=$(
    {
        node --version
        pnpm --version
        cat package.json pnpm-lock.yaml tsconfig.json next.config.*
        # Build variables are public and compiled into the bundle.
        printf '%s\n' "${MATCHFORGE_BUILD_FINGERPRINT:-}"
    } | shasum -a 256 | cut -d " " -f 1
)
cache_key=.next/cache/matchforge-cache-key
cache=COLD
if [ "$(cat "$cache_key" 2>/dev/null || true)" = "$key" ]; then
    cache=WARM
    # Keep the compiler caches and Next.js's preview and server-action keys,
    # which it keeps with a persisted cache by design (regenerating them
    # recompiles every module that embeds them). Fetched data and images start
    # empty for every release, as before.
    find .next/cache -mindepth 1 -maxdepth 1 ! -name webpack ! -name swc \
        ! -name .tsbuildinfo ! -name .previewinfo ! -name .rscinfo \
        ! -name matchforge-cache-key ! -name matchforge-pnpm-lock-hash -exec rm -rf {} +
else
    rm -rf .next tsconfig.tsbuildinfo
fi
rm -f .next/BUILD_ID

lock_hash=$(cat package.json pnpm-lock.yaml | shasum -a 256 | cut -d " " -f 1)
lock_cache=.next/cache/matchforge-pnpm-lock-hash
if [ ! -f node_modules/.modules.yaml ] || [ "$(cat "$lock_cache" 2>/dev/null || true)" != "$lock_hash" ]; then
    pnpm install --frozen-lockfile
    mkdir -p .next/cache
    printf '%s\n' "$lock_hash" > "$lock_cache"
fi
build_web() {
    NEXT_PUBLIC_MATCHFORGE_BUILD_SHA="$commit" pnpm build
}
if ! build_web; then
    if [ "$cache" = COLD ]; then
        exit 1
    fi
    # Do not report a commit as broken because of a damaged cache: retry once
    # from an empty cache, which is exactly the previous cold build.
    echo "Next.js build failed with a warm cache; retrying with an empty cache." >&2
    cache=RESET
    rm -rf .next tsconfig.tsbuildinfo
    build_web
fi
test "$(cat .next/BUILD_ID)" = "$commit"
printf '%s\n' "$key" > "$cache_key"

# The release gets the build output, not the caches that serve only the build.
rm -rf "$target/.next"
mkdir -p "$target"
if cp -cR .next "$target/.next" 2>/dev/null; then
    rm -rf "$target/.next/cache/webpack" "$target/.next/cache/swc" \
        "$target/.next/cache/.tsbuildinfo" "$target/.next/cache/matchforge-cache-key" \
        "$target/.next/cache/matchforge-pnpm-lock-hash"
else
    rm -rf "$target/.next"
    mkdir -p "$target/.next"
    rsync -a --delete \
        --exclude /cache/webpack/ --exclude /cache/swc/ --exclude /cache/.tsbuildinfo \
        --exclude /cache/matchforge-cache-key --exclude /cache/matchforge-pnpm-lock-hash \
        .next/ "$target/.next/"
fi
test "$(cat "$target/.next/BUILD_ID")" = "$commit"
printf '%s\n' "$cache" > "$status_file"
