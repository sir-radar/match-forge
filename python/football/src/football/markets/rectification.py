"""Centralized market rectification, alias overrides, and provider coverage."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from football.markets.interpreter import normalize_market_text
from football.markets.taxonomy import get_market_spec

_ALLOWED_BASES = frozenset({"AUTO_TAXONOMY", "ALIAS_OVERRIDE", "ADMIN_RECTIFICATION"})


class ImmutableMarketResolutionError(ValueError):
    """Raised when attempting to overwrite an approved immutable market resolution."""


@dataclass(frozen=True, slots=True)
class ProviderCoverageSummary:
    source_code: str
    total_predictions: int
    recognized_predictions: int
    unmapped_predictions: int
    recognition_rate: float
    unknown_labels: tuple[dict[str, Any], ...]


def load_active_alias_overrides(connection: Any) -> dict[str, tuple[str, str]]:
    """Load active centralized market alias overrides from PostgreSQL."""
    with connection.cursor() as cursor:
        rows = cursor.execute(
            """
            SELECT normalized_key, provider_code, canonical_market_id, canonical_selection
            FROM football.market_alias_overrides
            WHERE active AND action = 'MAP'
            """
        ).fetchall()
    overrides: dict[str, tuple[str, str]] = {}
    for normalized_key, provider_code, market_id, selection in rows:
        key = f"{provider_code}:{normalized_key}" if provider_code else normalized_key
        overrides[key] = (market_id, selection)
    return overrides


def record_alias_override(
    connection: Any,
    *,
    raw_label: str,
    canonical_market_id: str,
    canonical_selection: str,
    reason: str,
    provider_code: str | None = None,
    actor: str = "admin",
    action: str = "MAP",
) -> UUID:
    """Append a centralized market alias override and deactivate any prior version."""
    if not raw_label.strip() or not reason.strip() or not canonical_selection.strip():
        raise ValueError("raw_label, canonical_selection, and reason are required")
    if get_market_spec(canonical_market_id) is None:
        raise ValueError(f"Unknown canonical_market_id: {canonical_market_id}")
    if action not in {"MAP", "REJECT_UNSUPPORTED"}:
        raise ValueError(f"Unsupported override action: {action}")

    normalized = normalize_market_text(raw_label)
    with connection.cursor() as cursor:
        previous = cursor.execute(
            """
            SELECT override_id
            FROM football.market_alias_overrides
            WHERE active
              AND normalized_key = %s
              AND COALESCE(provider_code, '') = COALESCE(%s, '')
            LIMIT 1
            """,
            (normalized, provider_code),
        ).fetchone()
        previous_id = previous[0] if previous else None
        if previous_id is not None:
            cursor.execute(
                "UPDATE football.market_alias_overrides SET active = false WHERE override_id = %s",
                (previous_id,),
            )
        inserted = cursor.execute(
            """
            INSERT INTO football.market_alias_overrides (
                raw_label, normalized_key, provider_code,
                canonical_market_id, canonical_selection,
                action, reason, actor, previous_override_id, active
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, true)
            RETURNING override_id
            """,
            (
                raw_label.strip(),
                normalized,
                provider_code,
                canonical_market_id,
                canonical_selection.strip(),
                action,
                reason.strip(),
                actor.strip() or "admin",
                previous_id,
            ),
        ).fetchone()
    assert inserted is not None
    return inserted[0]  # type: ignore[no-any-return]


def record_prediction_market_resolution(
    connection: Any,
    *,
    prediction_id: UUID,
    canonical_market_id: str,
    canonical_selection: str,
    basis: str,
    reason: str,
    approved_immutable: bool = False,
    force_governed_override: bool = False,
    evidence: dict[str, Any] | None = None,
) -> UUID | None:
    """Append a governed market resolution for an existing external prediction."""
    if basis not in _ALLOWED_BASES:
        raise ValueError(f"Invalid resolution basis: {basis}")
    if not reason.strip():
        raise ValueError("Market resolution requires a non-empty reason")
    if canonical_market_id != "UNMAPPED" and get_market_spec(canonical_market_id) is None:
        raise ValueError(f"Unknown canonical_market_id: {canonical_market_id}")

    with connection.cursor(row_factory=dict_row) as cursor:
        ep = cursor.execute(
            "SELECT market, selection FROM football.external_predictions WHERE prediction_id = %s",
            (prediction_id,),
        ).fetchone()
        if ep is None:
            raise ValueError(f"Unknown prediction_id: {prediction_id}")
        latest = cursor.execute(
            """
            SELECT resolution_id, canonical_market_id, canonical_selection, approved_immutable
            FROM football.external_prediction_market_resolutions
            WHERE prediction_id = %s
            ORDER BY decided_at DESC, resolution_id DESC
            LIMIT 1
            """,
            (prediction_id,),
        ).fetchone()
        if latest is not None:
            if (
                latest["canonical_market_id"] == canonical_market_id
                and latest["canonical_selection"] == canonical_selection
                and latest["approved_immutable"] == approved_immutable
            ):
                return None
            if latest["approved_immutable"] and not force_governed_override:
                raise ImmutableMarketResolutionError(
                    f"Prediction {prediction_id} has an approved immutable market mapping"
                )
        inserted = cursor.execute(
            """
            INSERT INTO football.external_prediction_market_resolutions (
                prediction_id, previous_resolution_id,
                original_market, original_selection,
                canonical_market_id, canonical_selection,
                basis, approved_immutable, reason, evidence
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            RETURNING resolution_id
            """,
            (
                prediction_id,
                latest["resolution_id"] if latest else None,
                ep["market"],
                ep["selection"],
                canonical_market_id,
                canonical_selection,
                basis,
                approved_immutable,
                reason.strip(),
                json.dumps(evidence or {}, sort_keys=True),
            ),
        ).fetchone()
        cursor.execute("SELECT football.enqueue_external_prediction_refresh(%s)", (prediction_id,))
    assert inserted is not None
    return inserted["resolution_id"]  # type: ignore[no-any-return]


def provider_market_coverage_report(connection: Any) -> list[ProviderCoverageSummary]:
    """Compute per-provider market recognition coverage and unknown labels."""
    with connection.cursor(row_factory=dict_row) as cursor:
        totals = cursor.execute(
            """
            SELECT source_code,
                   count(*)::int AS total,
                   count(*) FILTER (WHERE market <> 'UNMAPPED')::int AS recognized,
                   count(*) FILTER (WHERE market = 'UNMAPPED')::int AS unmapped
            FROM football.external_prediction_effective
            GROUP BY source_code
            ORDER BY source_code
            """
        ).fetchall()
        unknown_rows = cursor.execute(
            """
            SELECT ep.source_code,
                   ep.selection AS raw_label,
                   count(*)::int AS occurrences
            FROM football.external_prediction_effective ep
            WHERE ep.market = 'UNMAPPED'
            GROUP BY ep.source_code, ep.selection
            ORDER BY ep.source_code, occurrences DESC, ep.selection
            """
        ).fetchall()

    by_source: dict[str, list[dict[str, Any]]] = {}
    for row in unknown_rows:
        by_source.setdefault(row["source_code"], []).append(
            {"raw_label": row["raw_label"], "occurrences": row["occurrences"]}
        )

    summaries: list[ProviderCoverageSummary] = []
    for row in totals:
        total = row["total"]
        recognized = row["recognized"]
        rate = (recognized / total) if total > 0 else 0.0
        summaries.append(
            ProviderCoverageSummary(
                source_code=row["source_code"],
                total_predictions=total,
                recognized_predictions=recognized,
                unmapped_predictions=row["unmapped"],
                recognition_rate=round(rate, 4),
                unknown_labels=tuple(by_source.get(row["source_code"], ())),
            )
        )
    return summaries
