"""Run the release agent's migration rules locally before a PR is opened or updated.

    make migration-safety-check                  # this branch against origin/main
    make migration-safety-check BASE=<ref> HEAD=<ref>

It resolves a comparison and then calls scripts.release_risk.check_migrations,
the same check CI and the release agent apply. It adds no rules of its own.
It reads Git objects only: no database, network, GitHub Actions or secrets.
Uncommitted SQL is refused because only committed SQL can be delivered.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from scripts.release_risk import (
    UNRELEASED_MIGRATION_REMOVALS,
    check_migrations,
    git,
    migration_blobs,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE = "origin/main"
# Paths whose uncommitted state would make the check describe the wrong tree.
WATCHED = (
    "infrastructure/migrations",
    "scripts/storage-integration-tests.txt",
    "tests/integration",
)


class SafetyError(Exception):
    """A comparison that cannot be checked; the message says what to do."""


def resolve(root: Path, ref: str, name: str) -> str:
    try:
        return git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").decode().strip()
    except subprocess.CalledProcessError:
        hint = " Run `git fetch origin main` first." if ref == DEFAULT_BASE else ""
        raise SafetyError(f"{name} {ref!r} is not a commit in this repository.{hint}") from None


def uncommitted(root: Path) -> list[str]:
    status = git(root, "status", "--porcelain", "--untracked-files=all", "--", *WATCHED)
    return [line[3:] for line in status.decode().splitlines() if line.strip()]


def comparison(root: Path, base: str | None, head: str | None) -> tuple[str, str]:
    """Explicit refs are used as given; the default is this branch's fork point from main."""
    if head is None and (dirty := uncommitted(root)):
        raise SafetyError(
            "Commit these first; the check reads committed SQL only: " + ", ".join(dirty)
        )
    head_sha = resolve(root, head or "HEAD", "HEAD")
    if base is not None:
        return resolve(root, base, "BASE"), head_sha
    main = resolve(root, DEFAULT_BASE, "BASE")
    try:
        fork = git(root, "merge-base", main, head_sha).decode().strip()
    except subprocess.CalledProcessError:
        raise SafetyError(f"HEAD shares no history with {DEFAULT_BASE}; pass BASE=<ref>.") from None
    main_blobs = migration_blobs(root, main)
    head_blobs = migration_blobs(root, head_sha)
    missing = sorted(
        version
        for version in (main_blobs.keys() - head_blobs.keys())
        if UNRELEASED_MIGRATION_REMOVALS.get(version) != main_blobs[version]
    )
    if missing:
        raise SafetyError(
            f"{DEFAULT_BASE} has migration(s) {', '.join(map(str, missing))}"
            f" that this branch lacks. Merge or rebase onto {DEFAULT_BASE}"
            " so versions are ordered against current main."
        )
    return fork, head_sha


def run(root: Path, base: str | None, head: str | None) -> int:
    try:
        base_sha, head_sha = comparison(root, base, head)
    except SafetyError as error:
        print(f"migration-safety-check: error: {error}", file=sys.stderr)
        return 2
    result = check_migrations(root, base_sha, head_sha)
    print(f"migration-safety-check base={base_sha} head={head_sha}")
    for item in result["accepted"]:
        print(
            f"  ok   {item['path']}: declared {item['effect']}, detected"
            f" {item['detected_effect']}, previous build compatible:"
            f" {str(item['previous_build_compatible']).lower()}"
        )
    for problem in result["problems"]:
        print(f"  FAIL {problem['path']}:{problem['line']}: {problem['message']}")
    added = len(result.get("added_migrations", []))
    if result["problems"]:
        print(f"FAILED: {len(result['problems'])} problem(s); fix before opening or updating a PR.")
        return 1
    print(f"PASSED: {added} new migration(s) checked.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Check migration release safety locally.")
    parser.add_argument(
        "--base", help=f"commit to compare against (default: fork from {DEFAULT_BASE})"
    )
    parser.add_argument("--head", help="commit to check (default: HEAD, which must be clean)")
    args = parser.parse_args()
    raise SystemExit(run(ROOT, args.base or None, args.head or None))


if __name__ == "__main__":
    main()
