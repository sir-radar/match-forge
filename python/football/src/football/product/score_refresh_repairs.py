"""Read-only issue classification and non-blocking repair plan for Score Refresh."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.fixture_same_day import SERVED

_ISSUE_LABELS: dict[str, str] = {
    "DUPLICATE_FIXTURE": "Duplicate fixture",
    "KICKOFF_DRIFT": "Kickoff discrepancy",
    "PROVISIONAL_IDENTITY": "Identity resolution",
    "MISSING_PROVIDER_MAPPING": "Missing provider mapping",
    "OBSERVATION_LINKAGE": "Observation linkage",
    "RESULT_CONFLICT": "Conflicting final score",
}

_UNRESOLVED_FIXTURES_SQL = f"""
SELECT f.fixture_id::text,
       f.identity_status,
       ht.name || ' vs ' || at.name AS fixture_name,
       c.name AS competition_name,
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
JOIN football.product_teams ht ON ht.team_id = f.home_team_id
JOIN football.product_teams at ON at.team_id = f.away_team_id
JOIN football.product_competitions c ON c.competition_id = f.competition_id
WHERE f.kickoff_at >= %(start)s AND f.kickoff_at < %(end)s
  AND f.kickoff_at <= statement_timestamp()
  AND f.status NOT IN ('POSTPONED', 'CANCELLED', 'ABANDONED', 'SUSPENDED')
  AND NOT (f.status IN ('LIVE', 'HALF_TIME')
           AND f.kickoff_at >= statement_timestamp() - interval '4 hours')
  AND (%(fixture_ids)s::uuid[] IS NULL OR f.fixture_id = ANY(%(fixture_ids)s::uuid[]))
  AND (%(competition_root)s::uuid IS NULL
       OR football.product_competition_root(f.competition_id) = %(competition_root)s)
  AND {SERVED.format(f="f")}
  AND EXISTS (
      SELECT 1 FROM football.product_result_recovery_candidates c
      WHERE c.fixture_id = f.fixture_id AND c.recovery_reason <> 'HISTORY_UNQUALIFIED'
  )
"""

_FIXTURE_LABELS_SQL = """
SELECT f.fixture_id::text,
       ht.name || ' vs ' || at.name AS fixture_name,
       c.name AS competition_name
