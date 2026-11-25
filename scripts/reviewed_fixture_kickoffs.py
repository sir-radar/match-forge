"""Preview or apply an explicitly reviewed official schedule correction batch."""

from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
from football.product.domain import sha256_json
from football.product.fixture_schedule import (
    OFFICIAL_SCHEDULE_CORRECTION,
    record_fixture_mapping_decision,
)
from football.product.kickoff_time import exact_provider_kickoff, resolve
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks
from psycopg import Connection

# Bind the review to the original native observation and full canonical identity.
MATCH = """
    SELECT f.kickoff_at, f.status, clock_timestamp()
    FROM football.product_fixtures f
    JOIN football.matches m ON m.id=f.fixture_id AND m.competition_id=f.competition_id
    JOIN football.match_provider_mappings b ON b.match_id=m.id AND b.valid_to IS NULL
    JOIN football.providers p ON p.id=b.provider_id
    JOIN football.source_snapshots s ON s.id=b.source_snapshot_id
    WHERE f.fixture_id=%s AND f.competition_id=%s AND m.season_id=%s
      AND f.home_team_id=%s AND f.away_team_id=%s AND f.round_name=%s
      AND f.identity_status='VERIFIED' AND f.result_score_basis='UNKNOWN'
      AND (f.home_score IS NULL AND f.away_score IS NULL OR f.home_score=0 AND f.away_score=0)
      AND p.code=%s AND b.provider_match_id=%s AND b.source_snapshot_id=%s
      AND s.manifest_sha256=%s AND s.status='validated'
      AND b.mapping_confidence=1
      AND b.mapping_method IN ('deterministic','explicit_crosswalk','manual')
      AND NOT EXISTS (SELECT 1 FROM football.product_team_match_history h
                      WHERE h.fixture_id=f.fixture_id)
      AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                      WHERE r.member_fixture_id=f.fixture_id AND r.active
                        AND r.resolution_status<>'UNIQUE')
"""

COLLISION = """
    SELECT 1 FROM football.product_effective_fixtures f
    JOIN football.matches m ON m.id=f.fixture_id
    WHERE f.fixture_id<>%s AND f.competition_id=%s AND m.season_id=%s
      AND f.home_team_id=%s AND f.away_team_id=%s
      AND (f.kickoff_at=%s OR f.round_name=%s)
      AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                      WHERE r.member_fixture_id=f.fixture_id AND r.active
                        AND r.resolution_status='DUPLICATE_RESOLVED'
                        AND r.representative_fixture_id<>f.fixture_id)
    LIMIT 1
"""


def _recorded(connection: Connection[Any], fixture: UUID, review_digest: str) -> bool:
    return (
        connection.execute(
            """SELECT 1 FROM football.product_provider_mapping_decisions
           WHERE candidate_fixture_id=%s AND disposition='MANUAL_ACCEPTED' AND reason=%s
             AND evidence->>'review_sha256'=%s LIMIT 1""",
            (fixture, OFFICIAL_SCHEDULE_CORRECTION, review_digest),
        ).fetchone()
        is not None
    )


def _validate_move(
    connection: Connection[Any],
    case: dict[str, Any],
    fixture: UUID,
    previous: datetime,
    corrected: datetime,
    *,
    apply: bool,
) -> datetime:
    occurrence = tuple(
        UUID(case[field])
        for field in ("competition_id", "season_id", "home_team_id", "away_team_id")
    )
    identity = (fixture, *occurrence)
    current = connection.execute(
        MATCH + (" FOR UPDATE OF f" if apply else ""),
        (
            *identity,
            case["round_name"],
            case["provider"],
            case["native_id"],
            case["snapshot_id"],
            case["snapshot_sha256"],
        ),
    ).fetchone()
    if current is None or current[:2] not in {(previous, "SCHEDULED"), (previous, "POSTPONED")}:
        raise ValueError(f"{fixture}: reviewed fixture identity, status or old kickoff changed")
    if (
        connection.execute(COLLISION, (*identity, corrected, case["round_name"])).fetchone()
        is not None
    ):
        raise ValueError(f"{fixture}: another occurrence needs identity review")
    return cast(datetime, current[2])


def _move(connection: Connection[Any], case: dict[str, Any], *, apply: bool) -> dict[str, str]:
    fixture = UUID(case["fixture_id"])
    previous = exact_provider_kickoff(case["prior_kickoff_at"])
    corrected = exact_provider_kickoff(case["kickoff_at"])
    source = case["official_source"]
    if previous == corrected or not source.startswith("https://"):
        raise ValueError(
            f"{fixture}: correction needs a different kickoff and official HTTPS evidence"
        )
    official_day, official_time = case["official_local_kickoff"].split("T")
    evidence = resolve(date.fromisoformat(official_day), official_time, case["official_timezone"])
    if evidence.precision != "EXACT" or evidence.kickoff_at != corrected:
        raise ValueError(f"{fixture}: reviewed UTC kickoff does not match official local time")
    digest = sha256_json(case)
    outcome = {
        "fixture_id": str(fixture),
        "from": previous.isoformat(),
        "to": corrected.isoformat(),
    }
    if _recorded(connection, fixture, digest):
        return outcome | {"status": "ALREADY_APPLIED"}
    observed = _validate_move(connection, case, fixture, previous, corrected, apply=apply)
    if not apply:
        return outcome | {"status": "READY"}
    connection.execute(
        """UPDATE football.product_fixtures SET kickoff_at=%s, updated_at=%s,
                  status='SCHEDULED', home_score=NULL, away_score=NULL,
                  forecast_availability='NOT_ENOUGH_HISTORY'
           WHERE fixture_id=%s""",
        (corrected, observed, fixture),
    )
    record_fixture_mapping_decision(
        connection,
        case["provider"],
        case["native_id"],
        observed,
        UUID(case["snapshot_id"]),
        fixture,
        "MANUAL_ACCEPTED",
        OFFICIAL_SCHEDULE_CORRECTION,
        {
            "prior_kickoff_at": previous.isoformat(),
            "kickoff_at": corrected.isoformat(),
            "official_source": source,
            "official_source_sha256": case["official_source_sha256"],
            "review_sha256": digest,
        },
    )
    return outcome | {"status": "APPLIED"}


def correct_kickoffs(
    connection: Connection[Any], cases: list[dict[str, Any]], *, apply: bool
) -> list[dict[str, str]]:
    """Validate the whole batch in one transaction protected from ingestion writes."""
    fixtures = {UUID(case["fixture_id"]) for case in cases}
    if not cases or len(cases) != len(fixtures):
        raise ValueError("provide a nonempty reviewed batch with one entry per fixture")
    with connection.transaction():
        if apply:
            acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        else:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return [_move(connection, case, apply=apply) for case in cases]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review", type=Path)
    parser.add_argument("--apply", action="store_true", help="apply the reviewed batch")
    args = parser.parse_args()
    cases = json.loads(args.review.read_text())["cases"]
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as connection:
        print(json.dumps(correct_kickoffs(connection, cases, apply=args.apply), indent=2))


if __name__ == "__main__":
    main()
