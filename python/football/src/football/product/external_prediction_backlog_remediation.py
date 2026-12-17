"""Bounded, resumable, auditable External Predictions backlog remediation."""

from __future__ import annotations

import json
import time as clock
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.rows import dict_row

from football.product.external_prediction_association import (
    load_candidates,
    load_countries,
    load_known_team_index,
)
from football.product.external_prediction_matching import SourcePrediction, decide
from football.product.external_prediction_recovery import reconcile_pending_prediction
from football.product.team_identity_aliases import seed_confirmed_canonical_aliases

ACTOR = "system:external-prediction-backlog-remediation"
DATE_SEARCH_DAYS = 15

# Verified duplicate teams (Case A: Egypt El Mokawloon vs Modern Sport FC).
_VERIFIED_TEAM_MERGES: tuple[tuple[UUID, UUID, str], ...] = (
    (
        UUID("8bfb6d55-1a3b-54e0-ba1d-92a5b9fdea7c"),
        UUID("3305a7a1-5fde-5a9c-8f33-a9cb546ecf90"),
        "Al Mokawloon Al Arab SC = El Mokawloon",
    ),
    (
        UUID("4fd37261-b57c-5194-9898-6699377853fa"),
        UUID("1e223465-0c89-5a6a-a22e-16f7cacfb0d7"),
        "Modern Sport FC = Future FC (renamed Jul 2024)",
    ),
    (
        UUID("4fd37261-b57c-5194-9898-6699377853fa"),
        UUID("e7270896-cdf5-5e87-aeac-4b544988bf9c"),
        "Modern Sport FC = Modern Sport",
    ),
)

# Reasons that represent genuine identity ambiguity (never auto-delete).
_PROTECTED_IDENTITY_REASONS = frozenset(
    {
        "CANONICAL_IDENTITY_UNRESOLVED",
        "TEAM_CATEGORY_UNCONFIRMED",
    }
)


def dry_run_report(connection: Connection[Any]) -> dict[str, Any]:
    """Compute exact backlog counts without mutating the database."""
    with connection.cursor(row_factory=dict_row) as cursor:
        totals = cursor.execute(
            """SELECT count(*) AS total,
                      count(*) FILTER (WHERE effective_match_status = 'UNMATCHED') AS unmatched
               FROM football.external_prediction_current"""
        ).fetchone()
        by_reason = cursor.execute(
            """SELECT coalesce(cc.reason, 'NONE') AS reason, count(*) AS rows
               FROM football.external_prediction_current epc
               LEFT JOIN football.external_prediction_context_current cc
                 ON cc.prediction_id = epc.prediction_id
               WHERE epc.effective_match_status = 'UNMATCHED'
               GROUP BY 1
               ORDER BY 2 DESC"""
        ).fetchall()
        by_source = cursor.execute(
            """SELECT epc.source_code, count(*) AS rows
               FROM football.external_prediction_current epc
               WHERE epc.effective_match_status = 'UNMATCHED'
               GROUP BY 1
               ORDER BY 2 DESC"""
        ).fetchall()
        date_mismatches = cursor.execute(
            """SELECT count(*) AS cnt
               FROM football.external_prediction_current epc
               JOIN football.product_effective_fixtures f
                 ON f.fixture_id = epc.effective_fixture_id
               WHERE epc.prediction_date <> (f.kickoff_at AT TIME ZONE 'UTC')::date"""
        ).fetchone()
    return {
        "total_predictions": int(totals["total"]) if totals else 0,
        "unmatched_total": int(totals["unmatched"]) if totals else 0,
        "unmatched_by_reason": {r["reason"]: int(r["rows"]) for r in by_reason},
        "unmatched_by_source": {r["source_code"]: int(r["rows"]) for r in by_source},
        "date_mismatched_associated": int(date_mismatches["cnt"]) if date_mismatches else 0,
    }


