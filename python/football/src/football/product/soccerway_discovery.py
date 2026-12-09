"""Durable Soccerway fixture discovery attempts and evidence."""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection

ALIGNMENT_RETRY = timedelta(days=3)
LIVE_BACKOFF_CAP = timedelta(minutes=30)
URGENT_BACKOFF_CAP = timedelta(hours=2)
UPCOMING_BACKOFF_CAP = timedelta(days=1)
DISCOVERY_BACKOFF_CAP = timedelta(days=30)
RETRY_BACKOFF_CAP = timedelta(days=14)
_URGENT_STATUSES = frozenset({"LIVE", "HALF_TIME", "INTERRUPTED"})

DISCOVERY_DISPOSITIONS: dict[str, str] = {
    "MAPPED": "AUTO_RESOLVED",
    "NO_VERIFIED_CANDIDATE": "AWAITING_EVIDENCE",
    "CANONICAL_HISTORY_COLLISION": "RETRY_SCHEDULED",
    "LISTING_UNAVAILABLE": "SOURCE_UNAVAILABLE",
    "LISTING_PROCESSING_FAILED": "RETRY_SCHEDULED",
    "PROVEN_SEPARATE": "PROVEN_SEPARATE",
    "TERMINALLY_REJECTED": "TERMINALLY_REJECTED",
    "IRRECOVERABLE": "IRRECOVERABLE",
}


def discovery_disposition(reason: str) -> str:
    """Map a Soccerway discovery reason to its autonomous exception disposition."""
    return DISCOVERY_DISPOSITIONS.get(reason, "RETRY_SCHEDULED")


def _retry_cap(
    reason: str,
    kickoff: datetime,
    attempted: datetime,
    *,
    status: str | None = None,
    missing_result: bool = False,
) -> timedelta:
    if (
        status in _URGENT_STATUSES
        or missing_result
        or (attempted - timedelta(hours=4) <= kickoff <= attempted + timedelta(hours=2))
    ):
        return LIVE_BACKOFF_CAP
    if attempted - timedelta(hours=6) <= kickoff <= attempted + timedelta(days=2):
        return URGENT_BACKOFF_CAP
    if kickoff > attempted + timedelta(days=2):
        return UPCOMING_BACKOFF_CAP
    disposition = discovery_disposition(reason)
    if disposition in {"AWAITING_EVIDENCE", "SOURCE_UNAVAILABLE"}:
        return DISCOVERY_BACKOFF_CAP
    return RETRY_BACKOFF_CAP


def record_discovery(
    connection: Connection[Any],
    attempted: datetime,
    diagnostics: list[tuple[UUID, datetime, str, list[str]]],
    snapshot: UUID | None,
    retry_in: timedelta,
) -> None:
    terminal = {"MAPPED", "PROVEN_SEPARATE", "TERMINALLY_REJECTED", "IRRECOVERABLE"}
    params = []
    for fixture, kickoff, reason, native_ids in diagnostics:
        cap = _retry_cap(reason, kickoff, attempted)
        initial_delay = min(retry_in, cap)
        params.append(
            (
                fixture,
                kickoff,
                attempted,
                None if reason in terminal else attempted + initial_delay,
                reason,
                snapshot,
                native_ids,
                cap,
                initial_delay,
            )
        )
    with connection.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO football.product_soccerway_fixture_discovery AS prior (
                   fixture_id,kickoff_at,last_attempt_at,next_attempt_at,reason,
                   source_snapshot_id,candidate_provider_match_ids
               ) VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (fixture_id) DO UPDATE SET kickoff_at=EXCLUDED.kickoff_at,
                   last_attempt_at=EXCLUDED.last_attempt_at,
                   next_attempt_at=CASE
                       WHEN EXCLUDED.next_attempt_at IS NULL THEN NULL
                       WHEN prior.reason = EXCLUDED.reason
                        AND prior.next_attempt_at IS NOT NULL
                        AND prior.next_attempt_at > prior.last_attempt_at
                       THEN EXCLUDED.last_attempt_at + LEAST(
                           %s::interval,
                           GREATEST(
                               %s::interval,
                               (prior.next_attempt_at - prior.last_attempt_at) * 2
                           )
                       )
                       ELSE EXCLUDED.next_attempt_at
                   END,
                   reason=EXCLUDED.reason,
                   source_snapshot_id=coalesce(EXCLUDED.source_snapshot_id,prior.source_snapshot_id),
                   candidate_provider_match_ids=CASE WHEN EXCLUDED.source_snapshot_id IS NULL
                       THEN prior.candidate_provider_match_ids
                       ELSE EXCLUDED.candidate_provider_match_ids END
               WHERE prior.last_attempt_at<=EXCLUDED.last_attempt_at""",
            params,
        )
