"""Tell the operating PostgreSQL cluster apart from every development cluster.

Each cluster has a ``system_identifier`` chosen at initdb; a restore of a logical dump
gets a new one. ``infrastructure/release/operating-cluster.json`` pins the operating
cluster's identifier. It is not a secret, and a change to it is reviewed like code. The
agent refuses to migrate or back up any other cluster, and development tooling refuses
to migrate that one:

    python -m scripts.cluster_identity refuse-operating

exits non-zero when ``DATABASE_URL`` reaches the operating cluster, or when the pin
cannot be read.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

IDENTITY_SQL = "SELECT system_identifier::text FROM pg_control_system()"
CONFIG_KEY = "database_system_identifier"
PIN = Path(__file__).resolve().parents[1] / "infrastructure/release/operating-cluster.json"
IDENTIFIER = re.compile(r"[0-9]{1,20}")


class IdentityMismatch(Exception):
    """A connection reaches a cluster other than the one the operation was meant for."""


def operating_identifier(path: Path = PIN) -> str:
    """The pinned operating cluster. Raises ValueError when the pin is missing or invalid."""
    try:
        value = json.loads(path.read_text())[CONFIG_KEY]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"{path.name} does not pin the operating cluster.") from error
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"{path.name}: {CONFIG_KEY} must be the cluster's decimal identifier.")
    return value


def require(observed: dict[str, str], expected: str | None) -> None:
    """Raise unless every connection in ``observed`` reaches the ``expected`` cluster."""
    if not expected:
        raise IdentityMismatch(
            "The operating cluster identity is not configured; pin it in"
            " infrastructure/release/operating-cluster.json."
        )
    for role, value in sorted(observed.items()):
        if value != expected:
            raise IdentityMismatch(
                f"The {role} connection reaches cluster {value or 'unknown'}, not the"
                f" operating cluster {expected}."
            )


def refusal(observed: str, operating: str) -> str | None:
    """Why development tooling must not use a connection to ``observed``, if it must not."""
    if observed == operating:
        return (
            f"DATABASE_URL reaches the operating cluster {operating}. Development commands"
            " never migrate it; the release agent does. Load this checkout's own settings"
            " (scripts/load-env.sh) instead of the operating .env."
        )
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refuse-operating",))
    parser.parse_args(argv)
    import psycopg

    operating = operating_identifier()
    with psycopg.connect(
        os.environ["DATABASE_URL"], connect_timeout=5, application_name="matchforge-identity"
    ) as conn:
        row = conn.execute(IDENTITY_SQL).fetchone()
    if reason := refusal(str(row[0]) if row else "", operating):
        sys.stderr.write(f"error: refusing to migrate: {reason}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
