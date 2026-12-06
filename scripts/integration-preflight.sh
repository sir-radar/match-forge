#!/bin/sh
# Refuse an integration run whose selected tests need build artifacts or tools that
# are missing or stale, before any database is created (#910: a run without
# `make build` spent an hour and failed 13 API and browser tests).
#
# Usage: integration-preflight.sh <test file>...   (from the project root)
set -eu

root=${FOOTBALL_PROJECT_ROOT:-$(pwd)}
needs_api=0
needs_browser=0
for test_file in "$@"; do
	[ -f "$root/$test_file" ] || continue
	if grep -Eq '\.local/bin/football-api|running_application' "$root/$test_file"; then
		needs_api=1
	fi
	if grep -q '"playwright"' "$root/$test_file"; then
		needs_browser=1
		needs_api=1
	fi
done

failed=0
if [ "$needs_api" -eq 1 ]; then
	binary="$root/.local/bin/football-api"
	if [ ! -x "$binary" ]; then
		printf 'Integration preflight: %s is missing; run make build-go (or make build) first\n' ".local/bin/football-api" >&2
		failed=1
	else
		newer=$(find "$root/go" -name '*.go' -newer "$binary" -print 2>/dev/null | head -n 1)
		if [ -n "$newer" ]; then
			printf 'Integration preflight: .local/bin/football-api is older than %s; run make build-go\n' "${newer#"$root"/}" >&2
			failed=1
		fi
	fi
fi
if [ "$needs_browser" -eq 1 ] && [ ! -x "$root/web/node_modules/.bin/playwright" ]; then
	printf 'Integration preflight: web/node_modules/.bin/playwright is missing; run pnpm install in web\n' >&2
	failed=1
fi
[ "$failed" -eq 0 ] || exit 8
