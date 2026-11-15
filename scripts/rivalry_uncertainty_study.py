"""Print the rivalry forecast-error study for a database. Read-only.

The rules and leakage handling live in ``football.rivalries.study``; scheduled
maintenance records a run automatically when enough new evidence exists.
"""

from __future__ import annotations

import argparse
import json

import psycopg
from football.rivalries.study import (
    BOOTSTRAP,
    MIN_PER_HALF,
    MIN_RIVALRY,
    SEED,
    STUDY,
    load_rows,
    summarize,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Rivalry forecast-error study")
    parser.add_argument("--database-url", required=True)
    args = parser.parse_args()
    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        rows = load_rows(connection)
    rules = {
        "min_rivalry_fixtures": MIN_RIVALRY,
        "min_per_half": MIN_PER_HALF,
        "bootstrap": BOOTSTRAP,
        "seed": SEED,
    }
    print(json.dumps({"study": STUDY, "rules": rules, **summarize(rows)}, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
