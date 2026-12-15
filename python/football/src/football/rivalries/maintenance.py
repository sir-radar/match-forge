"""One maintenance pass, run daily as the RIVALRY_MAINTENANCE sync.

Order: import the registry file; weekly, discover candidates and verify those
that meet the verification rule; link teams (exact names, then name variants
proven by a recorded meeting, then every other identity of a linked club) and
rebuild review suggestions; rerun the forecast-error study when enough new
evidence exists. Each step commits on its own so an outage in one never undoes
another. Every step is idempotent.
"""

from __future__ import annotations

import urllib.error
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.rivalries.bindings import refresh_bindings
from football.rivalries.discovery import (
    DiscoverySummary,
    auto_verify,
    fetch_wikidata,
    parse_wikidata,
    retain_wikidata,
    store_candidates,
    venue_candidates,
)
from football.rivalries.identity import link_same_identities
from football.rivalries.linking import link_by_meetings
from football.rivalries.registry import import_registry, load_registry
from football.rivalries.study import run_if_due

ACTOR = "system:rivalry-maintenance"
DISCOVERY_INTERVAL = timedelta(days=7)


@dataclass(frozen=True)
class MaintenanceRequest:
    registry_path: Path
    data_root: Path
    discover: bool | None = None  # None: only when the last discovery is a week old.


def run_maintenance(
    connection: Connection[Any], request: MaintenanceRequest, now: datetime | None = None
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    result: dict[str, Any] = {"status": "COMPLETED"}
    with connection.transaction():
        result["import"] = import_registry(
            connection, load_registry(request.registry_path)
        ).as_dict()
    if _discovery_due(connection, request.discover, now):
        summary = _discover(connection, request.data_root, now)
        result["discovery"] = summary.as_dict()
        if summary.errors:
            result["status"] = "COMPLETED_WITH_ERRORS"
    with connection.transaction():
        result["bindings"] = refresh_bindings(connection, ACTOR).as_dict()
    with connection.transaction():
        result["linking"] = link_by_meetings(connection, ACTOR).as_dict()
    with connection.transaction():
        result["identities"] = link_same_identities(connection, ACTOR).as_dict()
    with connection.transaction():
        result["study"] = run_if_due(connection, ACTOR)
    return result


def _discovery_due(connection: Connection[Any], forced: bool | None, now: datetime) -> bool:
    if forced is not None:
        return forced
    row = connection.execute(
        "SELECT max(created_at) FROM football.rivalry_events "
        "WHERE subject_type='DISCOVERY' AND action='COMPLETED'"
    ).fetchone()
    return row is None or row[0] is None or now - row[0] >= DISCOVERY_INTERVAL


def _discover(connection: Connection[Any], data_root: Path, now: datetime) -> DiscoverySummary:
    summary = DiscoverySummary()
    candidates = []
    try:
        payload = fetch_wikidata()
        summary.wikidata_evidence = retain_wikidata(data_root, payload, now.date())
        parsed = parse_wikidata(payload, now.date())
        summary.wikidata_items = len(parsed)
        candidates.extend(parsed)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as error:
        summary.errors.append(f"wikidata: {error}")
    with connection.transaction():
        venue = venue_candidates(connection, now.date())
        summary.venue_pairs = len(venue)
        summary.inserted = store_candidates(connection, candidates + venue, ACTOR)
        if not summary.errors:
            summary.verified = auto_verify(connection, candidates, now.date())
        connection.execute(
            "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,after) "
            "VALUES ('DISCOVERY',%s,%s,%s,%s)",
            (
                now.date().isoformat(),
                "FAILED" if summary.errors else "COMPLETED",
                ACTOR,
                Jsonb(summary.as_dict()),
            ),
        )
    return summary
