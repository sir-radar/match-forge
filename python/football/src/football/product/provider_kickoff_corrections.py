"""Withdraw a provider's wrong kickoff times, and correct the ones other evidence proves.

A reviewed manifest lists stored fixtures whose kickoff a provider stated wrongly. A row
with evidence of the real kickoff moves to it. Any other row keeps its date only: the
end-of-day placeholder with DATE_ONLY precision, as if the source had given no time.

Every change goes through the kickoff correction ledger
(``football.fixture_kickoff_corrections``), which keeps the prior kickoff and stops a
provider restoring it. Only a row still showing the wrong kickoff is touched, so a
kickoff corrected since the review stays, and a rerun changes nothing.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from psycopg import Connection

from football.product import fixture_kickoff_authority as authority
from football.product.historical_backfill import date_only_timestamp
from football.product.provider_integrity_holds import (
    LOCK_TIMEOUT,
    STATEMENT_TIMEOUT,
    HoldRun,
    run_batches,
)
from football.storage.locks import (
    FIXTURE_CROSSWALK_LOCK,
    IDENTITY_ADMISSION_LOCK,
    acquire_locks,
)

BATCH = 50
COLUMNS = ["fixture_id", "provider_match_id", "wrong_kickoff_at", "kickoff_at", "evidence"]

# The stored rows that still show the provider's wrong exact kickoff.
_PENDING = """
SELECT f.fixture_id
FROM unnest(%(ids)s::uuid[],%(wrong)s::timestamptz[]) w(fixture_id,kickoff_at)
JOIN football.product_fixtures f USING (fixture_id,kickoff_at)
JOIN football.product_team_match_history h USING (fixture_id,kickoff_at)
WHERE h.source_provider_code=%(provider)s AND h.source_kickoff_precision='EXACT'
"""


def load_manifest(path: Path) -> dict[str, Any]:
    manifest = dict(json.loads(path.read_text()))
    if manifest["columns"] != COLUMNS:
        raise ValueError("unexpected kickoff correction columns")
    offset = timedelta(minutes=manifest["offset_minutes"])
    rows = []
    for values in manifest["corrections"]:
        row = dict(zip(COLUMNS, values, strict=True))
        row["fixture_id"] = UUID(row["fixture_id"])
        row["wrong_kickoff_at"] = wrong = datetime.fromisoformat(row["wrong_kickoff_at"])
        if (row["kickoff_at"] is None) != (row["evidence"] is None):
            raise ValueError(f"{row['fixture_id']}: a corrected kickoff needs its evidence")
        if row["kickoff_at"] is not None:
            row["kickoff_at"] = datetime.fromisoformat(row["kickoff_at"])
            if row["kickoff_at"] - wrong != offset:
                raise ValueError(f"{row['fixture_id']}: the evidence is not at the known offset")
        rows.append(row)
    if len({row["fixture_id"] for row in rows}) != len(rows):
        raise ValueError("kickoff correction manifest repeats a fixture")
    return manifest | {"corrections": rows}


def _pending(
    connection: Connection[Any], manifest: dict[str, Any], rows: list[dict[str, Any]]
) -> set[UUID]:
    found = connection.execute(
        _PENDING,
        {
            "ids": [row["fixture_id"] for row in rows],
            "wrong": [row["wrong_kickoff_at"] for row in rows],
            "provider": manifest["provider"],
        },
    )
    return {row[0] for row in found}


def preview(connection: Connection[Any], manifest: dict[str, Any]) -> dict[str, int]:
    """Count manifest fixtures by what is stored now."""
    rows = manifest["corrections"]
    corrected = connection.execute(
        """SELECT count(*) FILTER (WHERE authority<>%s),count(*) FILTER (WHERE authority=%s)
           FROM football.fixture_kickoff_corrections
           WHERE request_id=%s AND reversed_at IS NULL""",
        (WITHDRAWN, WITHDRAWN, _request_id(manifest)),
    ).fetchone()
    assert corrected is not None
    return {
        "fixtures": len(rows),
        "pending": len(_pending(connection, manifest, rows)),
        "corrected": corrected[0],
        "withdrawn": corrected[1],
    }


WITHDRAWN = "PROVIDER_TIME_WITHDRAWN"
CONFIRMED = "REVIEWED_KICKOFF_EVIDENCE"


def _request_id(manifest: dict[str, Any]) -> UUID:
    return uuid5(NAMESPACE_URL, f"matchforge:kickoff-corrections:{manifest['name']}")


def apply(
    connection: Connection[Any],
    manifest: dict[str, Any],
    actor: str,
    *,
    deadline: float | None = None,
    stop: Callable[[], bool] | None = None,
) -> HoldRun:
    """Correct or withdraw every pending kickoff, one committed batch at a time.

    Call it on an idle connection so that each batch is its own transaction.
    """
    return run_batches(
        manifest["corrections"],
        lambda rows: _write(connection, manifest, actor, rows),
        deadline=deadline,
        stop=stop,
        batch=BATCH,
    )


def _write(
    connection: Connection[Any], manifest: dict[str, Any], actor: str, rows: list[dict[str, Any]]
) -> int:
    with connection.transaction():
        connection.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        connection.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        pending = _pending(connection, manifest, rows)
        for row in rows:
            if row["fixture_id"] in pending:
                _correct(connection, manifest, actor, row)
        return len(pending)


def _correct(
    connection: Connection[Any], manifest: dict[str, Any], actor: str, row: dict[str, Any]
) -> None:
    wrong = row["wrong_kickoff_at"]
    confirmed = row["kickoff_at"] is not None
    kickoff = row["kickoff_at"] if confirmed else date_only_timestamp(wrong.astimezone(UTC))
    # One history write, so one history decision, carries both the kickoff and its precision.
    connection.execute(
        """UPDATE football.product_team_match_history
              SET kickoff_at=%s,source_kickoff_precision=%s WHERE fixture_id=%s""",
        (kickoff, "EXACT" if confirmed else "DATE_ONLY", row["fixture_id"]),
    )
    authority.apply(
        connection,
        {
            "status": authority.ACCEPTED,
            "authority": CONFIRMED if confirmed else WITHDRAWN,
            "survivor_kickoff_at": wrong.isoformat(),
            "recommended_kickoff_at": kickoff.isoformat(),
            "rejected_kickoffs": [wrong.isoformat()],
            "differs": True,
            "root_cause_key": manifest["root_cause_key"],
            "owner_directive": manifest["owner_directive"],
            "provider_match_id": row["provider_match_id"],
            "evidence": row["evidence"],
        },
        row["fixture_id"],
        str(_request_id(manifest)),
        manifest["name"],
        actor,
    )
