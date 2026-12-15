"""Read-only issue classification and non-blocking repair plan for Score Refresh."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.fixture_same_day import SERVED

_UNRESOLVED_FIXTURES_SQL = f"""
SELECT f.fixture_id::text,
       f.identity_status,
       EXISTS (
           SELECT 1 FROM football.product_fixtures t
           WHERE t.fixture_id <> f.fixture_id
             AND ((t.home_team_id = f.home_team_id AND t.away_team_id = f.away_team_id)
                  OR (t.home_team_id = f.away_team_id AND t.away_team_id = f.home_team_id))
             AND abs(extract(epoch FROM t.kickoff_at - f.kickoff_at)) <= 7200
             AND {SERVED.format(f="t")}
       ) AS has_twin,
       EXISTS (
           SELECT 1
           FROM football.match_provider_mappings mp
           JOIN football.providers p ON p.id = mp.provider_id
           JOIN football.product_provider_fixture_observations o
             ON o.provider_code = p.code AND o.provider_match_id = mp.provider_match_id
           WHERE mp.match_id = f.fixture_id AND mp.valid_to IS NULL
             AND o.kickoff_at IS NOT NULL
             AND abs(extract(epoch FROM o.kickoff_at - f.kickoff_at)) > 1800
       ) AS has_kickoff_drift,
       EXISTS (
           SELECT 1 FROM football.product_result_recovery_state st
           WHERE st.fixture_id = f.fixture_id AND st.outcome = 'RESULT_CONFLICT'
       ) AS has_result_conflict,
       EXISTS (
           SELECT 1 FROM football.product_result_recovery_state st
           WHERE st.fixture_id = f.fixture_id AND st.outcome = 'IDENTITY_UNRESOLVED'
       ) AS has_identity_unresolved
FROM football.product_fixtures f
WHERE f.kickoff_at >= %(start)s AND f.kickoff_at < %(end)s
  AND f.kickoff_at <= statement_timestamp()
  AND f.status NOT IN ('POSTPONED', 'CANCELLED', 'ABANDONED', 'SUSPENDED')
  AND NOT (f.status IN ('LIVE', 'HALF_TIME')
           AND f.kickoff_at >= statement_timestamp() - interval '4 hours')
  AND (%(competition_root)s::uuid IS NULL
       OR football.product_competition_root(f.competition_id) = %(competition_root)s)
  AND {SERVED.format(f="f")}
  AND EXISTS (
      SELECT 1 FROM football.product_result_recovery_candidates c
      WHERE c.fixture_id = f.fixture_id AND c.recovery_reason <> 'HISTORY_UNQUALIFIED'
  )
"""

_UNLINKED_OBS_SQL = """
SELECT count(*)
FROM football.product_provider_fixture_observations o
WHERE o.kickoff_at >= %(start)s AND o.kickoff_at < %(end)s
  AND o.kickoff_at <= statement_timestamp()
  AND o.canonical_fixture_id IS NULL
  AND o.canonical_status IN ('FINISHED', 'POSTPONED', 'CANCELLED', 'ABANDONED')
