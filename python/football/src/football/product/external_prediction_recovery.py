"""Bounded SQL-only binding, date review and append-only external settlement."""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any
from uuid import UUID

from psycopg import Connection, Cursor, Error
from psycopg.errors import LockNotAvailable, ObjectNotInPrerequisiteState
from psycopg.rows import dict_row

from football.markets.settlement import MatchSettlementData, SettlementOutcome, settle_market
from football.product.domain import sha256_json
from football.product.external_prediction_association import (
    ContextualCatalogueCache,
    refresh_contextual_association,
)
from football.product.external_prediction_matching import POLICY_VERSION
from football.product.external_prediction_sources import ParserBrokenError, source_prediction_date
from football.product.external_predictions import (
    ImportedPrediction,
    canonical_native_mapping,
    verified_native_mappings,
    verified_r2bet_mapping,
)

SETTLEMENT_BATCH_LIMIT = 128
SETTLEABLE_ASSOCIATIONS = frozenset(
    {"VERIFIED_CANONICAL", "VERIFIED_PROVIDER_ONLY", "CONTEXTUAL_MATCH"}
)
LOGGER = logging.getLogger(__name__)


def refresh_prediction_binding(connection: Connection[Any], prediction_id: UUID) -> None:
    """Use existing verified native mappings only; source names cannot repair a binding."""
    with connection.cursor(row_factory=dict_row) as cursor:
        prediction = cursor.execute(
            "SELECT * FROM football.external_predictions WHERE prediction_id=%s", (prediction_id,)
        ).fetchone()
        assert prediction is not None
        previous = cursor.execute(
            """SELECT binding.* FROM football.external_prediction_bindings binding
            WHERE prediction_id=%s AND NOT EXISTS (
                SELECT 1 FROM football.external_prediction_bindings successor
                WHERE successor.previous_binding_id=binding.binding_id)""",
            (prediction_id,),
        ).fetchone()
        identity = cursor.execute(
            "SELECT * FROM football.external_prediction_fixture_identity WHERE prediction_id=%s",
            (prediction_id,),
        ).fetchone()
        assert identity is not None
        if identity["conflicting"]:
            return
        if identity["provider_code"] is None and (
            previous is None or previous["mapping_id"] is None
        ):
            _recover_r2bet_binding(connection, cursor, prediction)
            return
        _refresh_native_binding(connection, cursor, prediction, previous, identity)


def _refresh_native_binding(
    connection: Connection[Any],
    cursor: Cursor[dict[str, Any]],
    prediction: dict[str, Any],
    previous: dict[str, Any] | None,
    identity: dict[str, Any],
) -> None:
    prediction_id = prediction["prediction_id"]
    matches = verified_native_mappings(
        connection,
        identity["provider_code"],
        identity["provider_fixture_id"],
        identity["kickoff_at"],
        previous_mapping_id=previous["mapping_id"] if previous else None,
        require_snapshot=prediction["provider_code"] is None,
        allow_reviewed_replacement=True,
    )
    target = canonical_native_mapping(matches)
    if target is None and previous is None and prediction["fixture_id"] is None:
        return
    fixture, mapping = (target["fixture_id"], target["id"]) if target else (None, None)
    if previous and (previous["fixture_id"], previous["mapping_id"]) == (fixture, mapping):
        return
    if target and (prediction["provider_code"] is None or target["retrospective"]):
        bind_reviewed_prediction(
            connection,
            prediction_id,
            target["id"],
            reason=(
                "Retained native fixture reference: "
                f"{identity['provider_code']}/{identity['provider_fixture_id']}"
            ),
        )
        return
    cursor.execute(
        """INSERT INTO football.external_prediction_bindings
        (prediction_id,previous_binding_id,fixture_id,mapping_id,match_status,evidence)
        VALUES(%s,%s,%s,%s,%s,%s::jsonb)""",
        (
            prediction_id,
            previous["binding_id"] if previous else None,
            fixture,
            mapping,
            "MATCHED" if target else "UNMATCHED",
            json.dumps(
                {
                    "method": "VERIFIED_PROVIDER_ID",
                    "provider_code": identity["provider_code"],
                    "provider_fixture_id": identity["provider_fixture_id"],
                    "candidate_count": len(matches),
                    "source_snapshot_id": str(target["source_snapshot_id"]) if target else None,
                    "mapping_method": target["mapping_method"] if target else None,
                    "effective_fixture_id": str(target["effective_fixture_id"]) if target else None,
                    "reason": "verified mapping"
                    if target
                    else "mapping unavailable or not verified",
                },
                sort_keys=True,
            ),
        ),
    )


def _recover_r2bet_binding(
    connection: Connection[Any],
    cursor: Cursor[dict[str, Any]],
    prediction: dict[str, Any],
) -> None:
    if retained := retained_r2bet_binding(connection, cursor, prediction):
        mapping, reference = retained
        bind_reviewed_prediction(
            connection,
            prediction["prediction_id"],
            mapping,
            reason=f"Verified R2Bet fixture evidence: {reference}",
        )


def retained_r2bet_binding(
    connection: Connection[Any],
    cursor: Cursor[dict[str, Any]],
    prediction: dict[str, Any],
) -> tuple[UUID, str] | None:
    """Verify the same retained R2Bet evidence for a dry run or a binding write."""
    if prediction["source_code"] != "r2bet":
        return None
    provenance = prediction["mapping_provenance"]
    prediction_id = prediction["prediction_id"]
    evidence = cursor.execute(
        """SELECT fixture_reference_url,source_kickoff_text,evidence_sha256
        FROM football.external_prediction_fixture_evidence
        WHERE prediction_id=%s AND r2bet_match_id IS NOT NULL AND source_kickoff_text IS NOT NULL
        ORDER BY observed_at,evidence_sha256""",
        (prediction_id,),
    ).fetchall()
    if provenance.get("r2bet_match_id") and provenance.get("source_kickoff_text"):
        evidence.append(provenance)
    row = ImportedPrediction(
        source_page=prediction["source_page"],
        prediction_date=prediction["prediction_date"],
        original_date_text=prediction["original_date_text"],
        competition=prediction["competition_text"],
        home_team=prediction["home_team_text"],
        away_team=prediction["away_team_text"],
        market=prediction["market"],
        selection=prediction["selection"],
    )
    for item in evidence:
        candidate = replace(
            row,
            fixture_reference_url=item["fixture_reference_url"],
            source_kickoff_text=item["source_kickoff_text"],
        )
        if mapping := verified_r2bet_mapping(connection, candidate):
            return mapping, str(item.get("evidence_sha256", candidate.fixture_reference_url))
    return None


