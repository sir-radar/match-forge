"""Plan and replay the open external fixture cases through their existing writers."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime
from functools import cache
from typing import Any
from uuid import UUID

from psycopg import Connection, Cursor
from psycopg.rows import dict_row

from football.product.domain import sha256_json
from football.product.external_prediction_association import (
    accepted_fixture_agrees,
    contextual_refresh_hold,
    load_candidates,
    load_countries,
    source_facts,
)
from football.product.external_prediction_matching import CandidateFixture, decide, search_window
from football.product.external_prediction_recovery import (
    reconcile_pending_prediction,
    retained_r2bet_binding,
)
from football.product.external_predictions import canonical_native_mapping, verified_native_mappings
from football.product.fixture_matchday_duplicates import resolve_fixtures
from football.product.fixture_same_day import RESOLUTION_VERSION as SAME_DAY_RESOLUTION_VERSION
from football.product.fixture_same_event import (
    AUTO_ELIGIBLE,
    RESOLUTION_VERSION,
    classify_clusters,
    clusters,
    member_records,
    same_event_edges,
)
from football.product.matchday_integrity import ORPHAN_RESOLUTION_VERSION
from football.product.resolution_dispositions import (
    dispositions_ready,
    locked_case_disposition,
    with_dispositions,
)
from football.product.resolution_external import EXTERNAL_CASES

_CASE_PARAMS = {"provider": "", "status": "", "kind": "", "q": "", "closed": False}
_OPEN_CASES = (
    EXTERNAL_CASES
    + """SELECT ep.prediction_id FROM filtered
         JOIN football.external_predictions ep
           ON filtered.case_key='external_prediction:'||ep.prediction_id
         WHERE ep.collected_at<=%(cutoff)s ORDER BY ep.prediction_date,ep.prediction_id"""
)


def open_cases(connection: Connection[Any], cutoff: datetime) -> list[UUID]:
    """Same population as Resolution Center, frozen before an operating replay."""
    return [
        row[0]
        for row in connection.execute(
            with_dispositions(connection, _OPEN_CASES), {**_CASE_PARAMS, "cutoff": cutoff}
        )
    ]


def lock_replay_cases(connection: Connection[Any], predictions: Sequence[UUID]) -> dict[str, str]:
    """Return terminal dispositions and hold case locks for the batch connection's lifetime."""
    return {
        str(prediction): disposition
        for prediction in sorted(predictions)
        if (
            disposition := locked_case_disposition(
                connection, f"external_prediction:{prediction}", session_lock=True
            )
        )
    }


def replay_terminal_dispositions(
    connection: Connection[Any], predictions: Sequence[UUID]
) -> dict[str, str]:
    """Read terminal decisions for the frozen cohort in the replay's read snapshot."""
    if not predictions or not dispositions_ready(connection):
        return {}
    return dict(
        connection.execute(
            """SELECT split_part(case_key, ':', 2), disposition
               FROM football.resolution_terminal_cases WHERE case_key=ANY(%s::text[])""",
            ([f"external_prediction:{prediction}" for prediction in predictions],),
        ).fetchall()
    )


def inventory(connection: Connection[Any], predictions: Sequence[UUID]) -> dict[str, Any]:
    """Capture dispositions and immutable row digests for the selected cases."""
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """SELECT ep.prediction_id,ep.source_code,ep.competition_text,
                      context.basis,context.classification,context.reason,
                      context.evidence->>'date_relation' AS date_relation,
                      context.evidence_sha256 AS context_digest,
                      ep.effective_match_status,ep.effective_fixture_id,
                      work.generation,work.completed_generation,
                      coalesce(work.generation>work.completed_generation,false) AS queued,
                      accepted.result_revision_id,
                      encode(sha256(convert_to(to_jsonb(retained)::text,'UTF8')),'hex')
                          AS prediction_digest,
                      encode(sha256(convert_to(to_jsonb(accepted)::text,'UTF8')),'hex')
                          AS settlement_digest
               FROM football.external_prediction_effective ep
               JOIN football.external_predictions retained USING (prediction_id)
               LEFT JOIN football.external_prediction_context_current context USING (prediction_id)
               LEFT JOIN football.external_prediction_refresh_work work USING (prediction_id)
               LEFT JOIN football.external_prediction_accepted_results accepted
                   USING (prediction_id)
               WHERE ep.prediction_id=ANY(%s::uuid[])
               ORDER BY ep.prediction_date,ep.prediction_id""",
            (list(predictions),),
        ).fetchall()
    records = [
        {key: str(v) if isinstance(v, UUID) else v for key, v in row.items()} for row in rows
    ]
    return {"cases": records, "counts": count_cases(records)}


