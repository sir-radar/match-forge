"""Idempotent, restartable historical market recovery for external predictions."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from psycopg.rows import dict_row

from football.markets.interpreter import interpret_market
from football.markets.rectification import (
    load_active_alias_overrides,
    record_prediction_market_resolution,
)
from football.markets.taxonomy import get_market_spec


@dataclass(frozen=True, slots=True)
class MarketRecoveryReport:
    """Before-and-after summary of a historical external market recovery pass."""

    dry_run: bool
    total_examined: int
    previously_unknown: int
    newly_recognized: int
    newly_resolved: int
    reclassified_from_incorrect: int
    skipped_approved_immutable: int
    awaiting_additional_data: int
    still_unsupported: int
    settlement_counts: dict[str, int]
    by_source: dict[str, dict[str, int]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _load_recovery_candidates(connection: Any, source_code: str | None) -> list[dict[str, Any]]:
    with connection.cursor(row_factory=dict_row) as cursor:
        return list(
            cursor.execute(
                """
                SELECT ep.prediction_id,
                       ep.source_code,
                       ep.market,
                       ep.selection,
                       (
                           SELECT ce.original_selection
                           FROM football.external_prediction_capture_evidence ce
                           JOIN football.external_prediction_captures c USING (capture_id)
                           WHERE c.prediction_id = ep.prediction_id
                             AND ce.original_selection IS NOT NULL
                           ORDER BY c.observed_at DESC, ce.capture_id DESC
                           LIMIT 1
                       ) AS original_selection,
                       coalesce(res.approved_immutable, false) AS approved_immutable,
                       coalesce(curr.settlement_state, 'PENDING') AS settlement_state,
                       curr.evidence->>'blocker' AS blocker
                FROM football.external_prediction_effective ep
                LEFT JOIN LATERAL (
                    SELECT r.approved_immutable
                    FROM football.external_prediction_market_resolutions r
                    WHERE r.prediction_id = ep.prediction_id
                    ORDER BY r.decided_at DESC, r.resolution_id DESC
                    LIMIT 1
                ) res ON true
                LEFT JOIN football.external_prediction_current_results curr USING (prediction_id)
                WHERE (%(source)s::text IS NULL OR ep.source_code = %(source)s)
                ORDER BY ep.prediction_date, ep.prediction_id
                """,
                {"source": source_code},
            ).fetchall()
        )


_DATA_BLOCKERS = frozenset(
    {
        "HALF_TIME_SCORE_UNAVAILABLE",
        "STATISTIC_DATA_UNAVAILABLE",
        "QUALIFIED_SCORE_UNAVAILABLE",
        "MATCH_NOT_FINISHED",
        "EVENT_DATA_UNAVAILABLE",
    }
)


def _interpret_candidate(
    row: dict[str, Any],
    overrides: dict[str, tuple[str, str]],
) -> tuple[str, Any] | None:
    """Return (raw_label_used, MarketInterpretation) or None if already valid."""
    src = row["source_code"]
    orig = row.get("original_selection")
    sel = row["selection"]

    if row["market"] == "UNMAPPED":
        first = interpret_market(sel, provider_code=src, alias_overrides=overrides)
        if first.recognized:
            return sel, first
        if orig and orig != sel:
            second = interpret_market(orig, provider_code=src, alias_overrides=overrides)
            return orig, second
        return sel, first

    if get_market_spec(row["market"]) is None:
        raw = orig or sel
        return raw, interpret_market(raw, provider_code=src, alias_overrides=overrides)

    if orig:
        recheck = interpret_market(orig, provider_code=src, alias_overrides=overrides)
        if recheck.recognized and (recheck.market_id, recheck.selection) != (row["market"], sel):
            return orig, recheck
    return None


def _apply_row_recovery(
    connection: Any,
    row: dict[str, Any],
    overrides: dict[str, tuple[str, str]],
    *,
    dry_run: bool,
) -> tuple[str, bool]:
    """Return (outcome_kind, newly_resolved_flag) for a single prediction row."""
    if row["approved_immutable"]:
        return "SKIPPED_IMMUTABLE", False

    candidate = _interpret_candidate(row, overrides)
    if candidate is None:
        return "UNCHANGED", False

    raw_label, interpreted = candidate
    if not interpreted.recognized:
        return "STILL_UNSUPPORTED", False

    if (interpreted.market_id, interpreted.selection) == (row["market"], row["selection"]):
        return "UNCHANGED", False

    kind = "NEWLY_RECOGNIZED" if row["market"] == "UNMAPPED" else "RECLASSIFIED"
    if dry_run:
        return kind, False

    basis = "ALIAS_OVERRIDE" if interpreted.matched_rule == "override" else "AUTO_TAXONOMY"
    res_id = record_prediction_market_resolution(
        connection,
        prediction_id=row["prediction_id"],
        canonical_market_id=interpreted.market_id,
        canonical_selection=interpreted.selection,
        basis=basis,
        reason=f"Historical recovery via {interpreted.matched_rule}",
        evidence={
            "raw_label": raw_label,
            "matched_rule": interpreted.matched_rule,
        },
    )
    return kind, res_id is not None


def _accumulate_row_stats(
    row: dict[str, Any],
    kind: str,
    resolved: bool,
    counters: dict[str, int],
    settlement_counts: dict[str, int],
    by_source: dict[str, dict[str, int]],
) -> None:
    src_stats = by_source.setdefault(
        row["source_code"],
        {"examined": 0, "previously_unknown": 0, "newly_recognized": 0, "still_unsupported": 0},
    )
    src_stats["examined"] += 1

    state = row["settlement_state"]
    if state in settlement_counts:
        settlement_counts[state] += 1
    if row["blocker"] in _DATA_BLOCKERS:
        counters["awaiting_data"] += 1
    if row["market"] == "UNMAPPED" or row["blocker"] == "UNSUPPORTED_MARKET":
        counters["previously_unknown"] += 1
        src_stats["previously_unknown"] += 1

    kind_key = {
        "SKIPPED_IMMUTABLE": "skipped_immutable",
        "STILL_UNSUPPORTED": "still_unsupported",
        "NEWLY_RECOGNIZED": "newly_recognized",
        "RECLASSIFIED": "reclassified",
    }.get(kind)
    if kind_key is not None:
        counters[kind_key] += 1
    if kind == "STILL_UNSUPPORTED":
        src_stats["still_unsupported"] += 1
    elif kind == "NEWLY_RECOGNIZED":
        src_stats["newly_recognized"] += 1
    if resolved:
        counters["newly_resolved"] += 1


def recover_historical_external_markets(
    connection: Any,
    *,
    source_code: str | None = None,
    dry_run: bool = True,
    batch_size: int = 256,
) -> MarketRecoveryReport:
    """Re-evaluate historical external predictions using the central market authority.

    - Never mutates ``football.external_predictions`` or creates duplicates.
    - Preserves ``approved_immutable`` resolutions.
    - Leaves genuinely unsupported labels as ``UNMAPPED``.
    - Appends governed resolutions to ``football.external_prediction_market_resolutions``
      and enqueues settlement refresh when ``dry_run=False``.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")

    overrides = load_active_alias_overrides(connection)
    rows = _load_recovery_candidates(connection, source_code)

    counters = {
        "previously_unknown": 0,
        "newly_recognized": 0,
        "newly_resolved": 0,
        "reclassified": 0,
        "skipped_immutable": 0,
        "awaiting_data": 0,
        "still_unsupported": 0,
    }
    settlement_counts = {"WON": 0, "LOST": 0, "VOID": 0, "PENDING": 0}
    by_source: dict[str, dict[str, int]] = {}

    for idx, row in enumerate(rows):
        kind, resolved = _apply_row_recovery(connection, row, overrides, dry_run=dry_run)
        _accumulate_row_stats(row, kind, resolved, counters, settlement_counts, by_source)
        if not dry_run and (idx + 1) % batch_size == 0 and not connection.autocommit:
            connection.commit()

    if not dry_run and not connection.autocommit:
        connection.commit()

    return MarketRecoveryReport(
        dry_run=dry_run,
        total_examined=len(rows),
        previously_unknown=counters["previously_unknown"],
        newly_recognized=counters["newly_recognized"],
        newly_resolved=counters["newly_resolved"],
        reclassified_from_incorrect=counters["reclassified"],
        skipped_approved_immutable=counters["skipped_immutable"],
        awaiting_additional_data=counters["awaiting_data"],
        still_unsupported=counters["still_unsupported"],
        settlement_counts=settlement_counts,
        by_source=by_source,
    )
