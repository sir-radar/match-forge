#!/bin/sh
# Start the production Next.js server from a release's web directory.
#
# Releases share content-addressed web artifacts: web/node_modules and web/.next
# are symlinks into releases/.artifacts. Node resolves the build's
# require("next/...") from the build's real path, which has no node_modules above
# it, so the build depends on NODE_PATH. pnpm's node_modules/.bin/next shim bakes
# in the NODE_PATH of the release that first installed the shared dependencies,
# and that release is later garbage-collected. Set NODE_PATH from this release
# instead, and refuse to start when the build cannot load the Next runtime.
set -eu

web=$(cd "${1:?usage: release_web_start.sh WEB_DIR [next start args...]}" && pwd -P)
shift
cd "$web"

NODE_PATH="$web/node_modules"
export NODE_PATH

# Resolve from the build's real location, as Next does when it loads a route.
if ! (cd .next/server && node -e '
for (const runtime of ["app-page", "app-route"]) {
  require.resolve(`next/dist/compiled/next-server/${runtime}.runtime.prod.js`);
}' >/dev/null); then
    echo "Cannot start web: the build cannot resolve the Next.js runtime from $NODE_PATH." >&2
    exit 1
fi

exec node node_modules/next/dist/bin/next start "$@"