def pending_work(
    connection: Connection[Any], cutoff: datetime, predictions: Sequence[UUID]
) -> tuple[list[str], list[dict[str, Any]]]:
    """Observe coalesced days and unsettled generations that can affect this cohort."""
    days = connection.execute(
        """SELECT kickoff_day::text FROM football.external_context_pending_days pending
           WHERE EXISTS (
               SELECT 1 FROM football.external_predictions ep
               WHERE ep.collected_at<=%s AND ep.prediction_date
                 BETWEEN pending.kickoff_day-2 AND pending.kickoff_day+2
           )
           ORDER BY kickoff_day""",
        (cutoff,),
    ).fetchall()
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """SELECT work.prediction_id::text,work.generation,work.completed_generation
               FROM football.external_prediction_refresh_work work
               JOIN football.external_prediction_effective ep USING (prediction_id)
               LEFT JOIN football.external_prediction_context_current context USING (prediction_id)
               WHERE work.generation>work.completed_generation AND ep.collected_at<=%s
                 AND (ep.prediction_id=ANY(%s::uuid[]) OR context.prediction_id IS NULL
                      OR context.classification IN ('UNMATCHED','NEEDS_REVIEW')
                      OR (context.basis='POLICY' AND context.classification='CONTEXTUAL_MATCH'))
               ORDER BY work.prediction_id""",
            (cutoff, list(predictions)),
        ).fetchall()
    return [day[0] for day in days], rows


