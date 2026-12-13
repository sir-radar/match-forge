"""Tell the operating PostgreSQL cluster apart from every development cluster.

Each cluster has a ``system_identifier`` chosen at initdb; a restore of a logical dump
gets a new one. The release agent's owner-only configuration records the operating
cluster's identifier (``database_system_identifier``). The agent refuses to migrate or
back up any other cluster, and development tooling refuses to migrate that one:

    python -m scripts.cluster_identity refuse-operating

exits non-zero when ``DATABASE_URL`` reaches the operating cluster. Without an agent
configuration (CI, another machine) there is no operating cluster to refuse.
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
CONFIG_ENV = "MATCHFORGE_RELEASE_AGENT_CONFIG"
DEFAULT_CONFIG = Path.home() / ".config/matchforge/release-agent.json"
IDENTIFIER = re.compile(r"[0-9]{1,20}")


class IdentityMismatch(Exception):
    """A connection reaches a cluster other than the one the operation was meant for."""


def operating_identifier(path: Path | None = None) -> str | None:
    """The operating cluster's identifier from the release agent's configuration."""
    config = path or Path(os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG)
    try:
        value = json.loads(config.read_text()).get(CONFIG_KEY)
    except FileNotFoundError:
        return None
    if value is None:
        return None
    if not IDENTIFIER.fullmatch(str(value)):
        raise ValueError(f"{config}: {CONFIG_KEY} must be the cluster's decimal identifier.")
    return str(value)


def require(observed: dict[str, str], expected: str | None) -> None:
    """Raise unless every connection in ``observed`` reaches the ``expected`` cluster."""
    if not expected:
        raise IdentityMismatch(
            f"The operating cluster identity is not configured; set {CONFIG_KEY} in the"
            f" release agent configuration to `{IDENTITY_SQL}` on the operating database."
        )
    for role, value in sorted(observed.items()):
        if value != expected:
            raise IdentityMismatch(
                f"The {role} connection reaches cluster {value or 'unknown'}, not the"
                f" operating cluster {expected}."
            )


def refusal(observed: str, operating: str | None) -> str | None:
    """Why development tooling must not use a connection to ``observed``, if it must not."""
    if operating and observed == operating:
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
    if operating is None:
        return 0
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