def bind_reviewed_prediction(
    connection: Connection[Any],
    prediction_id: UUID,
    mapping_id: UUID,
    *,
    reason: str,
) -> bool:
    """Record an explicit review; never infer a missing native ID from source names."""
    if not reason.strip():
        raise ValueError("external binding review requires retained evidence and a reason")
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute("SELECT football.authorize_worker_publication()")
        cursor.execute("SELECT football.enqueue_external_prediction_refresh(%s)", (prediction_id,))
        prediction = cursor.execute(
            "SELECT revision_sha256 FROM football.external_predictions WHERE prediction_id=%s",
            (prediction_id,),
        ).fetchone()
        mapping = cursor.execute(
            """SELECT mapping.match_id,mapping.source_snapshot_id
            FROM football.match_provider_mappings mapping
            JOIN football.product_fixtures fixture ON fixture.fixture_id=mapping.match_id
            WHERE mapping.id=%s AND mapping.mapping_confidence=1
                AND mapping.mapping_method IN ('explicit_crosswalk','manual','deterministic')
                AND fixture.identity_status='VERIFIED'
                AND (
                    ((mapping.valid_from IS NULL OR mapping.valid_from<=fixture.kickoff_at)
                     AND (mapping.valid_to IS NULL OR mapping.valid_to>fixture.kickoff_at))
                    OR EXISTS (SELECT 1 FROM football.external_reviewed_fixture_mappings r
                        WHERE r.mapping_id=mapping.id)
                )
                AND mapping.first_seen_at<=statement_timestamp()""",
            (mapping_id,),
        ).fetchone()
        if prediction is None or mapping is None or mapping["source_snapshot_id"] is None:
            raise ValueError(
                "review requires an existing source capture and retained native mapping"
            )
        previous = cursor.execute(
            """SELECT binding.* FROM football.external_prediction_bindings binding
            WHERE prediction_id=%s AND NOT EXISTS (
                SELECT 1 FROM football.external_prediction_bindings successor
                WHERE successor.previous_binding_id=binding.binding_id)""",
            (prediction_id,),
        ).fetchone()
        if previous and previous["mapping_id"] == mapping_id:
            return False
        cursor.execute(
            """INSERT INTO football.external_prediction_bindings
            (prediction_id,previous_binding_id,fixture_id,mapping_id,match_status,evidence)
            VALUES(%s,%s,%s,%s,'MATCHED',%s::jsonb)""",
            (
                prediction_id,
                previous["binding_id"] if previous else None,
                mapping["match_id"],
                mapping_id,
                json.dumps(
                    {
                        "method": "REVIEWED_VERIFIED_PROVIDER_ID",
                        "review_reason": reason.strip(),
                        "source_revision_sha256": prediction["revision_sha256"],
                        "source_snapshot_id": str(mapping["source_snapshot_id"]),
                    }
                ),
            ),
        )
    return True


def _review_date(connection: Connection[Any], prediction_id: UUID) -> None:
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """SELECT ep.source_code,ep.original_date_text,ep.prediction_date
            FROM football.external_predictions ep WHERE prediction_id=%s
            AND NOT EXISTS (SELECT 1 FROM football.external_prediction_date_reviews
                WHERE prediction_id=ep.prediction_id)""",
            (prediction_id,),
        ).fetchone()
        if row is None:
            return
        source_date, state = source_date_review(row)
        cursor.execute(
            """INSERT INTO football.external_prediction_date_reviews
            (prediction_id,source_date,date_status,reason) VALUES(%s,%s,%s,%s)
            ON CONFLICT(prediction_id) DO NOTHING""",
            (prediction_id, source_date, state, "exact retained source-date validation"),
        )


def source_date_review(row: dict[str, Any]) -> tuple[date | None, str]:
    if row["source_code"] not in ("r2bet", "tips1960"):
        return None, "NOT_APPLICABLE"
    try:
        source_date = source_prediction_date(row["source_code"], row["original_date_text"])
    except ParserBrokenError:
        return None, "UNKNOWN"
    return source_date, "VERIFIED" if source_date == row["prediction_date"] else "MISMATCH"


CONTEXT_PENDING_DAY_LIMIT = 64


def expand_context_pending_days(
    connection: Connection[Any], *, day_limit: int = CONTEXT_PENDING_DAY_LIMIT
) -> int:
    """Turn coalesced catalogue days into prediction refreshes (P03-02).

    A database that has not applied 202611170200 still queues refreshes
    directly from its triggers, so the step is skipped there.
    """
    if type(day_limit) is not int or not 1 <= day_limit <= CONTEXT_PENDING_DAY_LIMIT:
        raise ValueError(f"pending day limit must be between 1 and {CONTEXT_PENDING_DAY_LIMIT}")
    with connection.transaction(), connection.cursor() as cursor:
        row = cursor.execute(
            "SELECT to_regprocedure("
            "'football.expand_external_context_pending_days(integer)') IS NOT NULL"
        ).fetchone()
        if not row or not row[0]:
            return 0
        queued = cursor.execute(
            "SELECT football.expand_external_context_pending_days(%s)", (day_limit,)
        ).fetchone()
    return int(queued[0]) if queued else 0


def settle_pending_predictions(
    connection: Connection[Any],
    requested_at: datetime,
    *,
    limit: int = SETTLEMENT_BATCH_LIMIT,
    outcomes: Counter[str] | None = None,
) -> int:
    """Checkpoint each bounded selection; caller-owned transactions remain caller-owned."""
    if requested_at.utcoffset() is None:
        raise ValueError("external settlement requires an aware request time")
    if type(limit) is not int or not 1 <= limit <= SETTLEMENT_BATCH_LIMIT:
        raise ValueError("external settlement limit must be between 1 and 128")
    expand_context_pending_days(connection)
    with connection.transaction(), connection.cursor() as cursor:
        selected = cursor.execute(
            """WITH eligible AS MATERIALIZED (
                SELECT work.prediction_id,work.generation,work.requested_at,
                    ep.prediction_date >=
                        (statement_timestamp() AT TIME ZONE 'Africa/Lagos')::date AS recent
                FROM football.external_prediction_refresh_work work
                JOIN football.external_predictions ep USING (prediction_id)
                WHERE work.generation>work.completed_generation
                  AND work.retry_at<=statement_timestamp()
            ), ranked AS (
                SELECT prediction_id,generation,
                    row_number() OVER (PARTITION BY recent ORDER BY requested_at,prediction_id)
                        AS position,recent
                FROM eligible
            )
            SELECT prediction_id,generation FROM ranked
            ORDER BY position,recent DESC LIMIT %s""",
            (limit,),
        ).fetchall()
    appended = 0
    counts: Counter[str] = Counter()
    cache = ContextualCatalogueCache()
    for prediction_id, generation in selected:
        try:
            category, added, _ = _process_prediction(
                connection, prediction_id, requested_at, catalogue_cache=cache
            )
        except Error as error:
            if _unrecoverable_settlement_error(connection, error):
                raise
            LOGGER.error("Automatic settlement failed for %s (%s)", prediction_id, error.sqlstate)
            _delay_settlement_retry(connection, prediction_id, generation)
            counts["FAILED"] += 1
            continue
        appended += added
        counts[category] += 1
    if outcomes is not None:
        outcomes.update(counts)
    return appended