FROM football.product_fixtures f
JOIN football.product_teams ht ON ht.team_id = f.home_team_id
JOIN football.product_teams at ON at.team_id = f.away_team_id
JOIN football.product_competitions c ON c.competition_id = f.competition_id
WHERE f.fixture_id = ANY(%s::uuid[])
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
    fixture_labels: Mapping[str, tuple[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Map detected issue classes to deduplicated, lane-aware background repair actions."""
    actions: list[dict[str, Any]] = []
    manual_review: list[dict[str, Any]] = []
    labels = fixture_labels or {}

    if "DUPLICATE_FIXTURE" in issues:
        issue_types = ["DUPLICATE_FIXTURE"]
        fids = list(issues["DUPLICATE_FIXTURE"])
        if "KICKOFF_DRIFT" in issues:
            issue_types.append("KICKOFF_DRIFT")
            fids.extend(issues["KICKOFF_DRIFT"])
        actions.append(
            _action(
                "RESOLVE_DUPLICATES",
                issue_types,
                fids,
                matchday,
                timezone,
                competition_id,
                labels=labels,
                primary_issue="DUPLICATE_FIXTURE",
            )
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
                labels=labels,
                primary_issue="KICKOFF_DRIFT",
            )
        )

    coverage_types = [
        kind
        for kind in ("PROVISIONAL_IDENTITY", "OBSERVATION_LINKAGE")
        if kind in issues
    ]
    if coverage_types:
        fids = [fid for kind in coverage_types for fid in issues[kind]]
        primary = coverage_types[0]
        if "MISSING_PROVIDER_MAPPING" in issues:
            coverage_types.append("MISSING_PROVIDER_MAPPING")
            fids.extend(issues["MISSING_PROVIDER_MAPPING"])
        actions.append(
            _action(
                "COVERAGE_GAP_REPAIR",
                coverage_types,
                fids,
                matchday,
                timezone,
                competition_id,
                labels=labels,
                primary_issue=primary,
            )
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
                labels=labels,
                primary_issue="MISSING_PROVIDER_MAPPING",
            )
        )

    conflict_fids = sorted(set(issues.get("RESULT_CONFLICT", ())) | set(verification_fids))
    for fid in conflict_fids[:5]:
        fname, cname = labels.get(fid, (fid, ""))
        actions.append(
            {
                "worker": "VERIFY_RESULT_CONFLICT",
                "issue_types": ["RESULT_CONFLICT"],
                "fixture_id": fid,
                "fixture_ids": [fid],
                "fixture_count": 1,
                "affected_fixtures": [
                    {
                        "fixture_id": fid,
                        "fixture_name": fname,
                        "competition_name": cname,
                        "issue_type": "RESULT_CONFLICT",
                        "issue_label": _ISSUE_LABELS["RESULT_CONFLICT"],
                    }
                ],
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
    *,
    labels: Mapping[str, tuple[str, str]] | None = None,
    primary_issue: str = "",
) -> dict[str, Any]:
    unique_fids = sorted(set(fixture_ids))
    issue_code = primary_issue or (issue_types[0] if issue_types else "")
    issue_label = _ISSUE_LABELS.get(issue_code, issue_code)
    label_map = labels or {}
    affected = [
        {
            "fixture_id": fid,
            "fixture_name": label_map.get(fid, (fid, ""))[0],
            "competition_name": label_map.get(fid, (fid, ""))[1],
            "issue_type": issue_code,
            "issue_label": issue_label,
        }
        for fid in unique_fids
    ]
    return {
        "worker": worker,
        "issue_types": issue_types,
        "fixture_ids": unique_fids[:100],
        "fixture_count": len(unique_fids),
        "affected_fixtures": affected,
        "matchday": matchday,
        "timezone": timezone,
        **({"competition_id": competition_id} if competition_id else {}),
    }


def _load_fixture_labels(
    connection: Connection[Any],
    fixture_ids: Sequence[str],
    labels: dict[str, tuple[str, str]],
) -> None:
    missing = [fid for fid in fixture_ids if fid not in labels]
    if not missing:
        return
    for fid, fname, cname in connection.execute(
        _FIXTURE_LABELS_SQL, ([UUID(fid) for fid in missing],)
    ).fetchall():
        labels[str(fid)] = (str(fname or fid), str(cname or ""))
    connection.commit()


def build_repair_plan(
    connection: Connection[Any],
    window: tuple[datetime, datetime],
    providers_results: Mapping[str, object],
    *,
    matchday: date,
    timezone: str,
    competition_root: UUID | None = None,
    consensus: Mapping[str, object] | None = None,
    fixture_ids: Sequence[UUID] | None = None,
) -> dict[str, Any]:
    """Classify unresolved Score Refresh issues and plan non-blocking background repairs."""
    scoped_ids = list(dict.fromkeys(fixture_ids)) if fixture_ids is not None else None
    params = {
        "start": window[0],
        "end": window[1],
        "competition_root": competition_root,
        "fixture_ids": scoped_ids,
    }
    rows = connection.execute(_UNRESOLVED_FIXTURES_SQL, params).fetchall()
    unlinked_row = connection.execute(_UNLINKED_OBS_SQL, params).fetchone()
    connection.commit()

    unlinked_count = int(unlinked_row[0]) if unlinked_row else 0
    has_dup_sig, has_kickoff_sig, has_untrusted_sig, missing_fids = _collect_provider_signals(
        providers_results
    )

    issues: dict[str, list[str]] = defaultdict(list)
    fixture_labels: dict[str, tuple[str, str]] = {}
    for row in rows:
        fid, identity_status = str(row[0]), str(row[1])
        if len(row) >= 8:
            fname, cname, has_twin, has_drift, has_conflict, has_id_unres = row[2:8]
            fixture_labels[fid] = (str(fname or fid), str(cname or ""))
        else:
            has_twin, has_drift, has_conflict, has_id_unres = row[2:6]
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
    _load_fixture_labels(connection, [*missing_fids, *verification_fids], fixture_labels)

    comp_str = str(competition_root) if competition_root is not None else None
    actions, manual_review = _route_issues(
        issues,
        matchday=matchday.isoformat(),
        timezone=timezone,
        competition_id=comp_str,
        verification_fids=verification_fids,
        fixture_labels=fixture_labels,
    )
    return {
        "actions": actions,
        "manual_review": manual_review,
        "unlinked_observations": unlinked_count,
    }
