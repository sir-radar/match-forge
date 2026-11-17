#!/bin/sh
# Launch one service from an explicitly approved application release.
set -eu

service=${1:?usage: start_release.sh api|web RELEASE_DIR RUNTIME_ENV OWNER_APPROVAL}
case "$service" in api|web) ;; *) exit 2 ;; esac
release=$(cd "${2:?Specify a prepared release}" && pwd -P)
runtime_env=${3:?Specify the protected runtime environment file}
approval=${4:?Specify the protected owner deployment approval}
commit=${release##*/}

python3 - "$commit" "$runtime_env" "$approval" <<'PY'
import json
import os
import re
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

commit, runtime_env, approval = sys.argv[1:]
try:
    for filename in (runtime_env, approval):
        path = Path(filename)
        info = path.lstat()
        if (not path.is_absolute() or not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError("Use an absolute, owner-only regular file for runtime and approval.")
    decision = json.loads(Path(approval).read_text())
    expires = decision["expires_at"]
    if (
        not re.fullmatch(r"[0-9a-f]{40}", commit)
        or decision["operation"] != "DEPLOY_APPLICATION"
        or decision["candidate_sha"] != commit
        or not isinstance(decision["reference"], str)
        or not decision["reference"].strip()
        or not isinstance(expires, str)
        or datetime.fromisoformat(expires.replace("Z", "+00:00")) <= datetime.now(timezone.utc)
    ):
        raise ValueError("Deployment approval must be current and match the exact commit.")
except (KeyError, OSError, TypeError, ValueError) as error:
    sys.exit(f"Cannot start release: {error}")
PY

cd "$release"
test "$(git rev-parse HEAD)" = "$commit"
dirty=$(git status --porcelain)
test -z "$dirty"
test "$(cat web/.next/BUILD_ID)" = "$commit"
shasum -a 256 -c .build/sha256 >&2
set -a
. "$runtime_env"
set +a
export MATCHFORGE_REPO_ROOT="$release" FOOTBALL_PROJECT_ROOT="$release"
state=$(cd .local && pwd -P)
test "${state##*/}" = .local
export MATCHFORGE_RUNTIME_WORKSPACE="${state%/.local}"
export FOOTBALL_CODE_COMMIT_SHA="$commit"
FOOTBALL_DEPENDENCY_LOCK_SHA256=$(shasum -a 256 uv.lock | cut -d " " -f 1)
export FOOTBALL_DEPENDENCY_LOCK_SHA256
export UV_PROJECT_ENVIRONMENT="$release/.venv" UV_NO_SYNC=true
MATCHFORGE_DEPLOYED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
export MATCHFORGE_DEPLOYED_AT
PATH="$release/.build/bin:$release/.tools/bin:$PATH"
export PATH

case "$service" in
    api)
        case ${FOOTBALL_DATA_ROOT:-} in /*) ;; *)
            echo "FOOTBALL_DATA_ROOT must be absolute for a release." >&2
            exit 2 ;;
        esac
        PGOPTIONS="${PGOPTIONS:-} -c default_transaction_read_only=on" \
            ./scripts/check-migrations-current.sh infrastructure/migrations
        exec .build/bin/football-api
        ;;
    web)
        cd web
        # Keep the production server as the process the operator starts and stops.
        exec ./node_modules/.bin/next start --hostname 127.0.0.1
        ;;
esac