def _delay_settlement_retry(
    connection: Connection[Any], prediction_id: UUID, generation: int
) -> None:
    with connection.transaction():
        connection.execute("SELECT football.authorize_worker_publication()")
        connection.execute(
            """UPDATE football.external_prediction_refresh_work
            SET failure_count=failure_count+1,
                retry_at=clock_timestamp()+interval '1 minute' * (1 << least(failure_count,5))
            WHERE prediction_id=%s AND generation=%s AND completed_generation<generation""",
            (prediction_id, generation),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class SettlementScope:
    """An operator's prediction-date range and optional source for manual settlement."""

    from_date: date | None = None
    to_date: date | None = None
    source: str | None = None

    def __post_init__(self) -> None:
        if self.from_date and self.to_date and self.from_date > self.to_date:
            raise ValueError("from_date must not be after to_date")

    def to_dict(self) -> dict[str, str | None]:
        return {
            "from_date": self.from_date.isoformat() if self.from_date else None,
            "to_date": self.to_date.isoformat() if self.to_date else None,
            "source": self.source,
        }


def reconcile_external_predictions(
    connection: Connection[Any],
    requested_at: datetime,
    *,
    audit_only: bool = False,
    progress: Callable[[dict[str, Any]], None] | None = None,
    scope: SettlementScope | None = None,
) -> dict[str, Any]:
    """Inventory committed associations or reconcile them, checkpointing each prediction.

    Manual and automatic settlement share one evaluator; a scope only narrows which
    predictions are examined.
    """
    if requested_at.utcoffset() is None:
        raise ValueError("external settlement requires an aware request time")
    scope = scope or SettlementScope()
    with connection.transaction():
        inventory = connection.execute(
            """SELECT prediction_id,source_code FROM football.external_predictions
            WHERE (%(from)s::date IS NULL OR prediction_date>=%(from)s::date)
              AND (%(to)s::date IS NULL OR prediction_date<=%(to)s::date)
              AND (%(source)s::text IS NULL OR source_code=%(source)s::text)
            ORDER BY prediction_id""",
            {"from": scope.from_date, "to": scope.to_date, "source": scope.source},
        ).fetchall()
    counts: Counter[str] = Counter()
    details: list[dict[str, str]] = []
    changed: list[str] = []
    deferred_locks: list[UUID] = []
    associations: Counter[str] = Counter()
    cache = ContextualCatalogueCache()
    for index, (prediction_id, source_code) in enumerate(inventory, 1):
        outcome = _reconcile_one_prediction(
            connection, prediction_id, requested_at, cache, audit_only=audit_only
        )
        if outcome is None:
            deferred_locks.append(prediction_id)
            continue
        category, appended, association = outcome
        associations[association] += 1
        counts[category] += 1
        if (
            not audit_only
            and category in {"NEWLY_SETTLED", "NEWLY_VOIDED", "CORRECTED"}
            and appended
        ):
            changed.append(str(prediction_id))
        if audit_only:
            details.append(
                {
                    "prediction_id": str(prediction_id),
                    "source_code": source_code,
                    "category": category,
                    "association": association,
                }
            )
        if progress and index % SETTLEMENT_BATCH_LIMIT == 0:
            progress(
                {
                    "examined": index,
                    "total": len(inventory),
                    "counts": dict(counts),
                    "associations": dict(associations),
                }
            )
    if not audit_only:
        _reconcile_deferred_locks(
            connection,
            requested_at,
            cache,
            deferred_locks,
            len(inventory),
            counts,
            associations,
            changed,
        )
    result = {
        "examined": len(inventory),
        "total": len(inventory),
        "counts": dict(counts),
        "associations": dict(associations),
        "mode": "STORED_BINDING_INVENTORY" if audit_only else "RECONCILIATION",
        "scope": scope.to_dict(),
    }
    if audit_only:
        result["predictions"] = details
    else:
        result["changed_prediction_ids"] = changed
    return result


def _reconcile_one_prediction(
    connection: Connection[Any],
    prediction_id: UUID,
    requested_at: datetime,
    cache: ContextualCatalogueCache,
    *,
    audit_only: bool,
) -> tuple[str, int, str] | None:
    try:
        if audit_only:
            category, association = _inspect_prediction(connection, prediction_id)
            return category, 0, association
        return _process_with_lock_retry(
            connection, prediction_id, requested_at, catalogue_cache=cache
        )
    except LockNotAvailable:
        if not audit_only:
            return None
        LOGGER.error("External settlement failed for %s (55P03)", prediction_id)
        return "FAILED", 0, "FAILED"
    except Error as error:
        if _unrecoverable_settlement_error(connection, error):
            raise
        LOGGER.error("External settlement failed for %s (%s)", prediction_id, error.sqlstate)
        return "FAILED", 0, "FAILED"


def _reconcile_deferred_locks(
    connection: Connection[Any],
    requested_at: datetime,
    cache: ContextualCatalogueCache,
    deferred_locks: list[UUID],
    total_inventory: int,
    counts: Counter[str],
    associations: Counter[str],
    changed: list[str],
) -> None:
    """Retry rows that collided with transient live-worker locks once the scan completes."""
    if not deferred_locks:
        return
    if len(deferred_locks) == total_inventory:
        for prediction_id in deferred_locks:
            LOGGER.error("External settlement failed for %s (%s)", prediction_id, "55P03")
            counts["FAILED"] += 1
            associations["FAILED"] += 1
        return
    for prediction_id in deferred_locks:
        try:
            category, appended, association = _process_with_lock_retry(
                connection, prediction_id, requested_at, catalogue_cache=cache
            )
            associations[association] += 1
        except Error as error:
            if _unrecoverable_settlement_error(connection, error):
                raise
            LOGGER.error("External settlement failed for %s (%s)", prediction_id, error.sqlstate)
            category = association = "FAILED"
            associations[association] += 1
        counts[category] += 1
        if category in {"NEWLY_SETTLED", "NEWLY_VOIDED", "CORRECTED"} and appended:
            changed.append(str(prediction_id))


_OPEN_CONTEXTUAL_BACKFILL = """
    FROM football.external_prediction_effective ep
    LEFT JOIN football.external_prediction_context_current context USING (prediction_id)
    LEFT JOIN football.external_prediction_current_results result USING (prediction_id)
    WHERE ep.effective_match_status<>'MATCHED'
      AND coalesce(result.settlement_state,'PENDING')='PENDING'
      AND (context.prediction_id IS NULL
           OR (context.basis='POLICY' AND context.policy_version<>%s
               AND context.classification IN ('UNMATCHED','NEEDS_REVIEW')))
"""


def contextual_backfill_plan(
    connection: Connection[Any], cutoff: datetime, *, limit: int
) -> tuple[list[UUID], int]:
    """Bound release work by the population that existed at its verified deployment."""
    scope = _OPEN_CONTEXTUAL_BACKFILL + " AND ep.collected_at<=%s"
    with connection.transaction():
        selected = connection.execute(
            "SELECT ep.prediction_id"
            + scope
            + " ORDER BY ep.prediction_date,ep.prediction_id LIMIT %s",
            (POLICY_VERSION, cutoff, limit),
        ).fetchall()
        remaining = connection.execute(
            "SELECT count(*)" + scope, (POLICY_VERSION, cutoff)
        ).fetchone()
    return [row[0] for row in selected], int(remaining[0]) if remaining else 0


def process_contextual_backfill_batch(
    connection: Connection[Any],
    requested_at: datetime,
    prediction_ids: list[UUID],
    *,
    before_each: Callable[[], None] | None = None,
) -> tuple[Counter[str], Counter[str]]:
    counts: Counter[str] = Counter()
    associations: Counter[str] = Counter()
    cache = ContextualCatalogueCache()
    for prediction_id in prediction_ids:
        if before_each is not None:
            before_each()
        try:
            category, _, association = _process_with_lock_retry(
                connection,
                prediction_id,
                requested_at,
                historical_backfill=True,
                catalogue_cache=cache,
            )
        except LockNotAvailable:
            if connection.closed:
                raise
            category = association = "DEFERRED"
        counts[category] += 1
        associations[association] += 1
    return counts, associations


def backfill_contextual_associations(
    connection: Connection[Any], requested_at: datetime, *, limit: int
) -> dict[str, Any]:
    """Advance an approved upgrade in bounded batches with a commit per prediction."""
    if requested_at.utcoffset() is None:
        raise ValueError("external settlement requires an aware request time")
    if type(limit) is not int or limit < 1:
        raise ValueError("backfill limit must be a positive integer")
    with connection.transaction():
        selected = connection.execute(
            "SELECT ep.prediction_id"
            + _OPEN_CONTEXTUAL_BACKFILL
            + " ORDER BY ep.prediction_date,ep.prediction_id LIMIT %s",
            (POLICY_VERSION, limit),
        ).fetchall()
    counts, associations = process_contextual_backfill_batch(
        connection, requested_at, [row[0] for row in selected]
    )
    with connection.transaction():
        remaining = connection.execute(
            "SELECT count(*)" + _OPEN_CONTEXTUAL_BACKFILL, (POLICY_VERSION,)
        ).fetchone()
    return {
        "policy_version": POLICY_VERSION,
        "processed": len(selected) - counts["DEFERRED"],
        "deferred": counts["DEFERRED"],
        "remaining": remaining[0] if remaining else 0,
        "counts": dict(counts),
        "associations": dict(associations),
    }


# Waits between attempts when manual settlement cannot take a prediction's row
# lock within lock_timeout (55P03). Report and provider workers hold those locks
# only briefly, so a transient conflict should not fail the whole run.
LOCK_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0)


