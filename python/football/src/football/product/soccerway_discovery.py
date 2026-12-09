"""Durable Soccerway fixture discovery attempts and evidence."""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection

ALIGNMENT_RETRY = timedelta(days=3)
DISCOVERY_BACKOFF_CAP = timedelta(days=30)
RETRY_BACKOFF_CAP = timedelta(days=14)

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


def _retry_cap(reason: str) -> timedelta:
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
            [
                (
                    fixture,
                    kickoff,
                    attempted,
                    None if reason in terminal else attempted + retry_in,
                    reason,
                    snapshot,
                    native_ids,
                    _retry_cap(reason),
                    retry_in,
                )
                for fixture, kickoff, reason, native_ids in diagnostics
            ],
        )
