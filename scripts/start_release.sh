#!/bin/sh
# Launch one service from a merged, CI-validated application release.
set -eu

service=${1:?usage: start_release.sh api|web RELEASE_DIR RUNTIME_ENV}
case "$service" in api|web) ;; *) exit 2 ;; esac
release=$(cd "${2:?Specify a prepared release}" && pwd -P)
runtime_env=${3:?Specify the protected runtime environment file}
commit=${release##*/}
authorization="$release/.build/authorization.json"

# A merge into main authorizes its release. The release agent writes this record
# only after the exact commit is on main's first-parent history as GitHub's merge of
# its PR (issue #448); CI is advisory.
release_id=$(python3 - "$commit" "$runtime_env" "$authorization" <<'PY'
import json
import os
import re
import stat
import sys
from pathlib import Path

commit, runtime_env, authorization = sys.argv[1:]
try:
    for filename in (runtime_env, authorization):
        path = Path(filename)
        info = path.lstat()
        if (not path.is_absolute() or not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError("Use absolute, owner-only regular runtime and authorization files.")
    record = json.loads(Path(authorization).read_text())
    if (
        not re.fullmatch(r"[0-9a-f]{40}", commit)
        or record["operation"] != "DEPLOY_APPLICATION"
        or record["candidate_sha"] != commit
        or record["authorized_by"] != "MERGE_TO_MAIN"
        or not (
            record["ci"] == "SUCCESS"
            or (
                record["ci"] == "NOT_REQUIRED"
                and record.get("ci_source") == "nonblocking_owner_window"
                and str(record.get("ci_policy", "")).startswith("CI_NONBLOCKING ")
            )
            or (
                # Issue #448: the owner's manual merge authorizes release.
                record["ci"] == "NOT_REQUIRED"
                and record.get("ci_source") == "owner_manual_merge"
                and str(record.get("ci_policy", "")).startswith("OWNER_MANUAL_MERGE ")
            )
        )
        or not all(isinstance(record[k], str) and record[k].strip() for k in ("reference", "release_id"))
    ):
        raise ValueError("Release authorization must match a merged commit and its policy.")
    print(record["release_id"])
except (KeyError, OSError, TypeError, ValueError) as error:
    sys.exit(f"Cannot start release: {error}")
PY
)

cd "$release"
test "$(git rev-parse HEAD)" = "$commit"
dirty=$(git status --porcelain --untracked-files=no)
test -z "$dirty"
if [ -f .build/reused-web-sha ]; then
    test "$(cat web/.next/BUILD_ID)" = "$(cat .build/reused-web-sha)"
else
    test "$(cat web/.next/BUILD_ID)" = "$commit"
fi
shasum -a 256 -c .build/sha256 >&2
set -a
. "$runtime_env"
set +a
export MATCHFORGE_REPO_ROOT="$release" FOOTBALL_PROJECT_ROOT="$release"
state=$(cd .local && pwd -P)
test "${state##*/}" = .local
export MATCHFORGE_RUNTIME_WORKSPACE="${state%/.local}"
export FOOTBALL_CODE_COMMIT_SHA="$commit"
export UV_PROJECT_ENVIRONMENT="$release/.venv" UV_NO_SYNC=true
MATCHFORGE_DEPLOYED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
export MATCHFORGE_DEPLOYED_AT MATCHFORGE_RELEASE_ID="$release_id"
MATCHFORGE_BUILD_TIME=$(cat .build/build-time)
export MATCHFORGE_BUILD_TIME
PATH="$release/.build/bin:$release/.tools/bin:$PATH"
export PATH

case "$service" in
    api)
        FOOTBALL_DEPENDENCY_LOCK_SHA256=$(shasum -a 256 uv.lock | cut -d " " -f 1)
        export FOOTBALL_DEPENDENCY_LOCK_SHA256
        case ${FOOTBALL_DATA_ROOT:-} in /*) ;; *)
            echo "FOOTBALL_DATA_ROOT must be absolute for a release." >&2
            exit 2 ;;
        esac
        MATCHFORGE_MIGRATION_VERSION=$(.venv/bin/python -m scripts.release_schema_guard)
        export MATCHFORGE_MIGRATION_VERSION
        # V3 role split (ADR 0006): runtime.env's DATABASE_URL is the operations
        # login. The API serves on its scoped role when one is configured and
        # keeps the operations URL only for storage management and backups.
        if [ -n "${MATCHFORGE_API_DATABASE_URL:-}" ]; then
            MATCHFORGE_ADMIN_DATABASE_URL=$DATABASE_URL
            DATABASE_URL=$MATCHFORGE_API_DATABASE_URL
            export MATCHFORGE_ADMIN_DATABASE_URL DATABASE_URL
        fi
        unset MATCHFORGE_API_DATABASE_URL MATCHFORGE_MIGRATION_DATABASE_URL
        exec .build/bin/football-api
        ;;
    web)
        # The web server talks to the API only; it gets no database credentials.
        for name in $(env | sed -n 's/^\([A-Z0-9_]*DATABASE_URL\)=.*/\1/p'); do
            unset "$name"
        done
        cd web
        # Keep the production server as the process the operator starts and stops.
        exec ./node_modules/.bin/next start --hostname 127.0.0.1
        ;;
esac