def reconcile_pending_prediction(
    connection: Connection[Any],
    prediction_id: UUID,
    requested_at: datetime,
    *,
    catalogue_cache: ContextualCatalogueCache | None = None,
) -> tuple[str, int, str]:
    """Run the normal fenced worker against one retained historical case."""
    return _process_with_lock_retry(
        connection, prediction_id, requested_at, catalogue_cache=catalogue_cache
    )


def _process_with_lock_retry(
    connection: Connection[Any],
    prediction_id: UUID,
    requested_at: datetime,
    *,
    historical_backfill: bool = False,
    catalogue_cache: ContextualCatalogueCache | None = None,
) -> tuple[str, int, str]:
    """Settle one prediction manually, retrying a transient lock timeout."""
    for delay in (*LOCK_RETRY_DELAYS, None):
        try:
            return _process_prediction(
                connection,
                prediction_id,
                requested_at,
                manual=True,
                historical_backfill=historical_backfill,
                catalogue_cache=catalogue_cache,
            )
        except LockNotAvailable:
            if delay is None or connection.closed:
                raise
            LOGGER.warning("External settlement lock busy for %s; retrying", prediction_id)
            time.sleep(delay)
    raise AssertionError("unreachable")


def _unrecoverable_settlement_error(connection: Connection[Any], error: Error) -> bool:
    return connection.closed or isinstance(error, ObjectNotInPrerequisiteState)


def _inspect_prediction(connection: Connection[Any], prediction_id: UUID) -> tuple[str, str]:
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        row = _settlement_input(cursor, prediction_id)
        state, reason = _evaluate(row)
        accepted = _accepted_final(cursor, prediction_id)
        if accepted is None:
            return reason or "ELIGIBLE", _association(row)
        category, _, _ = _verify_final(cursor, accepted, row, state, reason)
        return category, _association(row)


def _process_prediction(
    connection: Connection[Any],
    prediction_id: UUID,
    requested_at: datetime,
    *,
    manual: bool = False,
    historical_backfill: bool = False,
    catalogue_cache: ContextualCatalogueCache | None = None,
) -> tuple[str, int, str]:
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute("SELECT football.authorize_worker_publication()")
        if not _lock_prediction(cursor, prediction_id, manual=manual):
            return "DEFERRED", 0, "DEFERRED"
        if (
            historical_backfill
            and cursor.execute(
                "SELECT ep.prediction_id" + _OPEN_CONTEXTUAL_BACKFILL + " AND ep.prediction_id=%s",
                (POLICY_VERSION, prediction_id),
            ).fetchone()
            is None
        ):
            return "SKIPPED", 0, "SKIPPED"
        refresh_prediction_binding(connection, prediction_id)
        refresh_contextual_association(
            cursor,
            prediction_id,
            historical_backfill=historical_backfill,
            catalogue_cache=catalogue_cache,
        )
        _review_date(connection, prediction_id)
        row = _settlement_input(cursor, prediction_id)
        category, appended = _publish_settlement_evaluation(
            cursor, prediction_id, requested_at, row
        )
        return category, appended, _association(row)


