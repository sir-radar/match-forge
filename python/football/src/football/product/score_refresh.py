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
from zoneinfo import ZoneInfo

from psycopg import Connection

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


def matchday_summary(
    connection: Connection[Any], window: tuple[datetime, datetime]
) -> dict[str, object]:
    """Where each served fixture of the matchday stands after the refresh."""
    rows = connection.execute(
        """WITH served AS (
            SELECT f.fixture_id,f.status,f.kickoff_at,
                   EXISTS (SELECT 1 FROM football.product_result_recovery_candidates c
                           WHERE c.fixture_id=f.fixture_id) AS incomplete
            FROM football.product_fixtures f
            WHERE f.kickoff_at>=%s AND f.kickoff_at<%s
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
        window,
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


def refresh_summary(
    connection: Connection[Any],
    window: tuple[datetime, datetime],
    providers: Mapping[str, object],
    errors: Mapping[str, str],
) -> dict[str, object]:
    """One compact run summary. A provider failure is reported, not a run failure:
    other providers' results stand and the fixtures stay with scheduled recovery."""
    recovered: set[str] = set()
    for result in providers.values():
        if isinstance(result, Mapping):
            fixtures = result.get("fixtures")
            if isinstance(fixtures, Mapping):
                recovered |= {f for f, o in fixtures.items() if o in RESOLVED}
    matchday = matchday_summary(connection, window)
    return {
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
