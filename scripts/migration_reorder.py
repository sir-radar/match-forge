"""Integrate the target branch and renumber this branch's migrations after it.

    make migration-reorder            # also run by `make local-ci` with no BASE/HEAD

Goose refuses a migration that sorts before one a database already applied, so
a branch whose migrations were created before another PR's merged must take
new versions after the target's newest (scripts/release_risk.ordering_problem).
This merges the target branch when the branch lacks it, renames each added
migration (and its tests/integration/test_migration_<version>.py) to
consecutive UTC-timestamp versions in their original order, replaces the old
version as a whole token in files the branch changed and in the integration
manifest, and commits the result. It never edits a migration the target
branch already has. A merge conflict stops it for the author to resolve.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

from scripts.new_migration import INTEGRATION_MANIFEST
from scripts.release_risk import MIGRATION

TEST = "tests/integration/test_migration_{}.py"


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout


def migrations(root: Path, commit: str) -> dict[str, int]:
    names = git(root, "ls-tree", "-r", "--name-only", commit, "infrastructure/migrations")
    return {path: int(m[1]) for path in names.splitlines() if (m := MIGRATION.fullmatch(path))}


def after(version: int) -> int:
    stamp = dt.datetime.strptime(str(version), "%Y%m%d%H%M%S") + dt.timedelta(seconds=1)
    return int(stamp.strftime("%Y%m%d%H%M%S"))


def renumbering(target: dict[str, int], added: dict[str, int], now: dt.datetime) -> dict[int, int]:
    """Old to new versions, or nothing when every added version already follows the target."""
    newest = max(target.values(), default=0)
    ordered = sorted(set(added.values()))
    if not ordered or ordered[0] > newest:
        return {}
    version = max(int(now.astimezone(dt.UTC).strftime("%Y%m%d%H%M%S")), after(newest))
    mapping = {}
    for old in ordered:
        mapping[old] = version
        version = after(version)
    return mapping


def rename(root: Path, target: str, added: dict[str, int], mapping: dict[int, int]) -> list[str]:
    changed = set(git(root, "diff", "--name-only", target, "HEAD").splitlines())
    moved = []
    for path, old in sorted(added.items(), key=lambda item: item[1]):
        new = mapping[old]
        destination = path.replace(f"/{old}_", f"/{new}_", 1)
        git(root, "mv", path, destination)
        moved.append(f"{old} -> {new}")
        if (root / TEST.format(old)).exists():
            git(root, "mv", TEST.format(old), TEST.format(new))
            changed.discard(TEST.format(old))
            changed.add(TEST.format(new))
        changed.discard(path)
        changed.add(destination)
    tokens = re.compile(r"(?<![0-9])(" + "|".join(map(str, mapping)) + r")(?![0-9])")
    for name in sorted(changed | {INTEGRATION_MANIFEST}):
        file = root / name
        if not file.is_file():
            continue
        try:
            text = file.read_text()
        except UnicodeDecodeError:
            continue
        updated = tokens.sub(lambda m: str(mapping[int(m[1])]), text)
        if updated != text:
            file.write_text(updated)
            git(root, "add", name)
    return moved


def reconcile(root: Path, target: str, now: dt.datetime) -> list[str]:
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("Commit or set aside tracked changes before reconciling migrations.")
    if subprocess.run(
        ["git", "-C", str(root), "merge-base", "--is-ancestor", target, "HEAD"]
    ).returncode:
        merged = subprocess.run(
            ["git", "-C", str(root), "merge", "--no-edit", target], capture_output=True, text=True
        )
        if merged.returncode:
            subprocess.run(["git", "-C", str(root), "merge", "--abort"], capture_output=True)
            raise SystemExit(
                f"Merging {target} conflicts; resolve it, then rerun.\n{merged.stdout}"
            )
    base = migrations(root, target)
    added = {p: v for p, v in migrations(root, "HEAD").items() if p not in base}
    mapping = renumbering(base, added, now)
    if not mapping:
        return []
    moved = rename(root, target, added, mapping)
    git(root, "commit", "-q", "-m", f"Renumber migrations after {target}\n\n" + "\n".join(moved))
    return moved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Renumber this branch's migrations after the target branch."
    )
    parser.add_argument("--target", default="origin/main")
    parser.add_argument("--no-fetch", action="store_true")
    args = parser.parse_args(argv)
    root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
    if not args.no_fetch and args.target.startswith("origin/"):
        git(root, "fetch", "-q", "origin", args.target.removeprefix("origin/"))
    for line in reconcile(root, args.target, dt.datetime.now(dt.UTC)):
        print(f"Renumbered migration {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