def _publish_settlement_evaluation(
    cursor: Cursor[dict[str, Any]], prediction_id: UUID, requested_at: datetime, row: dict[str, Any]
) -> tuple[str, int]:
    state, reason = _evaluate(row)
    accepted = _accepted_final(cursor, prediction_id)
    verification_reason = correction = None
    if accepted is None:
        category = reason or ("NEWLY_VOIDED" if state == "VOID" else "NEWLY_SETTLED")
    else:
        category, verification_reason, correction = _verify_final(
            cursor, accepted, row, state, reason
        )
    appended = 0
    if accepted is None or correction is not None:
        previous = _latest_result(cursor, prediction_id)
        appended = _append_settlement(
            cursor, prediction_id, requested_at, row, state, reason, previous, correction
        )
    cursor.execute(
        """UPDATE football.external_prediction_refresh_work
        SET completed_generation=generation,completed_at=clock_timestamp(),
            verification_reason=%s,failure_count=0,retry_at='-infinity'
        WHERE prediction_id=%s AND (
            completed_generation<generation OR verification_reason IS DISTINCT FROM %s
        )""",
        (verification_reason, prediction_id, verification_reason),
    )
    return category, appended


def _lock_prediction(cursor: Cursor[dict[str, Any]], prediction_id: UUID, *, manual: bool) -> bool:
    # Provider and report workers take comparison detail before settlement detail.
    lock = "FOR UPDATE" if manual else "FOR UPDATE SKIP LOCKED"
    if manual:
        cursor.execute("SET LOCAL lock_timeout='2s'")
    report = cursor.execute(
        "SELECT scope_id FROM football.product_report_refresh_work "
        "WHERE report_kind='COMPARISON' AND scope_id=%s AND horizon='LATEST' " + lock,
        (prediction_id,),
    ).fetchone()
    if report is None and not manual:
        locked = cursor.execute(
            """SELECT 1 FROM football.product_report_refresh_work
            WHERE report_kind='COMPARISON' AND scope_id=%s AND horizon='LATEST'""",
            (prediction_id,),
        ).fetchone()
        if locked is not None:
            return False
    pending = "" if manual else "AND generation>completed_generation "
    work = cursor.execute(
        "SELECT generation FROM football.external_prediction_refresh_work WHERE prediction_id=%s "
        + pending
        + lock,
        (prediction_id,),
    ).fetchone()
    if manual and work is None:
        cursor.execute("SELECT football.enqueue_external_prediction_refresh(%s)", (prediction_id,))
        return True
    return work is not None


_PROVIDER_ONLY_RESULT = """
SELECT o.*
FROM football.product_provider_fixture_observations o
JOIN football.source_snapshots snapshot ON snapshot.id=o.source_snapshot_id
JOIN football.providers provider ON provider.id=snapshot.provider_id
    AND provider.code=o.provider_code
WHERE o.provider_code=identity.provider_code AND o.provider_match_id=identity.provider_fixture_id
    AND snapshot.status='validated' AND o.observed_at<=statement_timestamp()
    AND snapshot.acquired_at<=statement_timestamp()
"""


