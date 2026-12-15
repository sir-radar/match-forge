"""Preview or apply an explicitly reviewed official schedule correction batch."""

from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg
from football.product.domain import sha256_json
from football.product.fixture_attribution import correction_attribution
from football.product.fixture_kickoff_authority import (
    OFFICIAL_SCHEDULE_CORRECTION,
    record_correction,
)
from football.product.fixture_schedule import record_fixture_mapping_decision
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
    # The official schedule, not a provider snapshot, supplies the kickoff.
    correction = record_correction(
        connection,
        {"authority": "OFFICIAL_SCHEDULE", "rejected_kickoffs": [previous.isoformat()], **case},
        fixture,
        str(uuid5(NAMESPACE_URL, f"matchforge:reviewed-kickoff:{digest}")),
        "reviewed-fixture-kickoffs",
        "scripts.reviewed_fixture_kickoffs",
        "APPLIED",
        previous,
        corrected,
    )
    with correction_attribution(connection, correction):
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


def _validate_batch(cases: list[dict[str, Any]]) -> None:
    fixtures = {UUID(case["fixture_id"]) for case in cases}
    if not cases or len(cases) != len(fixtures):
        raise ValueError("provide a nonempty reviewed batch with one entry per fixture")


def preview_kickoffs(
    connection: Connection[Any], cases: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """Report an identity blocker per case so an independent case can proceed."""
    _validate_batch(cases)
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        results = []
        for case in cases:
            try:
                results.append(_move(connection, case, apply=False))
            except ValueError as error:
                results.append(
                    {"fixture_id": case["fixture_id"], "status": "BLOCKED", "reason": str(error)}
                )
        return results


def correct_kickoffs(
    connection: Connection[Any], cases: list[dict[str, Any]], *, apply: bool
) -> list[dict[str, str]]:
    """Validate the whole batch in one transaction protected from ingestion writes."""
    _validate_batch(cases)
    with connection.transaction():
        if apply:
            acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        else:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return [_move(connection, case, apply=apply) for case in cases]


def verify_kickoff(
    connection: Connection[Any], case: dict[str, Any], *, events_verified: bool = False
) -> dict[str, Any]:
    """Verify the committed decision, both date invalidations and affected refreshes."""
    fixture = UUID(case["fixture_id"])
    before = exact_provider_kickoff(case["prior_kickoff_at"])
    after = exact_provider_kickoff(case["kickoff_at"])
    row = connection.execute(
        """
        SELECT d.observed_at,
               EXISTS (SELECT 1 FROM football.product_serving_fixtures f
                       WHERE f.fixture_id=d.candidate_fixture_id AND f.kickoff_at=%s),
               EXISTS (SELECT 1 FROM football.match_provider_mappings m
                       JOIN football.providers p ON p.id=m.provider_id
                       WHERE m.match_id=d.candidate_fixture_id AND m.valid_to IS NULL
                         AND p.code=d.provider_code AND m.provider_match_id=d.provider_match_id)
        FROM football.product_provider_mapping_decisions d
        WHERE d.candidate_fixture_id=%s AND d.disposition='MANUAL_ACCEPTED' AND d.reason=%s
          AND d.evidence->>'review_sha256'=%s
        ORDER BY d.observed_at DESC LIMIT 1
        """,
        (after, fixture, OFFICIAL_SCHEDULE_CORRECTION, sha256_json(case)),
    ).fetchone()
    if row is None:
        return _verify_reviewed_duplicate(connection, case, events_verified=events_verified)
    recorded, serves, binding = row
    return _refresh_checks(connection, fixture, before, after, recorded) | {
        "decision": True,
        "serving_kickoff": serves,
        "provider_binding": binding,
        "date_events": events_verified
        or _committed_date_events(connection, fixture, before, after, recorded),
    }


def _refresh_checks(
    connection: Connection[Any],
    fixture: UUID,
    before: datetime,
    after: datetime,
    recorded: datetime,
) -> dict[str, bool]:
    row = connection.execute(
        """
        SELECT (%s <= %s OR EXISTS (
                    SELECT 1 FROM football.product_forecast_refresh_work w
                    WHERE w.fixture_id=%s AND w.completed_at>=%s
                      AND w.generation=w.completed_generation)),
               EXISTS (SELECT 1 FROM football.product_context_report_refresh_work w
                       WHERE w.fixture_id=%s AND w.completed_at>=%s
                         AND w.generation=w.completed_generation),
               NOT EXISTS (SELECT 1 FROM football.external_context_pending_days q
                       WHERE q.kickoff_day IN ((%s AT TIME ZONE 'UTC')::date,
                                               (%s AT TIME ZONE 'UTC')::date)),
               NOT EXISTS (SELECT 1 FROM football.external_predictions p
                       LEFT JOIN football.product_report_refresh_work w
                         ON w.scope_id=p.prediction_id AND w.report_kind='COMPARISON'
                        AND w.horizon='LATEST'
                       WHERE p.fixture_id=%s
                         AND (w.completed_at IS NULL OR w.completed_at<%s
                              OR w.completed_generation<w.generation)),
               NOT EXISTS (SELECT 1 FROM football.external_prediction_bindings b
                       JOIN football.external_prediction_refresh_work w USING (prediction_id)
                       WHERE b.fixture_id=%s
                         AND w.completed_generation<w.generation)
        """,
        (
            after,
            recorded,
            fixture,
            recorded,
            fixture,
            recorded,
            before,
            after,
            fixture,
            recorded,
            fixture,
        ),
    ).fetchone()
    assert row is not None
    return dict(
        zip(
            (
                "forecast_refresh",
                "context_report_refresh",
                "external_context_days",
                "comparison_report_refresh",
                "settlement_refresh",
            ),
            row,
            strict=True,
        )
    )


def _committed_date_events(
    connection: Connection[Any],
    fixture: UUID,
    before: datetime,
    after: datetime,
    observed: datetime,
) -> bool:
    rows = connection.execute(
        """
        SELECT count(DISTINCT scope) =
               CASE WHEN football.product_event_day_scope(%s)=football.product_event_day_scope(%s)
                    THEN 1 ELSE 2 END
        FROM football.product_events
        WHERE scope IN (football.product_event_day_scope(%s),football.product_event_day_scope(%s))
          AND entity_type='fixture' AND entity_id=%s AND published_at>=%s
          AND 'kickoff'=ANY(changes) AND 'fixture'=ANY(invalidates)
          AND payload->>'kickoff_at' IS NOT NULL
          AND (payload->>'kickoff_at')::timestamptz=%s
        """,
        (before, after, before, after, fixture, observed, after),
    ).fetchone()
    return rows == (True,)


def _verify_reviewed_duplicate(
    connection: Connection[Any], case: dict[str, Any], *, events_verified: bool
) -> dict[str, bool]:
    """Accept the governed duplicate outcome when it resolves the exact reviewed occurrence."""
    member = UUID(case["fixture_id"])
    before = exact_provider_kickoff(case["prior_kickoff_at"])
    after = exact_provider_kickoff(case["kickoff_at"])
    case_key = f"fixture:{case['provider']}:{case['native_id']}"
    row = connection.execute(
        """
        SELECT f.fixture_id, r.created_at, COALESCE(w.state='SUCCEEDED',false)
        FROM football.fixture_identity_resolutions r
        JOIN football.product_fixtures old ON old.fixture_id=r.member_fixture_id
        JOIN football.product_serving_fixtures f ON f.fixture_id=r.representative_fixture_id
        JOIN football.matches m ON m.id=f.fixture_id
        JOIN football.match_provider_mappings b ON b.match_id=f.fixture_id AND b.valid_to IS NULL
        JOIN football.providers p ON p.id=b.provider_id
        JOIN football.resolution_review_events e ON e.case_key=%s AND e.action='RESOLVE_DUPLICATE'
          AND e.detail->'preview'->'candidate'->>'fixture_id'=f.fixture_id::text
          AND e.recorded_at>=r.created_at
        LEFT JOIN football.resolution_recovery_work q ON q.request_id=e.request_id
        LEFT JOIN football.work_items w ON w.work_id=q.work_id
        WHERE r.member_fixture_id=%s AND r.active AND r.resolution_status='DUPLICATE_RESOLVED'
          AND r.evidence_json->>'provider'=p.code
          AND r.evidence_json->>'provider_match_id'=b.provider_match_id
          AND r.evidence_json ? 'schedule_move'
          AND old.kickoff_at=%s AND f.kickoff_at=%s AND m.season_id=%s
          AND f.competition_id=%s AND f.home_team_id=%s AND f.away_team_id=%s
          AND p.code=%s AND b.provider_match_id=%s
          AND NOT EXISTS (SELECT 1 FROM football.product_serving_fixtures
                          WHERE fixture_id=old.fixture_id)
        ORDER BY e.recorded_at DESC LIMIT 1
        """,
        (
            case_key,
            member,
            before,
            after,
            case["season_id"],
            case["competition_id"],
            case["home_team_id"],
            case["away_team_id"],
            case["provider"],
            case["native_id"],
        ),
    ).fetchone()
    if row is None:
        return {"decision": False}
    representative, recorded, recovery = row
    events = events_verified or connection.execute(
        """
        SELECT count(DISTINCT (entity_id,scope))=2 FROM football.product_events
        WHERE (entity_id,scope) IN ((%s,football.product_event_day_scope(%s)),
                                    (%s,football.product_event_day_scope(%s)))
          AND entity_type='fixture' AND published_at>=%s
          AND 'identity'=ANY(changes) AND 'fixture'=ANY(invalidates)
        """,
        (member, before, representative, after, recorded),
    ).fetchone() == (True,)
    return _refresh_checks(connection, representative, before, after, recorded) | {
        "duplicate_resolution": True,
        "date_events": events,
        "resolution_refresh": recovery is True,
    }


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
