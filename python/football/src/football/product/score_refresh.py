"""Score refresh: recover missing results for one local matchday.

A refresh is result recovery narrowed to the past fixtures of one matchday in the
reader's time zone (``RecoveryRequest.window``). It reuses every recovery route,
identity rule and conflict rule unchanged; it only changes scope and pacing:
providers run concurrently on their own connections, each resolved result is
committed (and so published) as soon as its provider date is processed, and no
fixture is imported, rechecked for corrections or reconciled system-wide.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.errors import CheckViolation
from psycopg.pq import TransactionStatus

from football.product import fixture_kickoff_authority as kickoff_authority
from football.product import fixture_reschedule, matchday_integrity
from football.product.fixture_same_day import SERVED
from football.product.result_recovery import RESOLVED
from football.storage.locks import (
    FIXTURE_CROSSWALK_LOCK,
    IDENTITY_ADMISSION_LOCK,
    bounded_critical_section,
)

# Recovery outcomes the matchday summary reports by name; any other unresolved
# outcome is "unresolved".
_CONFLICT = frozenset({"RESULT_CONFLICT"})
_UNAVAILABLE = frozenset({"PROVIDER_UNAVAILABLE", "PROVIDER_RATE_LIMITED"})

ProviderStep = Callable[[], Mapping[str, object] | None]


def matchday_window(day: date, timezone: str) -> tuple[datetime, datetime]:
    """UTC [start, end) of ``day`` in ``timezone``, correct across DST changes."""
    zone = ZoneInfo(timezone)
    start = datetime.combine(day, time.min, zone)
    end = datetime.combine(day + timedelta(days=1), time.min, zone)
    return start.astimezone(UTC), end.astimezone(UTC)


def run_concurrently(steps: Sequence[tuple[str, ProviderStep]]) -> dict[str, object]:
    """Run independent provider steps at once; one slow provider never blocks another."""
    if not steps:
        return {}
    with ThreadPoolExecutor(max_workers=len(steps), thread_name_prefix="score-refresh") as pool:
        futures = {name: pool.submit(step) for name, step in steps}
        return {name: future.result() for name, future in futures.items()}


def resolve_competition_root(
    connection: Connection[Any], competition_id: UUID | None
) -> UUID | None:
    """Resolve an optional competition ID to its canonical root competition ID."""
    if competition_id is None:
        return None
    row = connection.execute(
        "SELECT football.product_competition_root(%s)", (competition_id,)
    ).fetchone()
    _idle(connection)
    return row[0] if row and row[0] is not None else competition_id


def matchday_summary(
    connection: Connection[Any],
    window: tuple[datetime, datetime],
    *,
    competition_root: UUID | None = None,
) -> dict[str, object]:
    """Where each served fixture of the matchday stands after the refresh."""
    rows = connection.execute(
        """WITH served AS (
            SELECT f.fixture_id,f.status,f.kickoff_at,
                   EXISTS (SELECT 1 FROM football.product_result_recovery_candidates c
                           WHERE c.fixture_id=f.fixture_id) AS incomplete
            FROM football.product_fixtures f
            WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s
              AND (%(competition_root)s::uuid IS NULL
                   OR football.product_competition_root(f.competition_id)=%(competition_root)s)
              AND NOT EXISTS (
                  SELECT 1 FROM football.fixture_identity_resolutions r
                  WHERE r.member_fixture_id=f.fixture_id AND r.active
                    AND r.representative_fixture_id<>f.fixture_id)
        )
        SELECT s.fixture_id::text,s.status,s.kickoff_at>statement_timestamp(),s.incomplete,
               COALESCE(array_agg(DISTINCT st.outcome) FILTER (WHERE st.outcome IS NOT NULL),
                        '{}')
        FROM served s
        LEFT JOIN football.product_result_recovery_state st ON st.fixture_id=s.fixture_id
        GROUP BY s.fixture_id,s.status,s.kickoff_at,s.incomplete""",
        {"start": window[0], "end": window[1], "competition_root": competition_root},
    ).fetchall()
    connection.commit()
    fixtures: dict[str, str] = {}
    for fixture_id, status, upcoming, incomplete, outcomes in rows:
        fixtures[fixture_id] = _category(status, upcoming, incomplete, set(outcomes))
    counts: dict[str, int] = {}
    for category in fixtures.values():
        counts[category] = counts.get(category, 0) + 1
    return {"counts": dict(sorted(counts.items())), "fixtures": dict(sorted(fixtures.items()))}


def _category(status: str, upcoming: bool, incomplete: bool, outcomes: set[str]) -> str:
    if status in {"POSTPONED", "CANCELLED", "ABANDONED", "SUSPENDED"}:
        return "NOT_PLAYED"
    if upcoming:
        return "UPCOMING"
    if not incomplete:
        # Within four hours of kickoff an unfinished fixture belongs to live
        # synchronization, not to result recovery.
        return "VERIFIED" if status in {"FINISHED", "AWARDED"} else "IN_PROGRESS"
    if outcomes & _CONFLICT:
        return "CONFLICTING"
    if outcomes and outcomes <= _UNAVAILABLE:
        return "TEMPORARILY_UNAVAILABLE"
    return "UNRESOLVED"


_SCORE_PREP_ACTOR = "system:score-refresh-prepass"
_SCORE_PREP_POLICY = "ScoreRefreshPrepassV1"


def _idle(connection: Connection[Any]) -> None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


def _consolidate_awaiting_reschedules(
    connection: Connection[Any], remaining: Sequence[UUID]
) -> tuple[int, set[UUID]]:
    if not remaining:
        return 0, set()
    _idle(connection)
    with connection.transaction():
        decisions = fixture_reschedule.assess(
            connection, fixture_ids=list(remaining), limit=len(remaining)
        )
    eligible = [d for d in decisions if d.representative is not None]
    if not eligible:
        return 0, set()
    _idle(connection)
    written = fixture_reschedule.resolve_reschedules(
        connection, fixture_ids=[d.member for d in eligible], limit=len(eligible)
    )
    return written, {d.member for d in eligible}


def _apply_one_relocation(
    connection: Connection[Any], survivor_id: UUID, ruling: dict[str, Any]
) -> tuple[int, int]:
    """Apply one DB-verified kickoff relocation or twin consolidation."""
    recommended = ruling["recommended_kickoff_at"]
    target = datetime.fromisoformat(recommended)
    with connection.transaction():
        if kickoff_authority._score_disagrees(connection, [survivor_id], recommended):
            return 0, 0
        twins = kickoff_authority.destination_twins(connection, survivor_id, target)
    if twins:
        consolidated, _ = kickoff_authority._consolidate_with_destination_twin(
            connection, survivor_id, twins, _SCORE_PREP_ACTOR
        )
        return (1, 0) if consolidated else (0, 0)
    try:
        _idle(connection)
        with bounded_critical_section(
            connection,
            (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK),
            operation="score_refresh_relocate",
        ):
            connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents IMMEDIATE")
            kickoff_authority.apply(
                connection,
                {**ruling, "differs": True},
                survivor_id,
                str(uuid4()),
                _SCORE_PREP_POLICY,
                _SCORE_PREP_ACTOR,
            )
            connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
        return 0, 1
    except (CheckViolation, ValueError):
        if connection.info.transaction_status != TransactionStatus.IDLE:
            connection.rollback()
        return 0, 0


def _relocate_awaiting_kickoffs(
    connection: Connection[Any], remaining: Sequence[UUID]
) -> tuple[int, int, set[UUID]]:
    if not remaining:
        return 0, 0, set()
    _idle(connection)
    with connection.transaction():
        member_map = {m.fixture_id: m for m in kickoff_authority.members(connection, remaining)}
        groups = [([member_map[fid]], member_map[fid]) for fid in remaining if fid in member_map]
        rulings = kickoff_authority.decide_batch(connection, groups)
    consolidated = 0
    relocated = 0
    touched: set[UUID] = set()
    for (_grp, survivor), ruling in zip(groups, rulings, strict=True):
        if ruling["status"] != kickoff_authority.ACCEPTED or not ruling["recommended_kickoff_at"]:
            continue
        cons, mov = _apply_one_relocation(connection, survivor.fixture_id, ruling)
        if cons or mov:
            consolidated += cons
            relocated += mov
            touched.add(survivor.fixture_id)
    return consolidated, relocated, touched


def prepare_matchday_scores(
    connection: Connection[Any],
    window: tuple[datetime, datetime],
    *,
    now: datetime | None = None,
    competition_root: UUID | None = None,
) -> dict[str, Any]:
    """Fast DB-first Awaiting Results pre-pass before external provider score recovery."""
    moment = now or datetime.now(UTC)
    _idle(connection)
    rows = connection.execute(
        f"""SELECT f.fixture_id, f.kickoff_at, f.status, f.home_score
            FROM football.product_fixtures f
            WHERE f.kickoff_at >= %(start)s AND f.kickoff_at < %(end)s
              AND (%(competition_root)s::uuid IS NULL
                   OR football.product_competition_root(f.competition_id) = %(competition_root)s)
              AND {SERVED.format(f="f")}""",
        {"start": window[0], "end": window[1], "competition_root": competition_root},
    ).fetchall()
    connection.commit()

    awaiting_ids = [
        fid
        for fid, kickoff, status, _hs in rows
        if matchday_integrity.is_awaiting_result(status, kickoff, moment)
    ]
    if not awaiting_ids:
        return {
            "awaiting_results_examined": 0,
            "awaiting_results_resolved": 0,
            "duplicates_consolidated": 0,
            "relocated": 0,
            "db_recovered": 0,
            "statuses_corrected": 0,
            "remediated_fixtures": [],
        }

    remediated: set[UUID] = set()
    duplicates_consolidated = 0
    for entry in matchday_integrity.consolidate_reassigned_orphans(
        connection, fixture_ids=awaiting_ids, apply=True, actor=_SCORE_PREP_ACTOR
    ):
        if entry["applied"]:
            duplicates_consolidated += 1
            remediated.add(entry["member_fixture_id"])

    for item in matchday_integrity.consolidate_awaiting_same_day_twins(
        connection,
        [fid for fid in awaiting_ids if fid not in remediated],
        competition_root=competition_root,
        apply=True,
        actor=_SCORE_PREP_ACTOR,
    ):
        survivor = UUID(str(item["survivor_id"])) if item.get("survivor_id") else None
        for fid in item["fixture_ids"]:
            if fid != survivor and fid in awaiting_ids:
                duplicates_consolidated += 1
                remediated.add(fid)

    written, resched_ids = _consolidate_awaiting_reschedules(
        connection, [fid for fid in awaiting_ids if fid not in remediated]
    )
    duplicates_consolidated += written
    remediated.update(resched_ids)

    cons, relocated, moved_ids = _relocate_awaiting_kickoffs(
        connection, [fid for fid in awaiting_ids if fid not in remediated]
    )
    duplicates_consolidated += cons
    remediated.update(moved_ids)

    retained = matchday_integrity.recover_retained_observations(
        connection,
        [fid for fid in awaiting_ids if fid not in remediated or fid in moved_ids],
        now=moment,
        apply=True,
    )
    remediated.update(UUID(fid) for fid in retained["fixture_ids"])

    return {
        "awaiting_results_examined": len(awaiting_ids),
        "awaiting_results_resolved": len(remediated & set(awaiting_ids)),
        "duplicates_consolidated": duplicates_consolidated,
        "relocated": relocated,
        "db_recovered": retained["scores_recovered"],
        "statuses_corrected": retained["statuses_corrected"],
        "remediated_fixtures": sorted(str(fid) for fid in remediated),
    }


def refresh_summary(
    connection: Connection[Any],
    window: tuple[datetime, datetime],
    providers: Mapping[str, object],
    errors: Mapping[str, str],
    prepass: Mapping[str, Any] | None = None,
    *,
    competition_root: UUID | None = None,
) -> dict[str, object]:
    """One compact run summary. A provider failure is reported, not a run failure:
    other providers' results stand and the fixtures stay with scheduled recovery."""
    recovered: set[str] = set()
    for result in providers.values():
        if isinstance(result, Mapping):
            fixtures = result.get("fixtures")
            if isinstance(fixtures, Mapping):
                recovered |= {f for f, o in fixtures.items() if o in RESOLVED}
    if prepass:
        recovered |= set(prepass.get("remediated_fixtures", ()))
    matchday = matchday_summary(connection, window, competition_root=competition_root)
    summary: dict[str, object] = {
        "status": "COMPLETED",
        "scope": "SCORE_REFRESH",
        "window_start": window[0].isoformat(),
        "window_end": window[1].isoformat(),
        "recovered": len(recovered),
        "recovered_fixtures": sorted(recovered),
        "matchday": matchday["counts"],
        "fixture_states": matchday["fixtures"],
        "providers": {name: _provider_brief(result) for name, result in providers.items()},
        "provider_errors": dict(errors),
    }
    if competition_root is not None:
        summary["competition_id"] = str(competition_root)
    if prepass is not None:
        summary.update(
            awaiting_results_examined=prepass["awaiting_results_examined"],
            awaiting_results_resolved=prepass["awaiting_results_resolved"],
            duplicates_consolidated=prepass["duplicates_consolidated"],
            relocated=prepass["relocated"],
            db_recovered=prepass["db_recovered"],
            statuses_corrected=prepass["statuses_corrected"],
        )
    return summary


def _provider_brief(result: object) -> object:
    if not isinstance(result, Mapping):
        return result
    keys = (
        "status",
        "selected_dates",
        "outcomes",
        "recovered",
        "unresolved",
        "deferred_until",
        "attempted_requests",
        "stored_observations_reconciled",
        "failure_reasons",
        "reason",
    )
    return {key: result[key] for key in keys if key in result}