def _settlement_input(cursor: Cursor[dict[str, Any]], prediction_id: UUID) -> dict[str, Any]:
    row = cursor.execute(
        """SELECT ep.market,ep.selection,ep.binding_id,ep.date_status,ep.collected_at,
            fixture.fixture_id AS result_fixture_id,fixture.kickoff_at,
            context.context_match_id,context.basis AS context_basis,
            context.policy_version,context.decided_at AS context_decided_at,
            context.evidence->>'historical_recovery'='true' AS context_historical_recovery,
            CASE WHEN ep.effective_match_status='CONTEXTUAL' THEN fixture.fixture_id END
                AS context_fixture_id,
            binding.evidence->>'method' AS binding_method,binding.decided_at AS binding_decided_at,
            ep.source_code,ep.original_date_text,ep.prediction_date,
            review.prediction_id IS NOT NULL AS date_reviewed,
            ep.effective_match_status, identity.provider_code AS native_provider,
            identity.provider_fixture_id AS native_identity,
            coalesce(fixture.status,native.canonical_status,'UNKNOWN') AS fixture_status,
            fixture.identity_status,
            native.observation_id IS NOT NULL AS native_fixture,
            native.source_snapshot_id::text AS native_snapshot_id,
            native.provider_match_id AS native_match_id,
            CASE WHEN fixture.fixture_id IS NOT NULL THEN fixture.home_score
                ELSE native.home_score END AS home_score,
            CASE WHEN fixture.fixture_id IS NOT NULL THEN fixture.away_score
                ELSE native.away_score END AS away_score,
            coalesce(fixture.result_score_basis,native.result_score_basis,'UNKNOWN')
                AS canonical_score_basis,
            coalesce(recovery.provider_code,history.source_provider_code,
                observation.provider_code,native.provider_code) AS provider_code,
            coalesce(recovery.provider_updated_at,history.known_at,
                observation.provider_updated_at,native.source_updated_at,native.observed_at)
                AS provider_updated_at,
            (recovery.provider_code IS NOT NULL) AS observed_regulation,
            history.source_provider_code AS history_provider,
            coalesce(recovery.source_snapshot_id,history.source_snapshot_id)::text
                AS recovery_snapshot_id,
            ht_obs.ht_home_score,
            ht_obs.ht_away_score,
            stat_corners.home_value AS home_corners,
            stat_corners.away_value AS away_corners,
            stat_yellow.home_value AS home_yellow_cards,
            stat_yellow.away_value AS away_yellow_cards,
            stat_red.home_value AS home_red_cards,
            stat_red.away_value AS away_red_cards,
            (official.source_snapshot_id IS NULL AND (EXISTS (
                SELECT 1 FROM football.product_source_result_conflicts conflict
                WHERE conflict.canonical_match_id=fixture.fixture_id
            ) OR EXISTS (
                SELECT 1 FROM (
                    SELECT DISTINCT ON (o.provider_code) o.home_score,o.away_score
                    FROM football.product_provider_fixture_observations o
                    JOIN football.source_snapshots snap ON snap.id=o.source_snapshot_id
                    WHERE o.canonical_fixture_id=fixture.fixture_id
                        AND o.canonical_status='FINISHED' AND o.result_score_basis='REGULATION_90'
                        AND o.home_score IS NOT NULL AND o.observed_at>=fixture.kickoff_at
                        AND o.observed_at<=statement_timestamp() AND snap.status='validated'
                    ORDER BY o.provider_code,coalesce(o.source_updated_at,o.observed_at) DESC,
                        o.observed_at DESC,o.observation_id DESC
                ) current_scores
                WHERE (current_scores.home_score,current_scores.away_score)
                    IS DISTINCT FROM (fixture.home_score,fixture.away_score)
            ))) OR coalesce(native.result_conflict,false) AS result_conflict,
            (identity.conflicting AND ep.match_status<>'AMBIGUOUS')
            OR native_state.state IS NOT DISTINCT FROM 'CONTRADICTED'
            OR EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                WHERE r.active AND r.member_fixture_id=fixture.fixture_id
                    AND (r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                         OR r.representative_fixture_id<>fixture.fixture_id))
                OR coalesce(native.identity_conflict,false) AS identity_conflict
        FROM football.external_prediction_effective ep
        JOIN football.external_prediction_fixture_identity identity USING (prediction_id)
        LEFT JOIN football.native_identity_states native_state
            ON native_state.provider_code=identity.provider_code
            AND native_state.provider_match_id=identity.provider_fixture_id
        LEFT JOIN football.external_prediction_date_reviews review USING (prediction_id)
        LEFT JOIN football.external_prediction_bindings binding ON binding.binding_id=ep.binding_id
        LEFT JOIN football.external_prediction_context_current context
            ON context.prediction_id=ep.prediction_id AND ep.effective_match_status='CONTEXTUAL'
        LEFT JOIN football.product_fixtures fixture
            ON fixture.fixture_id=ep.effective_fixture_id
        LEFT JOIN LATERAL football.official_result_in_force(fixture.fixture_id) official
            ON fixture.status='FINISHED'
            AND (official.home_score,official.away_score)=(fixture.home_score,fixture.away_score)
        LEFT JOIN LATERAL (
            WITH evidence AS MATERIALIZED ("""
        + _PROVIDER_ONLY_RESULT
        + """)
            SELECT current.*,
                EXISTS (SELECT 1 FROM evidence earlier
                    WHERE (earlier.provider_competition_id,earlier.provider_home_team_id,
                           earlier.provider_away_team_id) IS DISTINCT FROM
                          (current.provider_competition_id,current.provider_home_team_id,
                           current.provider_away_team_id))
                OR EXISTS (SELECT 1 FROM football.native_identity_states state
                    WHERE state.provider_code=current.provider_code
                      AND state.provider_match_id=current.provider_match_id
                      AND state.state='CONTRADICTED') AS identity_conflict,
                EXISTS (SELECT 1 FROM evidence other
                    WHERE other.canonical_status='FINISHED'
                      AND other.result_score_basis='REGULATION_90'
                      AND current.result_score_basis='REGULATION_90'
                      AND (other.home_score,other.away_score) IS DISTINCT FROM
                          (current.home_score,current.away_score)) AS result_conflict
            FROM (SELECT evidence.* FROM evidence ORDER BY
                coalesce(source_updated_at,observed_at) DESC,observed_at DESC,observation_id DESC
                LIMIT 1) current
            WHERE current.provider_competition_id IS NOT NULL
                AND current.provider_home_team_id IS NOT NULL
                AND current.provider_away_team_id IS NOT NULL
                AND current.provider_home_team_id<>current.provider_away_team_id
                AND current.canonical_fixture_id IS NULL
                AND (identity.kickoff_at IS NULL OR identity.kickoff_at=current.kickoff_at)
                AND (identity.kickoff_at IS NOT NULL OR ep.prediction_date IN (
                    (current.kickoff_at AT TIME ZONE 'UTC')::date,
                    (current.kickoff_at AT TIME ZONE 'Africa/Lagos')::date))
                AND NOT EXISTS (SELECT 1 FROM evidence linked
                    WHERE linked.canonical_fixture_id IS NOT NULL)
                AND (current.canonical_status NOT IN ('FINISHED','CANCELLED','ABANDONED','AWARDED')
                     OR current.observed_at>=current.kickoff_at)
                AND NOT EXISTS (SELECT 1 FROM football.match_provider_mappings mapping
                    JOIN football.providers p ON p.id=mapping.provider_id
                    WHERE p.code=identity.provider_code
                      AND mapping.provider_match_id=identity.provider_fixture_id
                      AND (mapping.valid_from IS NULL OR mapping.valid_from<=current.kickoff_at)
                      AND (mapping.valid_to IS NULL OR mapping.valid_to>current.kickoff_at))
        ) native ON fixture.fixture_id IS NULL AND identity.provider_code IS NOT NULL
        LEFT JOIN LATERAL (
            SELECT provider_code,coalesce(source_updated_at,observed_at) AS provider_updated_at
            FROM football.product_provider_fixture_observations
            WHERE canonical_fixture_id=fixture.fixture_id AND canonical_status=fixture.status
                AND home_score IS NOT DISTINCT FROM fixture.home_score
                AND away_score IS NOT DISTINCT FROM fixture.away_score
                AND result_score_basis=fixture.result_score_basis
            ORDER BY coalesce(source_updated_at,observed_at) DESC,
                observed_at DESC,observation_id DESC
            LIMIT 1
        ) observation ON true
        LEFT JOIN LATERAL (
            SELECT o.provider_code,o.source_snapshot_id,
                coalesce(o.source_updated_at,o.observed_at) AS provider_updated_at
            FROM football.product_provider_fixture_observations o
            JOIN football.source_snapshots snap ON snap.id=o.source_snapshot_id
            WHERE o.canonical_fixture_id=fixture.fixture_id AND o.canonical_status='FINISHED'
                AND o.result_score_basis='REGULATION_90'
                AND (o.home_score,o.away_score)=(fixture.home_score,fixture.away_score)
                AND o.observed_at>=fixture.kickoff_at AND o.observed_at<=statement_timestamp()
                AND snap.status='validated'
            ORDER BY coalesce(o.source_updated_at,o.observed_at) DESC,o.observed_at DESC,
                o.observation_id DESC LIMIT 1
        ) recovery ON fixture.status='FINISHED' AND fixture.result_score_basis='UNKNOWN'
        LEFT JOIN LATERAL (
            SELECT source_provider_code,source_snapshot_id,known_at
            FROM football.product_eligible_fixture_history_at(
                statement_timestamp(),ARRAY[fixture.fixture_id])
            WHERE (home_goals,away_goals)=(fixture.home_score,fixture.away_score)
                AND (home_team_id,away_team_id,kickoff_at)
                    =(fixture.home_team_id,fixture.away_team_id,fixture.kickoff_at)
        ) history ON fixture.status='FINISHED' AND fixture.result_score_basis='UNKNOWN'
        LEFT JOIN LATERAL (
            SELECT o.home_score AS ht_home_score,o.away_score AS ht_away_score
            FROM football.product_provider_fixture_observations o
            JOIN football.source_snapshots snap ON snap.id=o.source_snapshot_id
            WHERE o.canonical_fixture_id=fixture.fixture_id AND o.period='HT'
                AND o.home_score IS NOT NULL AND o.away_score IS NOT NULL
                AND snap.status='validated'
                AND NOT EXISTS (
                    SELECT 1 FROM football.product_provider_fixture_observations other
                    JOIN football.source_snapshots osnap ON osnap.id=other.source_snapshot_id
                    WHERE other.canonical_fixture_id=fixture.fixture_id AND other.period='HT'
                        AND other.home_score IS NOT NULL AND other.away_score IS NOT NULL
                        AND osnap.status='validated'
                        AND (other.home_score,other.away_score)
                            IS DISTINCT FROM (o.home_score,o.away_score)
                )
            ORDER BY coalesce(o.source_updated_at,o.observed_at) DESC,
                o.observed_at DESC,o.observation_id DESC LIMIT 1
        ) ht_obs ON fixture.fixture_id IS NOT NULL
        LEFT JOIN LATERAL (
            SELECT d.home_value::int,d.away_value::int
            FROM football.fixture_statistic_decisions d
            WHERE d.fixture_id=fixture.fixture_id AND d.metric='corners'
                AND d.period='FULL_MATCH' AND d.disposition IN ('ACCEPTED','SINGLE_SOURCE')
                AND d.home_value IS NOT NULL AND d.away_value IS NOT NULL
            ORDER BY d.decided_at DESC,d.decision_id DESC LIMIT 1
        ) stat_corners ON fixture.fixture_id IS NOT NULL
        LEFT JOIN LATERAL (
            SELECT d.home_value::int,d.away_value::int
            FROM football.fixture_statistic_decisions d
            WHERE d.fixture_id=fixture.fixture_id AND d.metric='yellow_cards'
                AND d.period='FULL_MATCH' AND d.disposition IN ('ACCEPTED','SINGLE_SOURCE')
                AND d.home_value IS NOT NULL AND d.away_value IS NOT NULL
            ORDER BY d.decided_at DESC,d.decision_id DESC LIMIT 1
        ) stat_yellow ON fixture.fixture_id IS NOT NULL
        LEFT JOIN LATERAL (
            SELECT d.home_value::int,d.away_value::int
            FROM football.fixture_statistic_decisions d
            WHERE d.fixture_id=fixture.fixture_id AND d.metric='red_cards'
                AND d.period='FULL_MATCH' AND d.disposition IN ('ACCEPTED','SINGLE_SOURCE')
                AND d.home_value IS NOT NULL AND d.away_value IS NOT NULL
            ORDER BY d.decided_at DESC,d.decision_id DESC LIMIT 1
        ) stat_red ON fixture.fixture_id IS NOT NULL
        WHERE ep.prediction_id=%s""",
        (prediction_id,),
    ).fetchone()
    assert row is not None
    if not row["date_reviewed"]:
        _, row["date_status"] = source_date_review(row)
    row["score_basis"] = row["canonical_score_basis"]
    if row["score_basis"] == "UNKNOWN" and (row["observed_regulation"] or row["history_provider"]):
        row["score_basis"] = "REGULATION_90"
    return row


