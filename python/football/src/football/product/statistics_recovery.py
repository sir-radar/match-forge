"""Durable, bounded recovery of historical count statistics (V3 R09_STATS).

One R06 work item (NORMALIZATION, semantic key `statistics:football_data_uk:<sha>:<member>`)
per retained Football-Data resource and CSV member, i.e. per competition, season and
resource revision. Items are deduplicated by their semantic key, retried on their own
schedule, and a malformed member fails alone. A run claims only its own items, at
most `max_items` within `max_seconds`, then projects and reconciles a bounded batch of
live-provider observations, so it never starves live synchronization, current
enrichment or official-result recovery, which run on other lanes (the sync type has
its own STATISTICS lane). The #486 COMPREHENSIVE_HISTORY_471 record is not touched.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection

from football.product import fixture_statistics
from football.product.fixture_statistic_reconciliation import (
    project_live_observations,
    reconcile,
)
from football.product.fixture_statistics import (
    PublicationSummary,
    SourceResource,
    publish_resource,
    resource_members,
    retained_bytes,
    statistic_resources,
)
from football.product.football_data_uk import PROVIDER_CODE
from football.work.contracts import (
    RetryClassification,
    RetryPolicy,
    WorkClaim,
    WorkRequest,
    WorkType,
)
from football.work.storage import WorkLeaseLost, WorkRegistry

KEY_PREFIX = f"statistics:{PROVIDER_CODE}:"
OWNER = "matchforge-worker-statistics"
LEASE = timedelta(minutes=10)
POLICY = RetryPolicy(timedelta(minutes=5), timedelta(hours=6), 2.0)
MAX_ATTEMPTS = 5
_SEASON = re.compile(r"/(\d{2})(\d{2})/")


@dataclass(frozen=True, slots=True)
class RecoveryLimits:
    max_items: int = 60
    max_seconds: float = 600.0
    live_limit: int = 2_000

    def __post_init__(self) -> None:
        if not 0 <= self.max_items <= 500 or not 0 < self.max_seconds <= 3_600:
            raise ValueError("statistics recovery limits must be bounded")
        if not 0 <= self.live_limit <= 50_000:
            raise ValueError("statistics recovery live limit must be bounded")


def semantic_key(resource: SourceResource, member: str) -> str:
    return f"{KEY_PREFIX}{resource.sha256}:{member}"


def priority(resource: SourceResource) -> int:
    """Newer seasons first; every season keeps its turn (oldest-available within one)."""
    found = _SEASON.search(f"/{resource.provider_path}")
    return 2000 + int(found.group(1)) if found else 0


def work_request(resource: SourceResource, member: str) -> WorkRequest:
    """Available from the resource's acquisition time, so the revisions of one season run
    oldest first (the first availability of a fact is the one kept)."""
    digest = hashlib.sha256(
        f"{resource.resource_id}:{member}:{fixture_statistics.PARSER_VERSION}".encode()
    ).hexdigest()
    return WorkRequest(
        work_type=WorkType.NORMALIZATION,
        semantic_key=semantic_key(resource, member),
        input_hash=digest,
        priority=priority(resource),
        available_at=resource.acquired_at,
        max_attempts=MAX_ATTEMPTS,
        retry_policy=POLICY,
    )


def enqueue(connection: Connection[Any], data_root: Path) -> dict[str, int]:
    """Register one item per retained resource member; existing items are unchanged."""
    registry = WorkRegistry(connection)
    counts = {
        "resources": 0,
        "items": 0,
        "resources_without_bytes": 0,
        "unreadable": 0,
        "duplicate_content": 0,
    }
    seen: set[str] = set()
    for resource in statistic_resources(connection):
        counts["resources"] += 1
        # Items are keyed by content: a later acquisition of unchanged bytes (another
        # resource ID) is the same work, registered from its first acquisition. Every
        # run failed on it from 6 December 2026, when unchanged files were re-acquired.
        if resource.sha256 in seen:
            counts["duplicate_content"] += 1
            continue
        seen.add(resource.sha256)
        payload = retained_bytes(data_root, resource)
        if payload is None:
            counts["resources_without_bytes"] += 1
            continue
        try:
            members = resource_members(resource, payload)
        except (ValueError, zipfile.BadZipFile, OSError):
            # One whole-resource item records the failure on its own schedule.
            members = ["*"]
            counts["unreadable"] += 1
        for member in members:
            registry.enqueue(work_request(resource, member))
            counts["items"] += 1
    return counts


def _pending_ids(connection: Connection[Any], limit: int) -> list[UUID]:
    rows = connection.execute(
        """SELECT work_id FROM football.work_items
           WHERE work_type = 'NORMALIZATION' AND semantic_key LIKE %s
             AND state IN ('PENDING', 'RETRY_WAIT', 'RUNNING') AND available_at <= clock_timestamp()
           ORDER BY priority DESC, available_at, work_id LIMIT %s""",
        (KEY_PREFIX + "%", limit),
    ).fetchall()
    return [row[0] for row in rows]


def _resource_for(connection: Connection[Any], key: str) -> tuple[SourceResource, str] | None:
    digest, _, member = key.removeprefix(KEY_PREFIX).partition(":")
    for resource in statistic_resources(connection):
        if resource.sha256 == digest:
            return resource, member
    return None


# Failure class per error: unavailable evidence waits for new evidence, a malformed
# payload never retries on its own, and database errors retry with backoff.
_FAILURES: tuple[tuple[tuple[type[BaseException], ...], RetryClassification, str, str], ...] = (
    (
        (FileNotFoundError, LookupError),
        RetryClassification.BLOCKED_EXTERNAL,
        "STATISTICS_EVIDENCE_UNAVAILABLE",
        "failed",
    ),
    (
        (ValueError, UnicodeDecodeError, zipfile.BadZipFile),
        RetryClassification.NON_RETRYABLE,
        "STATISTICS_PAYLOAD_MALFORMED",
        "failed",
    ),
    ((psycopg.Error,), RetryClassification.RETRYABLE, "STATISTICS_DATABASE_ERROR", "retry"),
)


def _run_item(
    connection: Connection[Any], registry: WorkRegistry, data_root: Path, claim: WorkClaim
) -> PublicationSummary:
    located = _resource_for(connection, claim.semantic_key)
    if located is None:
        raise LookupError("registered resource no longer selectable")
    resource, member = located
    if member == "*":
        raise ValueError("resource archive is unreadable")
    item = PublicationSummary()
    with registry.publication(claim, result_hash=_hash(claim.semantic_key)):
        publish_resource(
            connection, data_root, resource, item, member=member if resource.archive else None
        )
        if item.resources_missing_bytes or item.resources_checksum_mismatch:
            raise FileNotFoundError("retained bytes missing or changed")
        if item.resources_unreadable:
            raise ValueError("resource member is unreadable")
    return item


def drain(connection: Connection[Any], data_root: Path, limits: RecoveryLimits) -> dict[str, Any]:
    """Run at most `max_items` of this module's items; each fails or succeeds alone."""
    registry = WorkRegistry(connection)
    deadline = monotonic() + limits.max_seconds
    report: dict[str, Any] = {"succeeded": 0, "failed": 0, "retry": 0, "lease_lost": 0}
    summary = PublicationSummary()
    candidates = _pending_ids(connection, limits.max_items * 4)
    processed = 0
    while processed < limits.max_items and monotonic() < deadline and candidates:
        claim = registry.claim(OWNER, LEASE, (WorkType.NORMALIZATION,), work_ids=tuple(candidates))
        if claim is None:
            break
        candidates = [work for work in candidates if work != claim.work_id]
        processed += 1
        try:
            _merge(summary, _run_item(connection, registry, data_root, claim))
            report["succeeded"] += 1
        except WorkLeaseLost:
            report["lease_lost"] += 1
        except Exception as error:
            for kinds, classification, code, outcome in _FAILURES:
                if isinstance(error, kinds):
                    message = (str(error).splitlines() or [type(error).__name__])[0]
                    registry.fail(
                        claim, classification, error_code=code, error_message=message[:500]
                    )
                    report[outcome] += 1
                    break
            else:
                raise
    report["publication"] = summary.to_dict()
    return report


