"""Score refresh: refresh the scores of existing fixtures of one local matchday.

A refresh is result recovery narrowed to the past fixtures of one matchday in the
reader's time zone (``RecoveryRequest.window``), optionally to one competition. It
updates scores and statuses of fixtures that already exist and nothing else. Its
sessions run under the ``score_only`` write scope, so the database itself refuses
to create a competition, season, team, fixture or provider mapping, to resolve an
identity, or to rehome or delete a fixture. A provider row that matches no existing
fixture stays unresolved for admin data acquisition and reconciliation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.pq import TransactionStatus

from football.product import matchday_integrity
from football.product.fixture_same_day import SERVED
from football.product.result_recovery import RESOLVED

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
                           WHERE c.fixture_id=f.fixture_id
                             AND c.recovery_reason <> 'HISTORY_UNQUALIFIED') AS incomplete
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


def _idle(connection: Connection[Any]) -> None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


# Session write scopes enforced by football.enforce_operation_write_scope().
SCORE_ONLY = "score_only"
NO_NEW_IDENTITY = "no_new_identity"


def bind_write_scope(connection: Connection[Any], scope: str) -> None:
    """Declare for this session what the operation may write; the database refuses
    anything else. Committed at once so a later rollback cannot drop it."""
    _idle(connection)
    connection.execute("SELECT set_config('matchforge.write_scope', %s, false)", (scope,))
    connection.commit()


def matchday_fixtures(
    connection: Connection[Any],
    window: tuple[datetime, datetime],
    *,
    competition_root: UUID | None = None,
) -> list[tuple[UUID, datetime, str]]:
    """Served existing fixtures of the matchday, narrowed to one competition root."""
    rows = connection.execute(
        f"""SELECT f.fixture_id, f.kickoff_at, f.status
            FROM football.product_fixtures f
            WHERE f.kickoff_at >= %(start)s AND f.kickoff_at < %(end)s
              AND (%(competition_root)s::uuid IS NULL
                   OR football.product_competition_root(f.competition_id) = %(competition_root)s)
              AND {SERVED.format(f="f")}""",
        {"start": window[0], "end": window[1], "competition_root": competition_root},
    ).fetchall()
    connection.commit()
    return [(row[0], row[1], row[2]) for row in rows]


def recover_from_retained_evidence(
    connection: Connection[Any],
    fixtures: Sequence[tuple[UUID, datetime, str]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Apply verified final scores already held as provider evidence, before any request.

    Score-only: it never consolidates, relocates or reschedules a fixture. Those are
    Resolve Duplicates and Correct Fixture Dates (and admin reconciliation).
    """
    moment = now or datetime.now(UTC)
    finished_ids = [fid for fid, _, status in fixtures if status in {"FINISHED", "AWARDED"}]
    missing_score_ids: set[UUID] = set()
    if finished_ids:
        missing_score_ids = {
            row[0]
            for row in connection.execute(
                """SELECT fixture_id FROM football.product_fixtures
                    WHERE fixture_id = ANY(%s::uuid[])
                      AND (home_score IS NULL OR away_score IS NULL)""",
                (finished_ids,),
            ).fetchall()
        }
        _idle(connection)
    awaiting = [
        fid
        for fid, kickoff, status in fixtures
        if matchday_integrity.is_awaiting_result(
            status, kickoff, moment, score_missing=(fid in missing_score_ids)
        )
    ]
    retained = matchday_integrity.recover_retained_observations(
        connection, awaiting, now=moment, apply=True
    )
    _idle(connection)
    return {
        "awaiting_results_examined": len(awaiting),
        "db_recovered": retained["scores_recovered"],
        "statuses_corrected": retained["statuses_corrected"],
        "remediated_fixtures": sorted(retained["fixture_ids"]),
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
            db_recovered=prepass["db_recovered"],
            statuses_corrected=prepass["statuses_corrected"],
        )
    summary["result"] = refresh_result(
        cast(Mapping[str, int], matchday["counts"]), len(recovered), providers, errors
    )
    return summary


# Provider failure reasons that mean a row could not be tied to one existing fixture.
_ASSOCIATION_REASONS = ("WRITE_SCOPE_REFUSED", "IDENTITY_CONFLICT", "PROVIDER_ENTITIES_UNTRUSTED")


def refresh_result(
    counts: Mapping[str, int],
    refreshed: int,
    providers: Mapping[str, object],
    errors: Mapping[str, str],
) -> dict[str, object]:
    """The reader-facing outcome: safe counts only, never provider diagnostics.

    ``outcome`` is COMPLETE when every provider ran, PARTIAL when some provider failed
    or was unavailable but others ran, and FAILED when providers ran and none succeeded.
    """
    total = len(providers)
    failed = sorted(set(errors) & set(providers))
    association = 0
    for result in providers.values():
        reasons = result.get("failure_reasons") if isinstance(result, Mapping) else None
        if isinstance(reasons, Mapping):
            association += sum(
                int(n) for r, n in reasons.items()
                if isinstance(n, int) and str(r).startswith(_ASSOCIATION_REASONS)
            )  # fmt: skip
    verified = int(counts.get("VERIFIED", 0))
    unavailable = int(counts.get("TEMPORARILY_UNAVAILABLE", 0))
    if total and len(failed) == total and not refreshed:
        outcome = "FAILED"
    elif failed or unavailable:
        outcome = "PARTIAL"
    else:
        outcome = "COMPLETE"
    return {
        "outcome": outcome,
        "refreshed": refreshed,
        "no_new_score": max(0, verified - refreshed),
        "unresolved": int(counts.get("UNRESOLVED", 0)) + int(counts.get("CONFLICTING", 0)),
        "unresolved_associations": association,
        "skipped": sum(int(counts.get(k, 0)) for k in ("UPCOMING", "IN_PROGRESS", "NOT_PLAYED")),
        "temporarily_unavailable": unavailable,
        "providers_total": total,
        "providers_failed": len(failed),
    }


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
