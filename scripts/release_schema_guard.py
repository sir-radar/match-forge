"""Refuse to start a release whose code and database schema are incompatible.

Pending migrations always block. An applied version the release does not ship
blocks unless the release agent recorded it as compatible with this release,
or a reviewed disposition in ``infrastructure/release/applied-only-migrations.json``
explains it. Prints the highest applied version on success. Read-only.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import psycopg

from scripts.foundation_release import QUERIES
from scripts.release_risk import MIGRATION

ALLOWANCES = Path(".local/release-agent/schema-allowances.json")
DISPOSITIONS = Path("infrastructure/release/applied-only-migrations.json")


def shipped(release: Path) -> set[int]:
    return {
        int(match[1])
        for path in (release / "infrastructure/migrations").glob("*.sql")
        if (match := MIGRATION.fullmatch(f"infrastructure/migrations/{path.name}"))
    }


def tolerated(release: Path, commit: str, workspace: Path) -> set[int]:
    versions: set[int] = set()
    if (release / DISPOSITIONS).is_file():
        versions |= {
            int(entry["version"]) for entry in json.loads((release / DISPOSITIONS).read_text())
        }
    if (workspace / ALLOWANCES).is_file():
        versions |= set(json.loads((workspace / ALLOWANCES).read_text()).get(commit, []))
    return versions


def problem(applied: set[int], release_versions: set[int], allowed: set[int]) -> str | None:
    if pending := sorted(release_versions - applied):
        return f"migration {pending[0]} is pending; the release agent applies it before deploying."
    if unknown := sorted(applied - release_versions - allowed):
        return f"applied migration {unknown[0]} is not compatible with this release."
    return None


def main() -> None:
    release, workspace = Path.cwd(), Path(os.environ["MATCHFORGE_RUNTIME_WORKSPACE"])
    commit = os.environ["FOOTBALL_CODE_COMMIT_SHA"]
    with psycopg.connect(
        os.environ["DATABASE_URL"],
        connect_timeout=5,
        options="-c default_transaction_read_only=on -c statement_timeout=5000",
        application_name="matchforge-release-schema-guard",
    ) as conn:
        applied = {row[0] for row in conn.execute(QUERIES["migrations"]) if row[0] != 0}
    if issue := problem(applied, shipped(release), tolerated(release, commit, workspace)):
        sys.exit(f"Refusing to start {commit[:12]}: {issue}")
    print(max(applied, default=0))


if __name__ == "__main__":
    main()
