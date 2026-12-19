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

FIXTURE_DISPOSITIONS = frozenset(
    {
        "SCORE_UPDATED",
        "ALREADY_CORRECT",
        "CONSENSUS_APPLIED",
        "WAITING_FOR_VERIFICATION",
        "VERIFICATION_ALREADY_ACTIVE",
        "VERIFICATION_COMPLETED",
        "VERIFICATION_FAILED",
        "WAITING_FOR_REPAIR",
        "REPAIR_ALREADY_ACTIVE",
        "REPAIR_DISPATCH_FAILED",
        "IDENTITY_UNRESOLVED",
        "AMBIGUOUS_MATCH",
        "NO_PROVIDER_RECORD",
        "PROVIDER_HAS_NO_SCORE",
        "PROVIDER_UNAVAILABLE",
        "PROVIDER_DISABLED",
        "PROVIDER_RATE_LIMITED",
        "NOT_YET_PLAYED",
        "NOT_APPLICABLE",
    }
)

ProviderStep = Callable[[], Mapping[str, object] | None]


def matchday_window(day: date, timezone: str) -> tuple[datetime, datetime]:
    """UTC [start, end) of ``day`` in ``timezone``, correct across DST changes."""
    zone = ZoneInfo(timezone)
    start = datetime.combine(day, time.min, zone)
    end = datetime.combine(day + timedelta(days=1), time.min, zone)
    return start.astimezone(UTC), end.astimezone(UTC)