def run_remediation(
    connection: Connection[Any],
    *,
    dry_run: bool = False,
    allow_delete: bool = False,
    time_budget_seconds: float = 240.0,
    progress: dict[str, Any] | None = None,
    stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run bounded, resumable, idempotent remediation across the external prediction backlog."""
    started = clock.monotonic()
    state = _init_state(connection, progress)
    if dry_run:
        state["completed"] = True
        state["after"] = state["before"]
        return state

    stages: tuple[tuple[str, Callable[[], None]], ...] = (
        ("stage1_done", lambda: _run_stage1(connection, state)),
        (
            "stage2_done",
            lambda: _resolve_duplicate_clusters(
                connection, state, started, time_budget_seconds, stop
            ),
        ),
        (
            "stage3_done",
            lambda: _run_stage3(connection, state, started, time_budget_seconds, stop),
        ),
        (
            "stage4_done",
            lambda: _rematch_open_predictions(
                connection, state, started, time_budget_seconds, stop
            ),
        ),
    )
    if allow_delete:
        stages = (
            *stages,
            ("stage5_done", lambda: _delete_irreconcilable_predictions(connection, state)),
        )
    for flag, fn in stages:
        if not state.get(flag):
            if flag != "stage5_done" and _budget_exceeded(started, time_budget_seconds, stop):
                state["completed"] = False
                return state
            fn()
            if flag != "stage5_done" and _budget_exceeded(started, time_budget_seconds, stop):
                state["completed"] = False
                return state
            state[flag] = True

    state["after"] = dry_run_report(connection)
    state["completed"] = True
    return state


def _init_state(connection: Connection[Any], progress: dict[str, Any] | None) -> dict[str, Any]:
    state: dict[str, Any] = dict(progress or {})
    if "before" not in state:
        state["before"] = dry_run_report(connection)
    state.setdefault("aliases_seeded", 0)
    state.setdefault("teams_merged", 0)
    state.setdefault("team_merge_results", [])
    state.setdefault("duplicate_groups_resolved", 0)
    state.setdefault("statarea_tz_corrected", 0)
    state.setdefault("date_repairs", 0)
    state.setdefault("dates_moved", 0)
    state.setdefault("rematched", 0)
    state.setdefault("deleted", 0)
    state.setdefault("deleted_ids", [])
    state.setdefault("retained_exceptions", [])
    return state


def _run_stage1(connection: Connection[Any], state: dict[str, Any]) -> None:
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        seeded = seed_confirmed_canonical_aliases(cursor, recorded_by=ACTOR)
        state["aliases_seeded"] += int(seeded.get("registered", 0))
    _apply_verified_team_merges(connection, state)


def _run_stage3(
    connection: Connection[Any],
    state: dict[str, Any],
    started: float,
    budget: float,
    stop: Callable[[], bool] | None = None,
) -> None:
    _fix_statarea_timezone_rows(connection, state)
    _repair_corrupted_date_corrections(connection, state)
    if _budget_exceeded(started, budget, stop):
        return
    _reconcile_wrong_dates(connection, state, started, budget, stop)


def _budget_exceeded(
    started: float,
    budget: float,
    stop: Callable[[], bool] | None = None,
) -> bool:
    return (stop is not None and stop()) or (clock.monotonic() - started) >= max(5.0, budget)


def _apply_verified_team_merges(connection: Connection[Any], state: dict[str, Any]) -> None:
    from football.product.team_merge import apply_merge

    for survivor, absorbed, ref in _VERIFIED_TEAM_MERGES:
        try:
            res = apply_merge(
                connection,
                survivor,
                absorbed,
                min_pairs_per_season=1,
                approval_reference=ref,
                confirm=True,
            )
            state["team_merge_results"].append(
                {
                    "survivor": str(survivor),
                    "absorbed": str(absorbed),
                    "status": res.get("status", "APPLIED" if res.get("applied") else "SKIPPED"),
                }
            )
            if res.get("applied"):
                state["teams_merged"] += 1
        except Exception as exc:
            state["team_merge_results"].append(
                {
                    "survivor": str(survivor),
                    "absorbed": str(absorbed),
                    "status": f"ERROR:{type(exc).__name__}",
                }
            )


def _resolve_duplicate_clusters(
    connection: Connection[Any],
    state: dict[str, Any],
    started: float,
    budget: float,
    stop: Callable[[], bool] | None = None,
) -> None:
    from football.product.fixture_matchday_duplicates import resolve_fixtures

    with connection.cursor(row_factory=dict_row) as cursor:
        clusters = cursor.execute(
            """SELECT DISTINCT cc.candidate_fixture_ids
               FROM football.external_prediction_current epc
               JOIN football.external_prediction_context_current cc
                 ON cc.prediction_id = epc.prediction_id
               WHERE epc.effective_match_status = 'UNMATCHED'
                 AND cc.reason = 'MULTIPLE_CANDIDATES'
                 AND cardinality(cc.candidate_fixture_ids) >= 2"""
        ).fetchall()
    for row in clusters:
        if _budget_exceeded(started, budget, stop):
            return
        cids = [UUID(str(cid)) for cid in row["candidate_fixture_ids"]]
        try:
            res = resolve_fixtures(connection, cids)
            state["duplicate_groups_resolved"] += int(res.get("resolved", 0))
        except Exception:
            continue
    _ensure_case_a_merged(connection, state)


def _ensure_case_a_merged(connection: Connection[Any], state: dict[str, Any]) -> None:
    """Ensure verified Case A (El Mokawloon vs Future FC) duplicates merge onto b0c48662."""
    from uuid import uuid4

    from football.product import fixture_duplicate_reports as reports

    legacy_id = "490ffee1-4f95-5206-b99e-64eaa13ba3fa"
    preferred_id = "b0c48662-5ad7-5705-818e-4f74bc198030"
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """SELECT f.fixture_id::text AS fixture_id, r.resolution_status
               FROM football.product_fixtures f
               LEFT JOIN football.fixture_identity_resolutions r
                 ON r.member_fixture_id = f.fixture_id AND r.active
               WHERE f.fixture_id = ANY(%s::uuid[])""",
            ([legacy_id, preferred_id],),
        ).fetchall()
    unresolved = [
        r["fixture_id"] for r in rows if r.get("resolution_status") != "DUPLICATE_RESOLVED"
    ]
    if len(unresolved) < 2:
        return
    try:
        with connection.transaction() as tx:
            prev = reports.preview(
                connection,
                {"fixture_ids": [legacy_id, preferred_id], "preferred_fixture_id": preferred_id},
            )
            tx.force_rollback = True
        version = prev.get("evidence_version")
        if not isinstance(version, str):
            return
        res = reports.submit(
            connection,
            {
                "fixture_ids": [legacy_id, preferred_id],
                "preferred_fixture_id": preferred_id,
                "confirm_same_occurrence": True,
                "reason": (
                    "Verified Egypt Premier League duplicate: "
                    "El Mokawloon vs Future FC = Al Mokawloon Al Arab vs Modern Sport FC"
                ),
                "evidence_version": version,
                "request_id": str(uuid4()),
            },
            "admin:session",
        )
        if res.get("consolidated") or res.get("status") == "CONSOLIDATED":
            state["duplicate_groups_resolved"] += 1
    except Exception:
        return


def _fix_statarea_timezone_rows(connection: Connection[Any], state: dict[str, Any]) -> None:
    berlin = ZoneInfo("Europe/Berlin")
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """SELECT ep.prediction_id, ep.prediction_date, ep.source_kickoff_at
               FROM football.external_prediction_effective ep
               WHERE ep.source_code = 'statarea'
                 AND ep.source_timezone = 'UTC'
                 AND ep.source_kickoff_at IS NOT NULL
                 AND NOT EXISTS (
                     SELECT 1 FROM football.external_prediction_date_corrections dc
                     WHERE dc.prediction_id = ep.prediction_id
                       AND dc.reason = 'Statarea Europe/Berlin timezone correction'
                 )"""
        ).fetchall()
    if not rows:
        return
    with connection.transaction(), connection.cursor() as cursor:
        for row in rows:
            naive_dt = row["source_kickoff_at"].astimezone(UTC).replace(tzinfo=None)
            corrected_utc = naive_dt.replace(tzinfo=berlin).astimezone(UTC)
            cursor.execute(
                """INSERT INTO football.external_prediction_date_corrections (
                       prediction_id, corrected_prediction_date, corrected_kickoff_at,
                       corrected_timezone, reason, evidence, corrected_by
                   ) VALUES (%s, %s, %s, 'Europe/Berlin',
                             'Statarea Europe/Berlin timezone correction', %s::jsonb, %s)""",
                (
                    row["prediction_id"],
                    corrected_utc.date(),
                    corrected_utc,
                    json.dumps(
                        {
                            "previous_kickoff_at": row["source_kickoff_at"].isoformat(),
                            "corrected_kickoff_at": corrected_utc.isoformat(),
                        }
                    ),
                    ACTOR,
                ),
            )
            cursor.execute(
                "SELECT football.enqueue_external_prediction_refresh(%s)",
                (row["prediction_id"],),
            )
            state["statarea_tz_corrected"] += 1


def _repair_corrupted_date_corrections(connection: Connection[Any], state: dict[str, Any]) -> None:
    """Repair date corrections where corrected_prediction_date disagrees with kickoff UTC date."""
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """SELECT DISTINCT ON (dc.prediction_id)
                      dc.prediction_id,
                      dc.corrected_prediction_date,
                      dc.corrected_kickoff_at,
                      dc.corrected_timezone,
                      (dc.corrected_kickoff_at AT TIME ZONE 'UTC')::date AS expected_date
               FROM football.external_prediction_date_corrections dc
               ORDER BY dc.prediction_id, dc.corrected_at DESC, dc.correction_id DESC"""
        ).fetchall()
    mismatched = [
        row
        for row in rows
        if row["corrected_kickoff_at"] is not None
        and row["expected_date"] is not None
        and row["corrected_prediction_date"] != row["expected_date"]
    ]
    if not mismatched:
        return
    with connection.transaction(), connection.cursor() as cursor:
        for row in mismatched:
            cursor.execute(
                """INSERT INTO football.external_prediction_date_corrections (
                       prediction_id, corrected_prediction_date, corrected_kickoff_at,
                       corrected_timezone, reason, evidence, corrected_by
                   ) VALUES (
                       %s, %s, %s, %s,
                       'Repaired off-by-one date correction to match kickoff UTC date',
                       %s::jsonb, %s
                   )""",
                (
                    row["prediction_id"],
                    row["expected_date"],
                    row["corrected_kickoff_at"],
                    row["corrected_timezone"],
                    json.dumps(
                        {
                            "previous_corrected_date": row["corrected_prediction_date"].isoformat(),
                            "repaired_prediction_date": row["expected_date"].isoformat(),
                            "kickoff_at": row["corrected_kickoff_at"].isoformat(),
                        }
                    ),
                    ACTOR,
                ),
            )
            cursor.execute(
                "SELECT football.enqueue_external_prediction_refresh(%s)",
                (row["prediction_id"],),
            )
            state["date_repairs"] = state.get("date_repairs", 0) + 1


def _reconcile_wrong_dates(
    connection: Connection[Any],
    state: dict[str, Any],
    started: float,
    budget: float,
    stop: Callable[[], bool] | None = None,
) -> None:
    with connection.cursor(row_factory=dict_row) as cursor:
        countries = load_countries(cursor)
        known_teams = load_known_team_index(cursor)
        candidates_to_check = cursor.execute(
            """SELECT epc.prediction_id, epc.source_code, epc.prediction_date,
                      epc.competition_text, epc.home_team_text, epc.away_team_text,
                      epc.source_kickoff_at
               FROM football.external_prediction_current epc
               LEFT JOIN football.external_prediction_context_current cc
                 ON cc.prediction_id = epc.prediction_id
               LEFT JOIN football.product_effective_fixtures f
                 ON f.fixture_id = epc.effective_fixture_id
               WHERE (
                   epc.effective_match_status = 'UNMATCHED'
                   AND coalesce(cc.reason, '') IN (
                       'NO_CORRESPONDING_FIXTURE', 'KICKOFF_MISMATCH',
                       'RESCHEDULED_KICKOFF', 'ONE_TEAM_ONLY',
                       'OPPONENT_UNCONFIRMED', 'COMPETITION_MISMATCH'
                   )
               ) OR (
                   f.fixture_id IS NOT NULL
                   AND abs(epc.prediction_date - (f.kickoff_at AT TIME ZONE 'UTC')::date) >= 1
                   AND NOT (
                       abs(epc.prediction_date - (f.kickoff_at AT TIME ZONE 'UTC')::date) = 1
                       AND (
                           extract(hour FROM f.kickoff_at AT TIME ZONE 'UTC') < 3
                           OR extract(hour FROM f.kickoff_at AT TIME ZONE 'UTC') >= 21
                       )
                   )
               )
               ORDER BY epc.prediction_date DESC"""
        ).fetchall()

    window_cache: dict[tuple[date, date], list[Any]] = {}
    for row in candidates_to_check:
        if _budget_exceeded(started, budget, stop):
            return
        pred_date: date = row["prediction_date"]
        start = pred_date - timedelta(days=DATE_SEARCH_DAYS)
        end = pred_date + timedelta(days=DATE_SEARCH_DAYS + 1)
        if (start, end) not in window_cache:
            with connection.cursor(row_factory=dict_row) as cursor:
                window_cache[(start, end)] = load_candidates(cursor, start, end)
        fixtures = window_cache[(start, end)]

        candidate_dates = sorted(
            {
                f.kickoff_at.astimezone(UTC).date()
                for f in fixtures
                if f.kickoff_at.astimezone(UTC).date() != pred_date
            }
        )
        matched_dates: list[tuple[date, UUID, Any]] = []
        for test_date in candidate_dates:
            probe = SourcePrediction(
                source_code=row["source_code"],
                prediction_date=test_date,
                competition=row["competition_text"],
                home_team=row["home_team_text"],
                away_team=row["away_team_text"],
                source_kickoff_at=None,
            )
            dec = decide(probe, fixtures, countries, known_teams=known_teams)
            if dec.classification == "CONTEXTUAL_MATCH" and dec.fixture_id is not None:
                chosen_assessment = next(
                    (c for c in dec.candidates if c.fixture.effective_fixture_id == dec.fixture_id),
                    None,
                )
                if chosen_assessment is None or chosen_assessment.date not in {
                    "EXACT_KICKOFF",
                    "SAME_DAY",
                }:
                    continue
                chosen = chosen_assessment.fixture
                actual_date = chosen.kickoff_at.astimezone(UTC).date()
                if test_date != actual_date:
                    continue
                matched_dates.append((actual_date, dec.fixture_id, chosen))

        # Only move when a unique true match day is found across the ±15-day window.
        unique_fixtures = {fid for _, fid, _ in matched_dates}
        if len(unique_fixtures) != 1:
            continue
        true_date, target_fid, chosen_fix = matched_dates[0]
        if true_date == pred_date or chosen_fix is None:
            continue
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO football.external_prediction_date_corrections (
                       prediction_id, corrected_prediction_date, corrected_kickoff_at,
                       reason, evidence, corrected_by
                   ) VALUES (%s, %s, %s, 'Reconciled historical fixture date', %s::jsonb, %s)""",
                (
                    row["prediction_id"],
                    true_date,
                    chosen_fix.kickoff_at if chosen_fix is not None else None,
                    json.dumps(
                        {
                            "previous_prediction_date": pred_date.isoformat(),
                            "corrected_prediction_date": true_date.isoformat(),
                            "target_fixture_id": str(target_fid),
                        }
                    ),
                    ACTOR,
                ),
            )
            cursor.execute(
                "SELECT football.enqueue_external_prediction_refresh(%s)",
                (row["prediction_id"],),
            )
        state["dates_moved"] += 1