def count_cases(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    counts = Counter(
        (row["source_code"], row["competition_text"], _case_outcome(row)) for row in records
    )
    return [
        {"source": source, "competition": competition, "reason": reason, "count": count}
        for (source, competition, reason), count in sorted(counts.items())
    ]


def dispositions(
    before: dict[str, Any], after: dict[str, Any], remaining: Sequence[UUID]
) -> list[dict[str, Any]]:
    """Compare the original cohort and separately recorded new cases by stored cause."""
    current = {row["prediction_id"]: row for row in after["cases"]}
    unresolved = {str(pick) for pick in remaining}
    terminal = after.get("terminal_dispositions", {})
    totals = Counter(
        (
            row["source_code"],
            row["competition_text"],
            _case_outcome(row),
            terminal.get(row["prediction_id"])
            or _disposition(row, current[row["prediction_id"]], unresolved),
        )
        for row in before["cases"]
    )
    return [
        {
            "source": source,
            "competition": competition,
            "reason": reason,
            "disposition": outcome,
            "count": count,
        }
        for (source, competition, reason, outcome), count in sorted(totals.items())
    ]


def _disposition(before: dict[str, Any], after: dict[str, Any], remaining: set[str]) -> str:
    if after["prediction_id"] in remaining:
        return "REMAINING"
    if after["effective_fixture_id"] and (
        (
            before["effective_fixture_id"]
            and before["effective_fixture_id"] != after["effective_fixture_id"]
        )
        or after["date_relation"] == "RESCHEDULED"
    ):
        return "MOVED"
    return "RESOLVED"


def _case_outcome(row: dict[str, Any]) -> str:
    if row["reason"] == "SOURCE_EVIDENCE_CONFLICT":
        return "SOURCE_EVIDENCE_CONFLICT"
    if row["effective_match_status"] == "MATCHED":
        return "VERIFIED_PROVIDER_MAPPING"
    if row["effective_match_status"] == "CONTEXTUAL":
        return "CONTEXTUAL_MATCH"
    return str(row["reason"] or "NOT_EVALUATED")


def verify_preservation(connection: Connection[Any], before: dict[str, Any]) -> None:
    """Verify the retained predictions and every before-census accepted revision by ID."""
    cases = before["cases"]
    predictions = [UUID(case["prediction_id"]) for case in cases]
    settlements = [UUID(case["result_revision_id"]) for case in cases if case["result_revision_id"]]
    current_predictions = dict(
        connection.execute(
            """SELECT prediction_id::text,
                      encode(sha256(convert_to(to_jsonb(ep)::text,'UTF8')),'hex')
               FROM football.external_predictions ep WHERE prediction_id=ANY(%s::uuid[])""",
            (predictions,),
        ).fetchall()
    )
    current_settlements = dict(
        connection.execute(
            """SELECT result_revision_id::text,
                      encode(sha256(convert_to(to_jsonb(r)::text,'UTF8')),'hex')
               FROM football.external_prediction_result_revisions r
               WHERE result_revision_id=ANY(%s::uuid[])""",
            (settlements,),
        ).fetchall()
    )
    for case in cases:
        if current_predictions.get(case["prediction_id"]) != case["prediction_digest"]:
            raise ValueError(f"Retained prediction changed: {case['prediction_id']}")
        key = case["result_revision_id"]
        if key and current_settlements.get(key) != case["settlement_digest"]:
            raise ValueError(f"Accepted settlement revision changed: {key}")


def plan(connection: Connection[Any], predictions: Sequence[UUID]) -> dict[str, Any]:
    """Dry-run the production policies, with exact fixtures apportioned to each case."""
    with connection.cursor(row_factory=dict_row) as cursor:
        countries = load_countries(cursor)

        @cache
        def catalogue(prediction_date: date) -> list[CandidateFixture]:
            return load_candidates(cursor, *search_window(prediction_date))

        cases = [
            _plan_case(connection, cursor, prediction, countries, catalogue)
            for prediction in predictions
        ]
    fixtures = {UUID(value) for case in cases for value in case["duplicate_candidates"]}
    groups = (
        [
            group
            for group in clusters(same_event_edges(connection, fixture_ids=sorted(fixtures)))
            if fixtures.intersection(group)
        ]
        if fixtures
        else []
    )
    duplicates = [
        decision | {"members": member_records(members)}
        for decision, members in classify_clusters(connection, groups)
    ]
    result = {"cases": cases, "duplicates": duplicates}
    return {**result, "evidence_sha256": sha256_json(result)}


def reconciliation_findings(
    previews: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    cases = [case for preview in previews for case in preview["cases"]]
    clusters = {
        tuple(cluster["fixtures"]): cluster
        for preview in previews
        for cluster in preview["duplicates"]
    }
    duplicates = [clusters[key] for key in sorted(clusters)]
    actionable = [
        {key: case[key] for key in ("prediction_id", "reason", "target")}
        for case in cases
        if case["action_required"]
    ]
    actionable.extend(
        {
            "fixtures": cluster["fixtures"],
            "representative_fixture_id": cluster["representative_fixture_id"],
        }
        for cluster in duplicates
        if cluster["classification"] == AUTO_ELIGIBLE
    )
    return cases, duplicates, actionable


def _plan_case(
    connection: Connection[Any],
    cursor: Cursor[dict[str, Any]],
    prediction: UUID,
    countries: frozenset[str],
    catalogue: Callable[[date], list[CandidateFixture]],
) -> dict[str, Any]:
    row = cursor.execute(
        """SELECT ep.*,context.basis,identity.provider_code AS native_provider,
                  identity.provider_fixture_id AS native_id,identity.kickoff_at,
                  identity.conflicting,accepted.result_revision_id,
                  latest.settlement_state IN ('WON','LOST','VOID') AS finalized,
                  context.policy_version,context.classification,
                  coalesce(work.generation>work.completed_generation,false) AS queued
           FROM football.external_prediction_effective ep
           JOIN football.external_prediction_fixture_identity identity USING (prediction_id)
           LEFT JOIN football.external_prediction_context_current context USING (prediction_id)
           LEFT JOIN football.external_prediction_accepted_results accepted USING (prediction_id)
           LEFT JOIN football.external_prediction_current_results latest USING (prediction_id)
           LEFT JOIN football.external_prediction_refresh_work work USING (prediction_id)
           WHERE prediction_id=%s""",
        (prediction,),
    ).fetchone()
    assert row is not None
    fixtures: set[str] = set()
    candidate_evidence: list[dict[str, Any]] = []
    duplicate_candidates: set[str] = set()
    target = row["effective_fixture_id"]
    if target:
        fixtures.add(str(target))
    hold = contextual_refresh_hold(row, row if row["basis"] else None)
    if hold:
        reason = hold
    elif row["effective_match_status"] == "CONTEXTUAL":
        reason = "ALREADY_ASSOCIATED"
    else:
        reason, target, candidates, paired, candidate_evidence = _policy_result(
            connection, cursor, prediction, row, countries, catalogue
        )
        fixtures.update(candidates)
        duplicate_candidates.update(paired)
    return {
        "prediction_id": str(prediction),
        "reason": reason,
        "action_required": target is not None and hold is None and reason != "ALREADY_ASSOCIATED",
        "queued": row["queued"],
        "target": str(target) if target else None,
        "fixture_ids": sorted(fixtures),
        "candidate_evidence": candidate_evidence,
        "duplicate_candidates": sorted(duplicate_candidates),
    }


def _policy_result(
    connection: Connection[Any],
    cursor: Cursor[dict[str, Any]],
    prediction: UUID,
    row: dict[str, Any],
    countries: frozenset[str],
    catalogue: Callable[[date], list[CandidateFixture]],
) -> tuple[str, UUID | None, set[str], set[str], list[dict[str, Any]]]:
    if match := _native_plan(connection, cursor, row):
        target = match["effective_fixture_id"]
        candidates = {str(match["fixture_id"]), str(target)}
        evidence = [{"mapping_id": str(match["id"]), "fixture_id": str(match["fixture_id"])}]
        if row["result_revision_id"] and not accepted_fixture_agrees(cursor, prediction, target):
            return "SETTLEMENT_ASSOCIATION_REVIEW", None, candidates, set(), evidence
        return "VERIFIED_PROVIDER_MAPPING", target, candidates, set(), evidence
    source = source_facts(cursor, prediction)
    decision = decide(source, catalogue(source.prediction_date), countries)
    if (
        row["result_revision_id"]
        and decision.fixture_id
        and not accepted_fixture_agrees(
            cursor,
            prediction,
            decision.fixture_id,
        )
    ):
        decision = replace(decision, reason="SETTLEMENT_ASSOCIATION_REVIEW", fixture_id=None)
    candidates = {
        str(fixture_id)
        for item in decision.candidates
        for fixture_id in (item.fixture.fixture_id, item.fixture.effective_fixture_id)
    }
    paired = {str(item.fixture.fixture_id) for item in decision.candidates if item.strong}
    return (
        decision.reason,
        decision.fixture_id,
        candidates,
        paired,
        [item.evidence() for item in decision.candidates],
    )


def _native_plan(
    connection: Connection[Any], cursor: Cursor[dict[str, Any]], row: dict[str, Any]
) -> dict[str, Any] | None:
    if row["conflicting"]:
        return None
    if row["native_provider"]:
        return canonical_native_mapping(
            verified_native_mappings(
                connection,
                row["native_provider"],
                row["native_id"],
                row["kickoff_at"],
                require_snapshot=row["provider_code"] is None,
                allow_reviewed_replacement=True,
            )
        )
    if retained := retained_r2bet_binding(connection, cursor, row):
        return canonical_native_mapping(
            verified_native_mappings(
                connection,
                None,
                None,
                None,
                previous_mapping_id=retained[0],
                require_snapshot=True,
                allow_reviewed_replacement=True,
            )
        )
    return None


_DUPLICATE_RESOLUTION_VERSIONS = (
    RESOLUTION_VERSION,
    ORPHAN_RESOLUTION_VERSION,
    SAME_DAY_RESOLUTION_VERSION,
)


class DuplicateReconciliationError(RuntimeError):
    """Raised when duplicate fixture reconciliation reports one or more cluster failures."""

    def __init__(self, failures: list[dict[str, Any]], resolved: int = 0) -> None:
        self.failures = failures
        self.resolved = resolved
        first = failures[0] if failures else {}
        reason = first.get("reason") or first.get("class") or str(first)
        super().__init__(
            f"Duplicate fixture reconciliation failed ({len(failures)} failure(s)): {reason}"
        )


def _eligible_duplicate_clusters(preview: dict[str, Any]) -> list[list[UUID]]:
    """Return each AUTO_ELIGIBLE duplicate cluster as an indivisible, deduplicated unit."""
    seen: set[frozenset[UUID]] = set()
    ordered: list[list[UUID]] = []
    for decision in preview["duplicates"]:
        if decision["classification"] != AUTO_ELIGIBLE:
            continue
        members = sorted({UUID(value) for value in decision["fixtures"]}, key=str)
        if not members:
            continue
        key = frozenset(members)
        if key not in seen:
            seen.add(key)
            ordered.append(members)
    return ordered


def confirmed_duplicate_members(
    connection: Connection[Any], previews: Sequence[dict[str, Any]], since: datetime
) -> list[str]:
    """Read canonical decisions from all recorded attempts, including lost receipts."""
    fixtures = sorted(
        {
            UUID(value)
            for preview in previews
            for decision in preview["duplicates"]
            if decision["classification"] == AUTO_ELIGIBLE
            for value in decision["fixtures"]
        }
    )
    if not fixtures:
        return []
    return [
        member[0]
        for member in connection.execute(
            """SELECT member_fixture_id::text FROM football.fixture_identity_resolutions
               WHERE member_fixture_id=ANY(%s::uuid[])
                 AND (
                     resolution_version=ANY(%s::text[])
                     OR resolution_version LIKE 'FixtureCrossKickoffV1:%%'
                 )
                 AND resolution_status='DUPLICATE_RESOLVED' AND active AND created_at>=%s
               ORDER BY member_fixture_id""",
            (fixtures, list(_DUPLICATE_RESOLUTION_VERSIONS), since),
        ).fetchall()
    ]


def apply_batch(
    connection: Connection[Any], requested_at: datetime, preview: dict[str, Any]
) -> dict[str, Any]:
    """Recheck duplicates under identity locks and refresh with per-prediction fencing."""
    written = 0
    failures: list[dict[str, Any]] = []
    for cluster in _eligible_duplicate_clusters(preview):
        result = resolve_fixtures(connection, cluster, authorize_worker_publication=True)
        written += int(result.get("resolved", 0))
        cluster_failures = list(result.get("failures") or [])
        if cluster_failures:
            failures.extend(cluster_failures)
    if failures:
        raise DuplicateReconciliationError(failures, resolved=written)
    outcomes: Counter[str] = Counter()
    for case in preview["cases"]:
        if case["reason"] in {
            "ALREADY_ASSOCIATED",
            "EXPLICIT_REVIEW",
            "FINALIZED_LEGACY_POLICY",
            "SETTLEMENT_ASSOCIATION_REVIEW",
        }:
            outcomes[case["reason"]] += 1
            continue
        category, _, _ = reconcile_pending_prediction(
            connection, UUID(case["prediction_id"]), requested_at
        )
        if category == "DEFERRED":
            raise ValueError(f"External prediction refresh deferred: {case['prediction_id']}")
        outcomes[category] += 1
    return {
        "duplicate_resolutions": written,
        "duplicate_failures": failures,
        "outcomes": dict(outcomes),
    }
