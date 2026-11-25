"""Durable Soccerway fixture discovery attempts and evidence."""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection

ALIGNMENT_RETRY = timedelta(days=3)


def record_discovery(
    connection: Connection[Any],
    attempted: datetime,
    diagnostics: list[tuple[UUID, datetime, str, list[str]]],
    snapshot: UUID | None,
    retry_in: timedelta,
) -> None:
    with connection.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO football.product_soccerway_fixture_discovery AS prior (
                   fixture_id,kickoff_at,last_attempt_at,next_attempt_at,reason,
                   source_snapshot_id,candidate_provider_match_ids
               ) VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (fixture_id) DO UPDATE SET kickoff_at=EXCLUDED.kickoff_at,
                   last_attempt_at=EXCLUDED.last_attempt_at,next_attempt_at=EXCLUDED.next_attempt_at,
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
                    None if reason == "MAPPED" else attempted + retry_in,
                    reason,
                    snapshot,
                    native_ids,
                )
                for fixture, kickoff, reason, native_ids in diagnostics
            ],
        )