def _rematch_open_predictions(
    connection: Connection[Any],
    state: dict[str, Any],
    started: float,
    budget: float,
    stop: Callable[[], bool] | None = None,
) -> None:
    with connection.cursor(row_factory=dict_row) as cursor:
        open_rows = cursor.execute(
            """SELECT prediction_id
               FROM football.external_prediction_current
               WHERE effective_match_status = 'UNMATCHED'
               ORDER BY prediction_date DESC, prediction_id"""
        ).fetchall()
    for row in open_rows:
        if _budget_exceeded(started, budget, stop):
            return
        try:
            reconcile_pending_prediction(
                connection, UUID(str(row["prediction_id"])), datetime.now(UTC)
            )
            state["rematched"] += 1
        except Exception:
            continue


def _delete_irreconcilable_predictions(
    connection: Connection[Any],
    state: dict[str, Any],
) -> None:
    with connection.cursor(row_factory=dict_row) as cursor:
        irreconcilable = cursor.execute(
            """SELECT epc.prediction_id, epc.source_code, epc.prediction_date,
                      epc.competition_text, epc.home_team_text, epc.away_team_text,
                      coalesce(cc.reason, 'NONE') AS reason
               FROM football.external_prediction_current epc
               LEFT JOIN football.external_prediction_context_current cc
                 ON cc.prediction_id = epc.prediction_id
               WHERE epc.effective_match_status = 'UNMATCHED'
               ORDER BY epc.prediction_date DESC, epc.prediction_id"""
        ).fetchall()

    to_delete = []
    for row in irreconcilable:
        if row["reason"] in _PROTECTED_IDENTITY_REASONS:
            state["retained_exceptions"].append(
                {
                    "prediction_id": str(row["prediction_id"]),
                    "source_code": row["source_code"],
                    "prediction_date": row["prediction_date"].isoformat(),
                    "home_team": row["home_team_text"],
                    "away_team": row["away_team_text"],
                    "reason": row["reason"],
                }
            )
            continue
        if row["reason"] == "NO_CORRESPONDING_FIXTURE":
            to_delete.append(row)
        else:
            state["retained_exceptions"].append(
                {
                    "prediction_id": str(row["prediction_id"]),
                    "source_code": row["source_code"],
                    "prediction_date": row["prediction_date"].isoformat(),
                    "home_team": row["home_team_text"],
                    "away_team": row["away_team_text"],
                    "reason": row["reason"],
                }
            )

    if not to_delete:
        return

    with connection.transaction(), connection.cursor() as cursor:
        for row in to_delete:
            pred_id = row["prediction_id"]
            cursor.execute(
                """INSERT INTO football.external_prediction_deletions (
                       prediction_id, reason, evidence, deleted_by
                   ) VALUES (%s, %s, %s::jsonb, %s)
                   ON CONFLICT (prediction_id) DO NOTHING""",
                (
                    pred_id,
                    (
                        f"Irreconcilable after full identity and ±{DATE_SEARCH_DAYS}d "
                        f"date sweep ({row['reason']})"
                    ),
                    json.dumps(
                        {
                            "source_code": row["source_code"],
                            "prediction_date": row["prediction_date"].isoformat(),
                            "competition": row["competition_text"],
                            "home_team": row["home_team_text"],
                            "away_team": row["away_team_text"],
                            "context_reason": row["reason"],
                        }
                    ),
                    ACTOR,
                ),
            )
            cursor.execute(
                """UPDATE football.external_match_recovery
                   SET state = 'DELETED', cause = 'IRRECONCILABLE_DELETED',
                       updated_at = clock_timestamp()
                   WHERE prediction_id = %s AND state <> 'DELETED'""",
                (pred_id,),
            )
            state["deleted"] += 1
            state["deleted_ids"].append(str(pred_id))