def _verified_association(row: dict[str, Any]) -> bool:
    return row["native_fixture"] is True or (
        row["identity_status"] == "VERIFIED" and row["effective_match_status"] == "MATCHED"
    )


def _association(row: dict[str, Any]) -> str:
    if row["identity_conflict"]:
        return "IDENTITY_CONFLICT"
    if row["effective_match_status"] == "AMBIGUOUS":
        return "AMBIGUOUS_IDENTITY"
    if row["effective_match_status"] == "CONTEXTUAL":
        # External-only association; a provisional record has no qualified result yet.
        return (
            "CONTEXTUAL_MATCH"
            if row["identity_status"] == "VERIFIED"
            else "CONTEXTUAL_FIXTURE_PROVISIONAL"
        )
    if row["native_fixture"]:
        return "VERIFIED_PROVIDER_ONLY"
    if _verified_association(row):
        return "VERIFIED_CANONICAL"
    return "PROVIDER_FIXTURE_UNVERIFIED" if row["native_provider"] else "FIXTURE_IDENTITY"


def _evaluate_outcome(row: dict[str, Any]) -> SettlementOutcome:
    association = _association(row)
    if association not in SETTLEABLE_ASSOCIATIONS:
        return SettlementOutcome("PENDING", "PENDING_RESULT", association)
    if row["date_status"] not in ("VERIFIED", "NOT_APPLICABLE"):
        return SettlementOutcome("PENDING", "PENDING_RESULT", "SOURCE_DATE")
    if row["result_conflict"] and row["fixture_status"] == "FINISHED":
        return SettlementOutcome("PENDING", "PENDING_RESULT", "RESULT_CONFLICT")
    data = MatchSettlementData(
        fixture_status=row["fixture_status"],
        score_basis=row["score_basis"],
        home_goals=row["home_score"],
        away_goals=row["away_score"],
        ht_home_goals=row.get("ht_home_score"),
        ht_away_goals=row.get("ht_away_score"),
        home_corners=row.get("home_corners"),
        away_corners=row.get("away_corners"),
        home_yellow_cards=row.get("home_yellow_cards"),
        away_yellow_cards=row.get("away_yellow_cards"),
        home_red_cards=row.get("home_red_cards"),
        away_red_cards=row.get("away_red_cards"),
    )
    return settle_market(row["market"], row["selection"], data)


def _evaluate(row: dict[str, Any]) -> tuple[str, str | None]:
    outcome = _evaluate_outcome(row)
    return outcome.state, outcome.blocker


def _association_evidence(row: dict[str, Any]) -> dict[str, Any]:
    """How the fixture was associated and whether the result may count prospectively."""
    if row["context_match_id"] is None:
        basis = "VERIFIED" if _verified_association(row) else None
        decided_at = row["binding_decided_at"] if row["binding_method"] else None
        reviewed = row["binding_method"] == "REVIEWED_VERIFIED_PROVIDER_ID"
    else:
        basis = "CONTEXTUAL_" + row["context_basis"]
        decided_at = row["context_decided_at"]
        reviewed = row["context_basis"] == "REVIEW"
    return {
        "association_basis": basis,
        "context_match_id": str(row["context_match_id"]) if row["context_match_id"] else None,
        "policy_version": row["policy_version"],
        "evaluation": _evaluation(row, basis, reviewed, decided_at),
    }