def run_concurrently(steps: Sequence[tuple[str, ProviderStep]]) -> dict[str, object]:
    """Run independent provider steps at once; one slow or failing provider never blocks another."""
    if not steps:
        return {}
    with ThreadPoolExecutor(max_workers=len(steps), thread_name_prefix="score-refresh") as pool:
        futures = {name: pool.submit(step) for name, step in steps}
        results: dict[str, object] = {}
        for name, future in futures.items():
            try:
                results[name] = future.result()
            except Exception as error:  # noqa: BLE001 - isolate provider failures
                results[name] = {"status": "FAILED", "error": str(error)[:200]}
        return results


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
    fixture_ids: Sequence[UUID] | None = None,
) -> dict[str, object]:
    """Where each served fixture in scope stands after the refresh."""
    scoped_ids = list(dict.fromkeys(fixture_ids)) if fixture_ids is not None else None
    rows = connection.execute(
        """WITH served AS (
            SELECT f.fixture_id,f.status,f.kickoff_at,
                   EXISTS (SELECT 1 FROM football.product_result_recovery_candidates c
                           WHERE c.fixture_id=f.fixture_id
                             AND c.recovery_reason <> 'HISTORY_UNQUALIFIED') AS incomplete
            FROM football.product_fixtures f
            WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s
              AND (%(fixture_ids)s::uuid[] IS NULL OR f.fixture_id = ANY(%(fixture_ids)s::uuid[]))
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
        {
            "start": window[0],
            "end": window[1],
            "competition_root": competition_root,
            "fixture_ids": scoped_ids,
        },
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


def select_eligible_awaiting_fixtures(
    connection: Connection[Any],
    fixture_ids: Sequence[UUID],
    *,
    window: tuple[datetime, datetime] | None = None,
    competition_root: UUID | None = None,
    now: datetime | None = None,
) -> tuple[list[tuple[UUID, datetime, str]], list[UUID], dict[str, str]]:
    """Revalidate submitted fixture IDs against authoritative Awaiting Results rules.

    Queries only the submitted IDs (never the full day) and excludes settled,
    upcoming, in-play (<4h), not-played, out-of-window, or duplicate-member rows.
    """
    unique_ids = list(dict.fromkeys(fixture_ids))
    if not unique_ids:
        return [], [], {}
    start, end = window if window is not None else (None, None)
    rows = connection.execute(
        f"""SELECT f.fixture_id, f.kickoff_at, f.status, f.home_score, f.away_score,
                   ht.name || ' vs ' || at.name AS fixture_name
            FROM football.product_fixtures f
            JOIN football.product_teams ht ON ht.team_id = f.home_team_id
            JOIN football.product_teams at ON at.team_id = f.away_team_id
            WHERE f.fixture_id = ANY(%(fixture_ids)s::uuid[])
              AND (%(start)s::timestamptz IS NULL OR f.kickoff_at >= %(start)s)
              AND (%(end)s::timestamptz IS NULL OR f.kickoff_at < %(end)s)
              AND (%(competition_root)s::uuid IS NULL
                   OR football.product_competition_root(f.competition_id) = %(competition_root)s)
              AND {SERVED.format(f="f")}""",
        {
            "fixture_ids": unique_ids,
            "start": start,
            "end": end,
            "competition_root": competition_root,
        },
    ).fetchall()
    connection.commit()

    moment = now or datetime.now(UTC)
    by_id = {row[0]: row for row in rows}
    eligible: list[tuple[UUID, datetime, str]] = []
    skipped: list[UUID] = []
    names: dict[str, str] = {}
    for fid in unique_ids:
        row = by_id.get(fid)
        if row is None:
            skipped.append(fid)
            continue
        _, kickoff_at, status, home_score, away_score, fixture_name = row
        names[str(fid)] = str(fixture_name or fid)
        score_missing = home_score is None or away_score is None
        if matchday_integrity.is_awaiting_result(
            status, kickoff_at, moment, score_missing=score_missing
        ):
            eligible.append((fid, kickoff_at, status))
        else:
            skipped.append(fid)
    return eligible, skipped, names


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


def _repair_targets_by_fixture(
    repair_plan: Mapping[str, Any] | None,
) -> dict[str, tuple[str, str]]:
    """Map fixture_id -> (worker, disposition) for planned repairs/verifications."""
    targets: dict[str, tuple[str, str]] = {}
    if not isinstance(repair_plan, Mapping):
        return targets
    actions = repair_plan.get("actions")
    if not isinstance(actions, Sequence) or isinstance(actions, (str, bytes)):
        return targets
    for action in actions:
        if not isinstance(action, Mapping):
            continue
        worker = str(action.get("worker") or "")
        disp = (
            "WAITING_FOR_VERIFICATION"
            if worker == "VERIFY_RESULT_CONFLICT"
            else "WAITING_FOR_REPAIR"
        )
        for fid in action.get("fixture_ids") or ():
            targets.setdefault(str(fid), (worker, disp))
    return targets


_OUTCOME_DISPOSITIONS: tuple[tuple[str, str, str], ...] = (
    (
        "IDENTITY_UNRESOLVED",
        "AMBIGUOUS_MATCH",
        "Provider observation could not be uniquely matched",
    ),
    ("PROVIDER_RATE_LIMITED", "PROVIDER_RATE_LIMITED", "Provider rate-limited"),
    ("NOT_YET_PUBLISHED", "PROVIDER_HAS_NO_SCORE", "Provider has not published a score yet"),
    ("NOT_RETURNED", "NO_PROVIDER_RECORD", "No provider returned a record for this fixture"),
)


def _resolve_unresolved_disposition(
    identity_status: str,
    outcomes: set[str],
    repair_target: tuple[str, str] | None,
    *,
    providers_disabled: bool,
    outside_window: bool = False,
    has_active_mapping: bool | None = None,
) -> tuple[str, str]:
    if repair_target is not None:
        worker, disp = repair_target
        reason = (
            "Queued for conflict verification"
            if disp == "WAITING_FOR_VERIFICATION"
            else f"Queued for {worker}"
        )
        return disp, reason
    if identity_status != "VERIFIED":
        return "IDENTITY_UNRESOLVED", "Fixture identity is not verified"
    if outcomes & _CONFLICT:
        return "WAITING_FOR_VERIFICATION", "Conflicting provider results"
    if "PROVIDER_UNAVAILABLE" in outcomes:
        reason = (
            "Fixture is outside active providers' date window"
            if outside_window
            else "Provider unavailable"
        )
        return "PROVIDER_UNAVAILABLE", reason
    for key, disp, reason in _OUTCOME_DISPOSITIONS:
        if key in outcomes:
            return disp, reason
    if providers_disabled and not outcomes:
        return "PROVIDER_DISABLED", "Eligible score providers are disabled"
    if not outcomes and has_active_mapping is False:
        return (
            "NO_PROVIDER_RECORD",
            "No active score provider has a verified mapping for this fixture",
        )
    return "NO_PROVIDER_RECORD", "No eligible provider returned a final score"


def _classify_fixture_outcome(
    row: tuple[Any, ...],
    recovered: set[str],
    consensus_applied: set[str],
    verification_needed: set[str],
    repair_targets: dict[str, tuple[str, str]],
    *,
    providers_disabled: bool,
    fixture_names: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, object]]:
    fid, status, upcoming, incomplete, identity_status, outcomes_raw, by_provider = row[:7]
    row_name = str(row[7]) if len(row) > 7 and row[7] else ""
    outside_window = bool(row[8]) if len(row) > 8 else False
    has_active_mapping = bool(row[9]) if len(row) > 9 and row[9] is not None else None
    fixture_name = row_name or (fixture_names.get(fid, "") if fixture_names else "")
    outcomes = set(outcomes_raw or ())
    providers_checked = dict(by_provider) if isinstance(by_provider, Mapping) else {}
    is_consensus = fid in consensus_applied
    repair_target = repair_targets.get(fid)

    if status in {"POSTPONED", "CANCELLED", "ABANDONED", "SUSPENDED"}:
        disp, reason = "NOT_APPLICABLE", f"Fixture is {status.lower()}"
    elif upcoming or (not incomplete and status not in {"FINISHED", "AWARDED"}):
        disp, reason = "NOT_YET_PLAYED", "Match has not finished yet"
    elif is_consensus and fid in verification_needed:
        disp, reason = "CONSENSUS_APPLIED", "Majority consensus applied; awaiting verification"
    elif fid in recovered:
        disp, reason = "SCORE_UPDATED", "Score updated during refresh"
    elif not incomplete and status in {"FINISHED", "AWARDED"}:
        disp, reason = "ALREADY_CORRECT", "Final score already present"
    else:
        disp, reason = _resolve_unresolved_disposition(
            str(identity_status or ""),
            outcomes,
            repair_target,
            providers_disabled=providers_disabled,
            outside_window=outside_window,
            has_active_mapping=has_active_mapping,
        )

    entry: dict[str, object] = {
        "disposition": disp,
        "reason": reason,
        "consensus_applied": is_consensus,
        "providers_checked": providers_checked,
    }
    if fixture_name:
        entry["fixture_name"] = fixture_name
    if repair_target is not None:
        entry["repair_worker"] = repair_target[0]
    return fid, entry


def build_fixture_outcomes(
    connection: Connection[Any],
    window: tuple[datetime, datetime],
    providers: Mapping[str, object],
    recovered: set[str],
    *,
    consensus: Mapping[str, Any] | None = None,
    repair_plan: Mapping[str, Any] | None = None,
    competition_root: UUID | None = None,
    fixture_ids: Sequence[UUID] | None = None,
    fixture_names: Mapping[str, str] | None = None,
) -> dict[str, dict[str, object]]:
    """Build per-fixture coverage dispositions for served fixtures in scope."""
    scoped_ids = list(dict.fromkeys(fixture_ids)) if fixture_ids is not None else None
    rows = connection.execute(
        """WITH served AS (
            SELECT f.fixture_id, f.status, f.kickoff_at, f.identity_status,
                   ht.name || ' vs ' || at.name AS fixture_name,
                   EXISTS (SELECT 1 FROM football.product_result_recovery_candidates c
                           WHERE c.fixture_id = f.fixture_id
                             AND c.recovery_reason <> 'HISTORY_UNQUALIFIED') AS incomplete
            FROM football.product_fixtures f
            JOIN football.product_teams ht ON ht.team_id = f.home_team_id
            JOIN football.product_teams at ON at.team_id = f.away_team_id
            WHERE f.kickoff_at >= %(start)s AND f.kickoff_at < %(end)s
              AND (%(fixture_ids)s::uuid[] IS NULL OR f.fixture_id = ANY(%(fixture_ids)s::uuid[]))
              AND (%(competition_root)s::uuid IS NULL
                   OR football.product_competition_root(f.competition_id) = %(competition_root)s)
              AND NOT EXISTS (
                  SELECT 1 FROM football.fixture_identity_resolutions r
                  WHERE r.member_fixture_id = f.fixture_id AND r.active
                    AND r.representative_fixture_id <> f.fixture_id)
        )
        SELECT s.fixture_id::text, s.status, s.kickoff_at > statement_timestamp(),
               s.incomplete, s.identity_status,
               COALESCE(array_agg(DISTINCT st.outcome) FILTER (WHERE st.outcome IS NOT NULL), '{}'),
               COALESCE(
                   jsonb_object_agg(st.provider_code, st.outcome)
                       FILTER (WHERE st.provider_code IS NOT NULL),
                   '{}'::jsonb
               ),
               s.fixture_name,
               COALESCE(bool_or(st.detail LIKE '%%OUTSIDE_PROVIDER_DATE_WINDOW%%'), false),
               EXISTS (
                   SELECT 1 FROM football.match_provider_mappings m
                   JOIN football.providers p ON p.id = m.provider_id
                   WHERE m.match_id = s.fixture_id
                     AND m.valid_to IS NULL
                     AND m.mapping_confidence = 1
                     AND m.mapping_method IN ('deterministic', 'explicit_crosswalk', 'manual')
                     AND p.code = ANY(%(active_providers)s::text[])
               )
        FROM served s
        LEFT JOIN football.product_result_recovery_state st ON st.fixture_id = s.fixture_id
        GROUP BY s.fixture_id, s.status, s.kickoff_at,
                 s.incomplete, s.identity_status, s.fixture_name""",
        {
            "start": window[0],
            "end": window[1],
            "competition_root": competition_root,
            "fixture_ids": scoped_ids,
            "active_providers": list(providers.keys()),
        },
    ).fetchall()
    connection.commit()

    consensus_applied = set(str(x) for x in (consensus or {}).get("applied", ()) or ())
    verification_needed = set(
        str(x) for x in (consensus or {}).get("verification_needed", ()) or ()
    )
    repair_targets = _repair_targets_by_fixture(repair_plan)
    providers_disabled = len(providers) == 0

    outcomes: dict[str, dict[str, object]] = {}
    for row in rows:
        fid, entry = _classify_fixture_outcome(
            row,
            recovered,
            consensus_applied,
            verification_needed,
            repair_targets,
            providers_disabled=providers_disabled,
            fixture_names=fixture_names,
        )
        outcomes[fid] = entry
    return dict(sorted(outcomes.items()))


_FAILED_DISPOSITIONS = frozenset(
    {
        "PROVIDER_UNAVAILABLE",
        "PROVIDER_RATE_LIMITED",
        "PROVIDER_DISABLED",
        "VERIFICATION_FAILED",
        "REPAIR_DISPATCH_FAILED",
    }
)
_RESOLVED_DISPOSITIONS = frozenset({"SCORE_UPDATED", "ALREADY_CORRECT", "CONSENSUS_APPLIED"})
_NON_PROBLEM_DISPOSITIONS = _RESOLVED_DISPOSITIONS | frozenset({"NOT_YET_PLAYED", "NOT_APPLICABLE"})


def _problem_fixtures(
    fixture_outcomes: Mapping[str, Mapping[str, object]] | None,
    *,
    limit: int = 10,
) -> list[dict[str, str]]:
    if not fixture_outcomes:
        return []
    problems: list[dict[str, str]] = []
    for fid, item in sorted(fixture_outcomes.items()):
        disp = str(item.get("disposition") or "")
        if not disp or disp in _NON_PROBLEM_DISPOSITIONS:
            continue
        problems.append(
            {
                "fixture_id": fid,
                "fixture_name": str(item.get("fixture_name") or fid),
                "disposition": disp,
                "reason": str(item.get("reason") or ""),
            }
        )
        if len(problems) >= limit:
            break
    return problems


def empty_refresh_summary(
    window: tuple[datetime, datetime],
    *,
    requested_count: int,
    skipped_count: int,
    competition_root: UUID | None = None,
) -> dict[str, object]:
    """Completed summary when 0 submitted fixtures remain eligible after revalidation."""
    summary: dict[str, object] = {
        "status": "COMPLETED",
        "scope": "SCORE_REFRESH",
        "window_start": window[0].isoformat(),
        "window_end": window[1].isoformat(),
        "recovered": 0,
        "recovered_fixtures": [],
        "matchday": {},
        "fixture_states": {},
        "fixture_outcomes": {},
        "problem_fixtures": [],
        "execution_status": "SUCCEEDED",
        "coverage_status": "COMPLETE",
        "providers": {},
        "provider_errors": {},
        "awaiting_results_examined": 0,
        "db_recovered": 0,
        "statuses_corrected": 0,
        "fixtures_in_scope": 0,
        "requested_fixtures": requested_count,
        "result": {
            "outcome": "COMPLETE",
            "execution_status": "SUCCEEDED",
            "coverage_status": "COMPLETE",
            "selected": 0,
            "resolved": 0,
            "refreshed": 0,
            "no_new_score": 0,
            "unresolved": 0,
            "failed": 0,
            "unresolved_associations": 0,
            "consensus_applied": 0,
            "waiting_for_verification": 0,
            "waiting_for_repair": 0,
            "skipped": skipped_count,
            "temporarily_unavailable": 0,
            "providers_total": 0,
            "providers_failed": 0,
        },
    }
    if competition_root is not None:
        summary["competition_id"] = str(competition_root)
    return summary


def refresh_summary(
    connection: Connection[Any],
    window: tuple[datetime, datetime],
    providers: Mapping[str, object],
    errors: Mapping[str, str],
    prepass: Mapping[str, Any] | None = None,
    *,
    competition_root: UUID | None = None,
    consensus: Mapping[str, Any] | None = None,
    repair_plan: Mapping[str, Any] | None = None,
    fixture_ids: Sequence[UUID] | None = None,
    requested_count: int | None = None,
    skipped_count: int | None = None,
    fixture_names: Mapping[str, str] | None = None,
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
    if consensus:
        recovered |= {str(fid) for fid in consensus.get("applied", ()) or ()}
    matchday = matchday_summary(
        connection, window, competition_root=competition_root, fixture_ids=fixture_ids
    )
    fixture_outcomes = build_fixture_outcomes(
        connection,
        window,
        providers,
        recovered,
        consensus=consensus,
        repair_plan=repair_plan,
        competition_root=competition_root,
        fixture_ids=fixture_ids,
        fixture_names=fixture_names,
    )
    selected_count = len(fixture_ids) if fixture_ids is not None else len(fixture_outcomes)
    result_block = refresh_result(
        cast(Mapping[str, int], matchday["counts"]),
        len(recovered),
        providers,
        errors,
        fixture_outcomes=fixture_outcomes,
        selected_count=selected_count,
        skipped_count=skipped_count,
    )
    problems = _problem_fixtures(fixture_outcomes)
    summary: dict[str, object] = {
        "status": "COMPLETED",
        "scope": "SCORE_REFRESH",
        "window_start": window[0].isoformat(),
        "window_end": window[1].isoformat(),
        "recovered": len(recovered),
        "recovered_fixtures": sorted(recovered),
        "matchday": matchday["counts"],
        "fixture_states": matchday["fixtures"],
        "fixture_outcomes": fixture_outcomes,
        "problem_fixtures": problems,
        "execution_status": result_block["execution_status"],
        "coverage_status": result_block["coverage_status"],
        "providers": {name: _provider_brief(result) for name, result in providers.items()},
        "provider_errors": dict(errors),
    }
    if requested_count is not None:
        summary["requested_fixtures"] = requested_count
    if competition_root is not None:
        summary["competition_id"] = str(competition_root)
    if prepass is not None:
        summary.update(
            awaiting_results_examined=prepass["awaiting_results_examined"],
            db_recovered=prepass["db_recovered"],
            statuses_corrected=prepass["statuses_corrected"],
        )
    summary["result"] = result_block
    return summary


# Provider failure reasons that mean a row could not be tied to one existing fixture.
_ASSOCIATION_REASONS = ("WRITE_SCOPE_REFUSED", "IDENTITY_CONFLICT", "PROVIDER_ENTITIES_UNTRUSTED")


def _outcome_counts(
    fixture_outcomes: Mapping[str, Mapping[str, object]] | None,
) -> tuple[int, int, int]:
    consensus_count = 0
    waiting_verification = 0
    waiting_repair = 0
    if not fixture_outcomes:
        return consensus_count, waiting_verification, waiting_repair
    for item in fixture_outcomes.values():
        disp = item.get("disposition")
        if item.get("consensus_applied"):
            consensus_count += 1
        if disp in {"CONSENSUS_APPLIED", "WAITING_FOR_VERIFICATION"}:
            waiting_verification += 1
        elif disp == "WAITING_FOR_REPAIR":
            waiting_repair += 1
    return consensus_count, waiting_verification, waiting_repair


def refresh_result(
    counts: Mapping[str, int],
    refreshed: int,
    providers: Mapping[str, object],
    errors: Mapping[str, str],
    *,
    fixture_outcomes: Mapping[str, Mapping[str, object]] | None = None,
    selected_count: int | None = None,
    skipped_count: int | None = None,
) -> dict[str, object]:
    """The reader-facing outcome: safe counts only, never provider diagnostics.

    Separates ``execution_status`` (whether provider steps ran cleanly) from
    ``coverage_status`` (whether every eligible fixture has a verified score).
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
    unresolved = int(counts.get("UNRESOLVED", 0)) + int(counts.get("CONFLICTING", 0))
    if total and len(failed) == total and not refreshed:
        outcome = "FAILED"
        execution_status = "FAILED"
    elif failed or unavailable:
        outcome = "PARTIAL"
        execution_status = "PARTIAL"
    else:
        outcome = "COMPLETE"
        execution_status = "SUCCEEDED"

    consensus_count, waiting_verification, waiting_repair = _outcome_counts(fixture_outcomes)
    failed_fixtures = sum(
        1
        for item in (fixture_outcomes or {}).values()
        if str(item.get("disposition") or "") in _FAILED_DISPOSITIONS
    )
    skipped_total = (skipped_count or 0) + sum(
        int(counts.get(k, 0)) for k in ("UPCOMING", "IN_PROGRESS", "NOT_PLAYED")
    )

    if execution_status == "FAILED":
        coverage_status = "BLOCKED"
    elif (
        unresolved == 0
        and unavailable == 0
        and association == 0
        and waiting_verification == 0
        and waiting_repair == 0
    ):
        coverage_status = "COMPLETE"
    else:
        coverage_status = "INCOMPLETE"

    return {
        "outcome": outcome,
        "execution_status": execution_status,
        "coverage_status": coverage_status,
        "selected": selected_count if selected_count is not None else sum(counts.values()),
        "resolved": refreshed,
        "refreshed": refreshed,
        "no_new_score": max(0, verified - refreshed),
        "unresolved": unresolved,
        "failed": failed_fixtures,
        "unresolved_associations": association,
        "consensus_applied": consensus_count,
        "waiting_for_verification": waiting_verification,
        "waiting_for_repair": waiting_repair,
        "skipped": skipped_total,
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
