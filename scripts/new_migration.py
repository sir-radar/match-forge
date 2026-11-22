"""Create a Goose migration whose version is its UTC creation time.

    make migration-new NAME=team_merge_audit

Versions are YYYYMMDDHHMMSS timestamps, so branches made in parallel do not
pick the same number. CI (scripts/release_risk.py) rejects new migrations with
hand-picked, future or out-of-order versions.

The generated release declaration is deliberately unclassified: it fails
`make migration-safety-check` until the author replaces every placeholder with
an effect, a compatibility claim and a reason that match the SQL.

Run it through the Makefile target, which uses the project's locked uv
environment (Python 3.13), never a system `python3`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

from scripts.release_risk import UNCLASSIFIED

MIGRATIONS = Path(__file__).resolve().parents[1] / "infrastructure/migrations"
NAME = re.compile(r"[a-z][a-z0-9_]*")
VERSION = re.compile(r"([0-9]+)_[^/]+\.sql")
# Fail closed: no effect or compatibility claim is a safe default. The release
# classifier refuses this placeholder until the author classifies the SQL.
DECLARATION = {
    "effect": UNCLASSIFIED,
    "previous_build_compatible": None,
    "reason": "TODO: classify by what the SQL does, not by what it adds.",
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


MINIMUM_PYTHON = (3, 13)
INTEGRATION_MANIFEST = "scripts/storage-integration-tests.txt"


def next_steps(path: Path) -> str:
    """How to classify the migration before it can be delivered."""
    test = f"tests/integration/test_migration_{path.name.split('_', 1)[0]}.py"
    return "\n".join(
        (
            "The first line is UNCLASSIFIED and fails until you replace effect,"
            " previous_build_compatible and reason. Choose the effect from what the SQL does:",
            "  ADDITIVE_MIGRATION  only new tables, plain nullable columns or non-unique"
            " indexes; every existing read and write behaves exactly as before.",
            "  BEHAVIOR_CHANGE     constraints (CHECK, NOT NULL, FOREIGN KEY, UNIQUE, a unique"
            " index on an existing table), triggers, functions, defaults or anything that"
            " restricts or alters writes.",
            "  DATA_MUTATION       UPDATE, INSERT, DELETE or a backfill of existing rows.",
            '  DESTRUCTIVE         drops or rewrites data; also needs "irreversible": true.',
            "Set previous_build_compatible to false unless the running build's writes still"
            " succeed against the new schema.",
            f"A BEHAVIOR_CHANGE migration also needs {test}, registered once as"
            f" 'storage {test}' in {INTEGRATION_MANIFEST}.",
            "Commit, then run `make migration-safety-check` before opening or updating the PR.",
        )
    )


def main() -> None:
    if sys.version_info < MINIMUM_PYTHON:
        sys.exit(
            f"error: Python {'.'.join(map(str, MINIMUM_PYTHON))}+ is required;"
            " run `make migration-new NAME=<name>` (uv run --locked python)."
        )
    parser = argparse.ArgumentParser(description="Create a timestamped Goose migration.")
    parser.add_argument("name", help="snake_case description, for example team_merge_audit")
    args = parser.parse_args()
    try:
        path = create(MIGRATIONS, args.name, dt.datetime.now(dt.UTC))
    except (ValueError, FileExistsError) as error:
        sys.exit(f"error: {error}")
    print(path.relative_to(MIGRATIONS.parents[1]))
    print(next_steps(path), file=sys.stderr)


if __name__ == "__main__":
    main()