"""


def _collect_provider_signals(
    providers_results: Mapping[str, object],
) -> tuple[bool, bool, bool, list[str]]:
    """Extract aggregate failure/missing-mapping signals from provider step results."""
    flags = {"conflict": False, "kickoff": False, "untrusted": False}
    missing_mapping_fids: set[str] = set()
    for result in providers_results.values():
        if not isinstance(result, Mapping):
            continue
        _scan_outcomes(result.get("outcomes"), flags)
        _scan_failure_reasons(result.get("failure_reasons"), flags)
        detected = result.get("missing_mappings_detected")
        if isinstance(detected, list):
            missing_mapping_fids.update(
                str(entry["fixture_id"])
                for entry in detected
                if isinstance(entry, Mapping) and entry.get("fixture_id")
            )
    return flags["conflict"], flags["kickoff"], flags["untrusted"], sorted(missing_mapping_fids)


def _scan_outcomes(raw: object, flags: dict[str, bool]) -> None:
    if not isinstance(raw, Mapping):
        return
    if raw.get("RESULT_CONFLICT"):
        flags["conflict"] = True
    if raw.get("IDENTITY_UNRESOLVED"):
        flags["untrusted"] = True


def _scan_failure_reasons(raw: object, flags: dict[str, bool]) -> None:
    if not isinstance(raw, Mapping):
        return
    for key in raw:
        text = str(key)
        if text.startswith("IDENTITY_CONFLICT"):
            flags["conflict"] = True
        elif text.startswith("PROVIDER_KICKOFF_MOVED"):
            flags["kickoff"] = True
        elif text.startswith("PROVIDER_ENTITIES_UNTRUSTED"):
            flags["untrusted"] = True


def _route_issues(
    issues: Mapping[str, list[str]],
    *,
    matchday: str,
    timezone: str,
    competition_id: str | None,
    verification_fids: Sequence[str] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Map detected issue classes to deduplicated, lane-aware background repair actions."""
    actions: list[dict[str, Any]] = []
    manual_review: list[dict[str, Any]] = []

    if "DUPLICATE_FIXTURE" in issues:
        issue_types = ["DUPLICATE_FIXTURE"]
        fids = list(issues["DUPLICATE_FIXTURE"])
        if "KICKOFF_DRIFT" in issues:
            issue_types.append("KICKOFF_DRIFT")
            fids.extend(issues["KICKOFF_DRIFT"])
        actions.append(
            _action("RESOLVE_DUPLICATES", issue_types, fids, matchday, timezone, competition_id)
        )
    elif "KICKOFF_DRIFT" in issues:
        actions.append(
            _action(
                "CORRECT_FIXTURE_DATES",
                ["KICKOFF_DRIFT"],
                issues["KICKOFF_DRIFT"],
                matchday,
                timezone,
                competition_id,
            )
        )

    coverage_types = [
        kind
        for kind in ("PROVISIONAL_IDENTITY", "OBSERVATION_LINKAGE")
        if kind in issues
    ]
    if coverage_types:
        fids = [fid for kind in coverage_types for fid in issues[kind]]
        if "MISSING_PROVIDER_MAPPING" in issues:
            coverage_types.append("MISSING_PROVIDER_MAPPING")
            fids.extend(issues["MISSING_PROVIDER_MAPPING"])
        actions.append(
            _action("COVERAGE_GAP_REPAIR", coverage_types, fids, matchday, timezone, competition_id)
        )
    elif "MISSING_PROVIDER_MAPPING" in issues:
        actions.append(
            _action(
                "RETRY_RECOVERABLE_MAPPINGS",
                ["MISSING_PROVIDER_MAPPING"],
                issues["MISSING_PROVIDER_MAPPING"],
                matchday,
                timezone,
                competition_id,
            )
        )

    conflict_fids = sorted(set(issues.get("RESULT_CONFLICT", ())) | set(verification_fids))
    for fid in conflict_fids[:5]:
        actions.append(
            {
                "worker": "VERIFY_RESULT_CONFLICT",
                "issue_types": ["RESULT_CONFLICT"],
                "fixture_id": fid,
                "fixture_ids": [fid],
                "fixture_count": 1,
                "matchday": matchday,
                "timezone": timezone,
                **({"competition_id": competition_id} if competition_id else {}),
            }
        )
    if len(conflict_fids) > 5:
        manual_review.append(
            {
                "issue_type": "RESULT_CONFLICT",
                "route": "RESOLUTION_CENTER_REVIEW",
                "fixture_ids": conflict_fids[5:],
                "reason": "Remaining conflicting final scores queued for Resolution Center review",
            }
        )
    return actions, manual_review


def _action(
    worker: str,
    issue_types: list[str],
    fixture_ids: list[str],
    matchday: str,
    timezone: str,
    competition_id: str | None,
) -> dict[str, Any]:
    unique_fids = sorted(set(fixture_ids))
    return {
        "worker": worker,
        "issue_types": issue_types,
        "fixture_ids": unique_fids[:100],
        "fixture_count": len(unique_fids),
        "matchday": matchday,
        "timezone": timezone,
        **({"competition_id": competition_id} if competition_id else {}),
    }


def build_repair_plan(
    connection: Connection[Any],
    window: tuple[datetime, datetime],
    providers_results: Mapping[str, object],
    *,
    matchday: date,
    timezone: str,
    competition_root: UUID | None = None,
    consensus: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """Classify unresolved Score Refresh issues and plan non-blocking background repairs."""
    params = {"start": window[0], "end": window[1], "competition_root": competition_root}
    rows = connection.execute(_UNRESOLVED_FIXTURES_SQL, params).fetchall()
    unlinked_row = connection.execute(_UNLINKED_OBS_SQL, params).fetchone()
    connection.commit()

    unlinked_count = int(unlinked_row[0]) if unlinked_row else 0
    has_dup_sig, has_kickoff_sig, has_untrusted_sig, missing_fids = _collect_provider_signals(
        providers_results
    )

    issues: dict[str, list[str]] = defaultdict(list)
    for fid, identity_status, has_twin, has_drift, has_conflict, has_id_unres in rows:
        if has_twin or has_dup_sig:
            issues["DUPLICATE_FIXTURE"].append(fid)
        if has_drift or has_kickoff_sig:
            issues["KICKOFF_DRIFT"].append(fid)
        if identity_status != "VERIFIED":
            issues["PROVISIONAL_IDENTITY"].append(fid)
        if has_id_unres or has_untrusted_sig:
            issues["OBSERVATION_LINKAGE"].append(fid)
        if has_conflict:
            issues["RESULT_CONFLICT"].append(fid)

    if missing_fids:
        issues["MISSING_PROVIDER_MAPPING"].extend(missing_fids)
    if unlinked_count > 0 and "OBSERVATION_LINKAGE" not in issues:
        issues["OBSERVATION_LINKAGE"] = []

    raw_verify = consensus.get("verification_needed") if isinstance(consensus, Mapping) else None
    verification_fids = (
        [str(fid) for fid in raw_verify] if isinstance(raw_verify, list) else []
    )
    comp_str = str(competition_root) if competition_root is not None else None
    actions, manual_review = _route_issues(
        issues,
        matchday=matchday.isoformat(),
        timezone=timezone,
        competition_id=comp_str,
        verification_fids=verification_fids,
    )
    return {
        "actions": actions,
        "manual_review": manual_review,
        "unlinked_observations": unlinked_count,
    }