def _hash(key: str) -> str:
    return hashlib.sha256(f"{key}:{fixture_statistics.PARSER_VERSION}".encode()).hexdigest()


def _merge(total: PublicationSummary, item: PublicationSummary) -> None:
    total.resources += item.resources
    total.rows += item.rows
    total.bindings.update(item.bindings)
    total.candidates += item.candidates
    total.written += item.written
    for metric, counts in item.metrics.items():
        total.metrics.setdefault(metric, type(counts)()).update(counts)


def backlog(connection: Connection[Any]) -> dict[str, int]:
    rows = connection.execute(
        """SELECT state, count(*) FROM football.work_items
           WHERE work_type = 'NORMALIZATION' AND semantic_key LIKE %s GROUP BY state""",
        (KEY_PREFIX + "%",),
    ).fetchall()
    return {state: count for state, count in sorted(rows)}


def run(
    connection: Connection[Any], data_root: Path, limits: RecoveryLimits | None = None
) -> dict[str, Any]:
    """One bounded recovery step: enqueue, drain, project and reconcile."""
    bounds = limits or RecoveryLimits()
    started = monotonic()
    queued = enqueue(connection, data_root)
    drained = drain(connection, data_root, bounds)
    projection = project_live_observations(connection, limit=bounds.live_limit)
    decisions = reconcile(connection, limit=bounds.live_limit)
    failed = drained["failed"] + drained["retry"]
    return {
        "status": "COMPLETED_WITH_ERRORS" if failed else "COMPLETED",
        "enqueue": queued,
        "recovery": drained,
        "projection": projection,
        "reconciliation": decisions,
        "backlog": backlog(connection),
        "seconds": round(monotonic() - started, 1),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os

    parser = argparse.ArgumentParser(description="Run one bounded statistics recovery step.")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument(
        "--data-root", type=Path, default=Path(os.environ.get("FOOTBALL_DATA_ROOT", "data"))
    )
    defaults = RecoveryLimits()
    parser.add_argument("--max-items", type=int, default=defaults.max_items)
    parser.add_argument("--max-seconds", type=float, default=defaults.max_seconds)
    parser.add_argument("--live-limit", type=int, default=defaults.live_limit)
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("DATABASE_URL is required")
    limits = RecoveryLimits(args.max_items, args.max_seconds, args.live_limit)
    with psycopg.connect(args.database_url, autocommit=True, application_name=OWNER) as connection:
        report = run(connection, args.data_root, limits)
    print(json.dumps(report, sort_keys=True, default=str))
    return 1 if report["status"] == "COMPLETED_WITH_ERRORS" else 0


if __name__ == "__main__":
    raise SystemExit(main())
