#!/bin/sh

if [ -z "${FOOTBALL_PROJECT_ROOT:-}" ]; then
	FOOTBALL_PROJECT_ROOT=$(pwd)
fi

FOOTBALL_TOOLS_DIR="$FOOTBALL_PROJECT_ROOT/.tools"
FOOTBALL_TOOLS_BIN="$FOOTBALL_TOOLS_DIR/bin"
FOOTBALL_GO_ROOT="$FOOTBALL_TOOLS_DIR/go/1.27.3"
FOOTBALL_RUSTUP_HOME="${RUSTUP_HOME:-$HOME/.rustup}"
FOOTBALL_RUST_BIN="$FOOTBALL_RUSTUP_HOME/toolchains/1.97.1-aarch64-apple-darwin/bin"

PATH="$FOOTBALL_TOOLS_BIN:$FOOTBALL_GO_ROOT/bin:$FOOTBALL_RUST_BIN:$PATH"
# Release builds set MATCHFORGE_CACHE_ROOT so every release reuses one cache.
# uv.lock hashes and go.sum verify each download, and Go keys its build cache
# by content, so a shared cache cannot change what is built.
# For the same reason a linked worktree uses the primary checkout's caches:
# separate copies cost 1-2 GB per worktree and blocked worktree cleanup.
FOOTBALL_SHARED_LOCAL="$FOOTBALL_PROJECT_ROOT/.local"
football_common_dir=$(git -C "$FOOTBALL_PROJECT_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
case "$football_common_dir" in
*/.git)
	if [ -d "${football_common_dir%/.git}/.local" ]; then
		FOOTBALL_SHARED_LOCAL="${football_common_dir%/.git}/.local"
	fi
	;;
esac
unset football_common_dir
FOOTBALL_CACHE_ROOT="${MATCHFORGE_CACHE_ROOT:-$FOOTBALL_SHARED_LOCAL}"
UV_CACHE_DIR="$FOOTBALL_CACHE_ROOT/uv-cache"
GOCACHE="$FOOTBALL_CACHE_ROOT/go-cache"
GOMODCACHE="$FOOTBALL_CACHE_ROOT/go-mod-cache"
GOBIN="$FOOTBALL_TOOLS_BIN"
GOLANGCI_LINT_CACHE="$FOOTBALL_SHARED_LOCAL/golangci-lint-cache"

export FOOTBALL_PROJECT_ROOT FOOTBALL_TOOLS_DIR FOOTBALL_TOOLS_BIN
export FOOTBALL_GO_ROOT FOOTBALL_RUSTUP_HOME FOOTBALL_RUST_BIN
export PATH UV_CACHE_DIR GOCACHE GOMODCACHE GOBIN GOLANGCI_LINT_CACHE

# Release builds also share one Cargo target directory. Cargo fingerprints
# every unit by its inputs and locks the directory while building, so reuse is
# safe. Development checkouts keep their own target/.
if [ -n "${MATCHFORGE_CACHE_ROOT:-}" ]; then
	CARGO_TARGET_DIR="$MATCHFORGE_CACHE_ROOT/cargo-target"
	export CARGO_TARGET_DIR
fi