def _evaluation(
    row: dict[str, Any], basis: str | None, reviewed: bool, decided_at: datetime | None
) -> str | None:
    """PROSPECTIVE only for a pre-kickoff capture with a verified source date.

    An outcome-blind policy match may be made after kickoff. A human review after
    kickoff could see the result, so it is retrospective, as for reviewed bindings.
    """
    if basis is None or row["kickoff_at"] is None:
        return None
    prospective = (
        not row.get("context_historical_recovery")
        and row["date_status"] in ("VERIFIED", "NOT_APPLICABLE")
        and row["collected_at"] < row["kickoff_at"]
        and not (reviewed and decided_at is not None and decided_at >= row["kickoff_at"])
    )
    return "PROSPECTIVE" if prospective else "RETROSPECTIVE"


def _latest_result(cursor: Cursor[dict[str, Any]], prediction_id: UUID) -> dict[str, Any] | None:
    return cursor.execute(
        "SELECT * FROM football.external_prediction_latest_results WHERE prediction_id=%s",
        (prediction_id,),
    ).fetchone()


def _accepted_final(cursor: Cursor[dict[str, Any]], prediction_id: UUID) -> dict[str, Any] | None:
    return cursor.execute(
        """SELECT accepted.*,football.external_settlement_accepted_fixture(
            accepted.prediction_id,accepted.evidence,accepted.settled_at,prediction.fixture_id
        ) AS accepted_fixture_id
        FROM football.external_prediction_accepted_results accepted
        JOIN football.external_predictions prediction USING (prediction_id)
        WHERE prediction_id=%s""",
        (prediction_id,),
    ).fetchone()


def _verify_final(
    cursor: Cursor[dict[str, Any]],
    accepted: dict[str, Any],
    row: dict[str, Any],
    state: str,
    reason: str | None,
) -> tuple[str, str | None, dict[str, Any] | None]:
    unchanged = "ALREADY_VOIDED" if accepted["settlement_state"] == "VOID" else "ALREADY_SETTLED"
    accepted_fixture = accepted["accepted_fixture_id"]
    current_fixture = row["result_fixture_id"]
    if (
        accepted_fixture is not None
        and current_fixture is not None
        and accepted_fixture != str(current_fixture)
    ):
        return "FINALIZED_NEEDS_REVIEW", "SETTLEMENT_FIXTURE_CHANGED", None
    if reason is not None:
        return unchanged, reason, None
    if state == accepted["settlement_state"]:
        return unchanged, None, None
    if state == "VOID":
        return "FINALIZED_NEEDS_REVIEW", "TERMINAL_STATUS_CHANGE", None
    evidence = cursor.execute(
        """SELECT football.external_settlement_correction_source(%s,%s,%s::smallint,%s::smallint)
            AS snapshot_id""",
        (
            accepted["prediction_id"],
            accepted["result_revision_id"],
            row["home_score"],
            row["away_score"],
        ),
    ).fetchone()
    if evidence is None or evidence["snapshot_id"] is None:
        return "FINALIZED_NEEDS_REVIEW", "CANONICAL_CORRECTION_UNVERIFIED", None
    return (
        "CORRECTED",
        None,
        {
            "accepted_result_revision_id": str(accepted["result_revision_id"]),
            "previous_state": accepted["settlement_state"],
            "previous_score": [accepted["home_score"], accepted["away_score"]],
            "previous_score_basis": accepted["score_basis"],
            "source_snapshot_id": str(evidence["snapshot_id"]),
            "reason": "QUALIFIED_RESULT_CORRECTION",
        },
    )


def _append_settlement(
    cursor: Cursor[dict[str, Any]],
    prediction_id: UUID,
    requested_at: datetime,
    row: dict[str, Any],
    state: str,
    reason: str | None,
    previous: dict[str, Any] | None,
    correction: dict[str, Any] | None,
) -> int:
    outcome = _evaluate_outcome(row)
    fingerprint = sha256_json(
        {
            **{
                key: row[key]
                for key in (
                    "market",
                    "selection",
                    "date_status",
                    "fixture_status",
                    "identity_status",
                    "home_score",
                    "away_score",
                    "score_basis",
                )
            },
            "binding_id": str(row["binding_id"]) if row["binding_id"] else None,
            "settlement_state": state,
            "settlement_detail": outcome.detail,
        }
        | ({"blocker": reason} if reason else {})
        | (
            {"context_fixture_id": str(row["context_fixture_id"])}
            if row["context_fixture_id"]
            else {}
        )
        | ({"native_match_id": row["native_match_id"]} if row["native_fixture"] else {})
    )
    if previous and previous["evidence"].get("result_fingerprint") == fingerprint:
        return 0
    predecessor = str(previous["result_revision_id"]) if previous else None
    sequence = (previous["revision_sequence"] or 0) + 1 if previous else 1
    semantic = sha256_json(
        {
            "prediction_id": str(prediction_id),
            "result_fingerprint": fingerprint,
            "predecessor": predecessor,
        }
    )
    cursor.execute(
        """INSERT INTO football.external_prediction_result_revisions
        (prediction_id,semantic_sha256,settlement_state,fixture_status,home_score,away_score,
         score_basis,provider_code,provider_updated_at,evidence,settled_at,
         revision_sequence,previous_result_revision_id)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,clock_timestamp(),%s,%s)""",
        (
            prediction_id,
            semantic,
            state,
            row["fixture_status"],
            row["home_score"],
            row["away_score"],
            row["score_basis"] if row["fixture_status"] == "FINISHED" else "NOT_SETTLED",
            row["provider_code"],
            row["provider_updated_at"],
            json.dumps(
                {
                    "market": row["market"],
                    "selection": row["selection"],
                    "result_fingerprint": fingerprint,
                    "requested_at": requested_at.isoformat(),
                    "previous_result_revision_id": predecessor,
                    "date_status": row["date_status"],
                    "blocker": reason,
                    "canonical_score_basis": row["canonical_score_basis"],
                    "recovery_snapshot_id": row["recovery_snapshot_id"],
                    "native_snapshot_id": row["native_snapshot_id"],
                    "native_match_id": row["native_match_id"],
                    "result_fixture_id": str(row["result_fixture_id"])
                    if row["result_fixture_id"]
                    else None,
                    "fixture_association": _association(row),
                    "settlement_detail": outcome.detail,
                    "settlement_period": outcome.period,
                    **(
                        {"stake_return_factor": outcome.stake_return_factor}
                        if outcome.stake_return_factor is not None
                        else {}
                    ),
                    **({"correction": correction} if correction else {}),
                    **_association_evidence(row),
                },
                sort_keys=True,
            ),
            sequence,
            predecessor,
        ),
    )
    if state in ("WON", "LOST"):
        cursor.execute(
            """INSERT INTO football.external_prediction_results
            (prediction_id,correct,settled_at)
            VALUES(%s,%s,clock_timestamp()) ON CONFLICT(prediction_id) DO NOTHING""",
            (prediction_id, state == "WON"),
        )
    return 1
