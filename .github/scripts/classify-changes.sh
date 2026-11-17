#!/usr/bin/env bash
set -euo pipefail

base=${1:-}
mode=${2:-pr}
reason=
selected=
go_checks=false
numerical=false

select_checks() {
  local job
  for job; do
    case ",$selected," in
      *",\"$job\","*) ;;
      *) selected+=${selected:+,}\"$job\" ;;
    esac
  done
}

full_ci() {
  reason=$1
  select_checks python go rust frontend live storage
  go_checks=true
  numerical=true
}

select_path() {
  local path=$1
  case "$path" in
    docs/project-status.json|docs/evidence/owner-decision-*.json|docs/evidence/v4-issue-02-*.json|docs/evaluation/*.json|docs/contracts/*.json|schemas/*|*.schema.json)
      full_ci shared-contract ;;
    *.md|*.mdx|*.rst)
      ;;
    docs/*.json)
      # A deleted or renamed input may still have consumers in the old tree.
      if git grep -IFq -e "${path##*/}" "$base" HEAD -- \
        ':(exclude,glob)**/*.md' ':(exclude,glob)**/*.mdx' ':(exclude,glob)**/*.rst' \
        ":(exclude,top,literal)$path"; then
        full_ci referenced-docs-input
      elif [[ $? != 1 ]]; then
        full_ci uncertain-docs-input
      fi
      ;;
    infrastructure/migrations/*)
      full_ci migrations ;;
    .github/*|scripts/*|infrastructure/*|compose.yaml|.env.example|Makefile)
      full_ci ci-or-operations ;;
    python/football/src/football/contracts/*|config/*|data/*)
      full_ci shared-input ;;
    pyproject.toml|uv.lock|.python-version)
      full_ci python-runtime ;;
    python/football/src/football/forecasting/dixon_coles*.py|python/football/tests/test_dixon_coles_shared_match_pace.py|python/football/tests/test_market_projection.py)
      select_checks python
      numerical=true ;;
    python/football/src/football/storage/*)
      full_ci storage-operations ;;
    python/football/src/football/forecasting/*|python/football/src/football/datasets/*|python/football/src/football/temporal/*)
      select_checks python go frontend live storage
      numerical=true ;;
    python/football/src/football/normalization/*|python/football/src/football/reports/*)
      select_checks python ;;
    python/football/src/*)
      # Python workers write the state the Go API and browser serve. Keep
      # live compatibility checks unless this is a pure forecasting module.
      select_checks python go frontend live storage ;;
    python/football/tests/*|tests/test_*.py)
      select_checks python ;;
    tests/integration/*)
      full_ci integration-harness ;;
    go/api/internal/storage/*|go/api/cmd/storage/*)
      full_ci storage-operations ;;
    go/api/internal/testdb/*|go/api/internal/app/admin_backup*|go/api/internal/app/admin_storage*|go/api/internal/app/admin_release*|go/api/internal/app/migration_*)
      full_ci storage-operations ;;
    go/api/internal/app/http_limits*.go)
      select_checks go go-serving
      go_checks=true ;;
    .golangci.yml)
      select_checks go
      go_checks=true ;;
    go/api/*_test.go)
      select_checks go storage
      go_checks=true ;;
    go/api/*)
      select_checks go frontend live storage
      go_checks=true ;;
    rust/*|Cargo.toml|Cargo.lock|rust-toolchain.toml)
      select_checks rust ;;
    web/app/api/*|web/lib/api.ts|web/lib/admin-server.ts|web/lib/contracts.ts|web/lib/live-events.ts|web/lib/*resolution*.ts|web/lib/owner-session.ts|web/package.json|web/pnpm-lock.yaml|web/next.config.*|web/playwright*.config.*|web/e2e/*backend*|web/e2e/*real*)
      select_checks frontend live go ;;
    web/*)
      select_checks frontend ;;
    *)
      full_ci unclassified-path ;;
  esac
}

case "$mode" in
  main|scheduled) full_ci "$mode" ;;
  pr) ;;
  *) printf 'Unknown CI mode: %s\n' "$mode" >&2; exit 2 ;;
esac

if [[ "$mode" == scheduled ]]; then
  select_checks rehearsal
elif [[ ! "$base" =~ ^[a-f0-9]{40}$ ]] ||
  ! git cat-file -e "$base^{commit}" 2>/dev/null; then
  [[ "$mode" != pr ]] || full_ci comparison-unavailable
else
  git diff --check "$base" HEAD >&2
  if [[ "$mode" == pr ]]; then
    changed_paths=$(mktemp)
    trap 'rm -f "$changed_paths"' EXIT
    if git diff --name-only --no-renames -z "$base" HEAD > "$changed_paths"; then
      while IFS= read -r -d '' path; do
        select_path "$path"
        [[ -z "$reason" ]] || break
      done < "$changed_paths"
    else
      full_ci comparison-unavailable
    fi
  fi
fi

# The storage suite includes the serving tests and API smoke checks.
case ",$selected," in
  *',"storage",'*) selected=${selected//,\"go-serving\"/} ;;
esac
plan="[$selected]"
if [[ -z "$reason" ]]; then
  if [[ "$plan" == '[]' ]]; then reason=documentation-only; else reason=component-selection; fi
fi
printf 'plan=%s\ngo_checks=%s\nnumerical=%s\nreason=%s\n' "$plan" "$go_checks" "$numerical" "$reason"
