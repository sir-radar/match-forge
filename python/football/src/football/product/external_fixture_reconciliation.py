"""Plan and replay the open external fixture cases through their existing writers."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime
from functools import cache
from itertools import batched
from typing import Any
from uuid import UUID

from psycopg import Connection, Cursor
from psycopg.rows import dict_row

from football.product.domain import sha256_json
from football.product.external_prediction_association import (
    accepted_fixture_agrees,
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
from football.product.fixture_same_event import (
    AUTO_ELIGIBLE,
    MAX_MEMBERS,
    classify_clusters,
    clusters,
    member_records,
    resolve_new_fixtures,
    same_event_edges,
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
    return [row[0] for row in connection.execute(_OPEN_CASES, {**_CASE_PARAMS, "cutoff": cutoff})]


def inventory(connection: Connection[Any], predictions: Sequence[UUID]) -> dict[str, Any]:
    """Capture dispositions and immutable row digests for the selected cases."""
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """SELECT ep.prediction_id,ep.source_code,ep.competition_text,
                      context.basis,context.classification,context.reason,
                      ep.effective_match_status,ep.effective_fixture_id,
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
    counts = Counter(
        (
            row["source_code"],
            row["competition_text"],
            _case_outcome(row),
        )
        for row in records
    )
    return {
        "cases": records,
        "counts": [
            {"source": source, "competition": competition, "reason": reason, "count": count}
            for (source, competition, reason), count in sorted(counts.items())
        ],
    }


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
                  identity.conflicting,accepted.result_revision_id
           FROM football.external_prediction_effective ep
           JOIN football.external_prediction_fixture_identity identity USING (prediction_id)
           LEFT JOIN football.external_prediction_context_current context USING (prediction_id)
           LEFT JOIN football.external_prediction_accepted_results accepted USING (prediction_id)
           WHERE prediction_id=%s""",
        (prediction,),
    ).fetchone()
    assert row is not None
    fixtures: set[str] = set()
    duplicate_candidates: set[str] = set()
    target = row["effective_fixture_id"]
    if target:
        fixtures.add(str(target))
    if row["effective_match_status"] in {"MATCHED", "CONTEXTUAL"}:
        reason = "ALREADY_ASSOCIATED"
    elif row["basis"] == "REVIEW":
        reason = "EXPLICIT_REVIEW"
    else:
        reason, target, candidates, paired = _policy_result(
            connection, cursor, prediction, row, countries, catalogue
        )
        fixtures.update(candidates)
        duplicate_candidates.update(paired)
    return {
        "prediction_id": str(prediction),
        "reason": reason,
        "target": str(target) if target else None,
        "fixture_ids": sorted(fixtures),
        "duplicate_candidates": sorted(duplicate_candidates),
    }


def _policy_result(
    connection: Connection[Any],
    cursor: Cursor[dict[str, Any]],
    prediction: UUID,
    row: dict[str, Any],
    countries: frozenset[str],
    catalogue: Callable[[date], list[CandidateFixture]],
) -> tuple[str, UUID | None, set[str], set[str]]:
    if match := _native_plan(connection, cursor, row):
        return (
            "VERIFIED_PROVIDER_MAPPING",
            match["effective_fixture_id"],
            {str(match["fixture_id"]), str(match["effective_fixture_id"])},
            set(),
        )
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
    return decision.reason, decision.fixture_id, candidates, paired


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


def apply_batch(
    connection: Connection[Any], requested_at: datetime, preview: dict[str, Any]
) -> dict[str, Any]:
    """Recheck duplicates under identity locks and refresh with per-prediction fencing."""
    fixtures = sorted(
        {
            UUID(value)
            for decision in preview["duplicates"]
            if decision["classification"] == AUTO_ELIGIBLE
            for value in decision["fixtures"]
        }
    )
    written = 0
    for page in batched(fixtures, MAX_MEMBERS, strict=False):
        with connection.transaction():
            connection.execute("SET LOCAL lock_timeout='2s'")
            connection.execute("SELECT football.authorize_worker_publication()")
            written += resolve_new_fixtures(connection, page)
    outcomes: Counter[str] = Counter()
    for case in preview["cases"]:
        if case["reason"] in {"ALREADY_ASSOCIATED", "EXPLICIT_REVIEW"}:
            outcomes[case["reason"]] += 1
            continue
        category, _, _ = reconcile_pending_prediction(
            connection, UUID(case["prediction_id"]), requested_at
        )
        if category == "DEFERRED":
            raise ValueError(f"External prediction refresh deferred: {case['prediction_id']}")
        outcomes[category] += 1
    return {"duplicate_resolutions": written, "outcomes": dict(outcomes)}
