"""Create a Goose migration whose version is its UTC creation time.

    make migration-new NAME=team_merge_audit

Versions are YYYYMMDDHHMMSS timestamps, so branches made in parallel do not
pick the same number. CI (scripts/release_risk.py) rejects new migrations with
hand-picked, future or out-of-order versions.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[1] / "infrastructure/migrations"
NAME = re.compile(r"[a-z][a-z0-9_]*")
VERSION = re.compile(r"([0-9]+)_[^/]+\.sql")
DECLARATION = {
    "effect": "ADDITIVE_MIGRATION",
    "previous_build_compatible": True,
    "reason": "TODO: what changes and why the previous build still works.",
}
TEMPLATE = f"-- matchforge-release: {json.dumps(DECLARATION)}\n-- +goose Up\n\n\n-- +goose Down\n\n"


def next_version(directory: Path, now: dt.datetime) -> int:
    """The current UTC second, or one second after the newest existing timestamp."""
    version = int(now.astimezone(dt.UTC).strftime("%Y%m%d%H%M%S"))
    newest = max(
        (int(m[1]) for p in directory.glob("*.sql") if (m := VERSION.fullmatch(p.name))),
        default=0,
    )
    if version > newest:
        return version
    stamp = dt.datetime.strptime(str(newest), "%Y%m%d%H%M%S") + dt.timedelta(seconds=1)
    return int(stamp.strftime("%Y%m%d%H%M%S"))


def create(directory: Path, name: str, now: dt.datetime) -> Path:
    if not NAME.fullmatch(name):
        raise ValueError(f"NAME must be snake_case (a-z, 0-9, _), got {name!r}.")
    path = directory / f"{next_version(directory, now)}_{name}.sql"
    with path.open("x") as handle:  # never overwrite an existing migration
        handle.write(TEMPLATE)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a timestamped Goose migration.")
    parser.add_argument("name", help="snake_case description, for example team_merge_audit")
    args = parser.parse_args()
    try:
        path = create(MIGRATIONS, args.name, dt.datetime.now(dt.UTC))
    except (ValueError, FileExistsError) as error:
        sys.exit(f"error: {error}")
    print(path.relative_to(MIGRATIONS.parents[1]))


if __name__ == "__main__":
    main()
