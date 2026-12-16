"""Shared provider materialization and historical backfill for scoreline-derived markets."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row

from football.markets.scoreline_derivation import (
    PROVENANCE_PROVIDER_NATIVE,
    PROVENANCE_SCORELINE_DERIVED,
    derive_scoreline_markets,
    market_slot,
)
from football.product.external_predictions import ImportedPrediction, retain_predictions

_SCORE_SELECTION_RE = re.compile(r"^SCORE_(\d+)_(\d+)$")


def is_scoreline_derived(row: ImportedPrediction) -> bool:
    """Return True if the prediction was deterministically derived from a scoreline."""
    return (
        isinstance(row.provider_metadata, Mapping)
        and row.provider_metadata.get("provenance") == PROVENANCE_SCORELINE_DERIVED
    )


def parse_correct_score_selection(selection: str) -> tuple[int, int] | None:
    """Extract (home_goals, away_goals) from a canonical SCORE_<h>_<a> selection."""
    if match := _SCORE_SELECTION_RE.fullmatch(selection.strip()):
        return int(match[1]), int(match[2])
    return None


def materialize_scoreline_derived_predictions(
    source_prediction: ImportedPrediction,
    home_goals: int,
    away_goals: int,
    *,
    provider_name: str,
    existing_native: Sequence[ImportedPrediction] = (),
    preserved_metadata_keys: Sequence[str] = (),
) -> tuple[ImportedPrediction, list[ImportedPrediction]]:
    """Materialize derived ImportedPrediction records from a native scoreline prediction.

    Native predictions always take precedence over derived selections:
    - Matching native selections are retained as native without emitting duplicates.
    - Conflicting native selections are preserved intact and recorded under
      ``derived_conflicts`` on the returned source prediction's ``provider_metadata``.
    - Odds, bookmaker, ``scenario_prob_pct``, and ``card_probabilities`` are never
      copied onto derived records.
    """
    derivation = derive_scoreline_markets(home_goals, away_goals)
    score_text = f"{home_goals}-{away_goals}"

    native_by_slot: dict[tuple[str, str], ImportedPrediction] = {}
    for native_row in existing_native:
        if is_scoreline_derived(native_row):
            continue
        key = (native_row.market, market_slot(native_row.market, native_row.selection))
        native_by_slot.setdefault(key, native_row)

    source_meta = dict(source_prediction.provider_metadata or {})
    base_meta: dict[str, Any] = {
        k: source_meta[k]
        for k in preserved_metadata_keys
        if k in source_meta and source_meta[k] is not None
    }

    derived_rows: list[ImportedPrediction] = []
    conflicts: list[dict[str, str]] = []
    for item in derivation.selections:
        key = (item.market_id, item.sub_market_key)
        native_match = native_by_slot.get(key)
        if native_match is not None:
            if native_match.selection != item.selection:
                conflicts.append(
                    {
                        "market": item.market_id,
                        "slot": item.sub_market_key,
                        "derived_selection": item.selection,
                        "native_selection": native_match.selection,
                    }
                )
            continue

        derived_meta: dict[str, Any] = {
            **base_meta,
            "provenance": PROVENANCE_SCORELINE_DERIVED,
            "derivation_method": item.derivation_method,
            "derivation_version": item.derivation_version,
            "derived_from_market": "CORRECT_SCORE",
            "derived_from_selection": f"SCORE_{home_goals}_{away_goals}",
            "predicted_scoreline": score_text,
            "source_provider": provider_name,
        }
        derived_rows.append(
            ImportedPrediction(
                source_page=source_prediction.source_page,
                prediction_date=source_prediction.prediction_date,
                original_date_text=source_prediction.original_date_text,
                competition=source_prediction.competition,
                home_team=source_prediction.home_team,
                away_team=source_prediction.away_team,
                market=item.market_id,
                selection=item.selection,
                kickoff_at=source_prediction.kickoff_at,
                source_timezone=source_prediction.source_timezone,
                provider_code=source_prediction.provider_code,
                provider_fixture_id=source_prediction.provider_fixture_id,
                fixture_reference_url=source_prediction.fixture_reference_url,
                source_kickoff_text=source_prediction.source_kickoff_text,
                conflicting_fixture_references=source_prediction.conflicting_fixture_references,
                original_selection=f"Derived from {score_text}",
                source_odds=None,
                source_bookmaker=None,
                source_published_at=source_prediction.source_published_at,
                provider_metadata=derived_meta,
            )
        )

    updated_meta = {**source_meta, "provenance": PROVENANCE_PROVIDER_NATIVE}
    if conflicts:
        updated_meta["derived_conflicts"] = conflicts
    updated_source = replace(source_prediction, provider_metadata=updated_meta)
    return updated_source, derived_rows


def backfill_scoreline_derived_predictions(
    connection: Connection[Any],
    *,
    source_codes: Sequence[str] = ("btfstats", "predictz"),
    limit: int = 500,
    dry_run: bool = True,
) -> dict[str, int]:
    """Idempotently backfill missing derived markets from persisted CORRECT_SCORE rows."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    counts = {
        "inspected_correct_scores": 0,
        "derived_candidates": 0,
        "already_existing": 0,
        "skipped_native_conflicts": 0,
        "inserted": 0,
    }
    with connection.cursor(row_factory=dict_row) as cursor:
        score_rows = cursor.execute(
            """
            SELECT ep.prediction_id, ep.source_code, ep.source_page, ep.prediction_date,
                   ep.original_date_text, ep.collected_at, ep.competition_text,
                   ep.home_team_text, ep.away_team_text, ep.selection,
                   ep.source_kickoff_at, ep.source_timezone, ep.provider_code,
                   ep.provider_fixture_id, raw_ep.source_published_at, raw_ep.provider_metadata,
                   ep.date_status
            FROM football.external_prediction_current ep
            JOIN football.external_predictions raw_ep ON raw_ep.prediction_id = ep.prediction_id
            WHERE ep.source_code = ANY(%s)
              AND ep.market = 'CORRECT_SCORE'
              AND coalesce(raw_ep.provider_metadata->>'provenance', 'PROVIDER_NATIVE') <> %s
            ORDER BY ep.prediction_date ASC, ep.collected_at ASC, ep.prediction_id ASC
            LIMIT %s
            """,
            (list(source_codes), PROVENANCE_SCORELINE_DERIVED, limit),
        ).fetchall()

        for row in score_rows:
            parsed = parse_correct_score_selection(str(row["selection"]))
            if parsed is None:
                continue
            counts["inspected_correct_scores"] += 1
            home_goals, away_goals = parsed
            source_code = str(row["source_code"])
            prediction_date: date = row["prediction_date"]
            collected_at: datetime = row["collected_at"]
            meta = dict(row["provider_metadata"] or {})

            existing_rows = cursor.execute(
                """
                SELECT ep.market, ep.selection, raw_ep.provider_metadata
                FROM football.external_prediction_current ep
                JOIN football.external_predictions raw_ep ON raw_ep.prediction_id = ep.prediction_id
                WHERE ep.source_code = %s
                  AND ep.prediction_date = %s
                  AND ep.competition_text = %s
                  AND ep.home_team_text = %s
                  AND ep.away_team_text = %s
                  AND ep.source_page = %s
                """,
                (
                    source_code,
                    prediction_date,
                    row["competition_text"],
                    row["home_team_text"],
                    row["away_team_text"],
                    row["source_page"],
                ),
            ).fetchall()

            existing_native: list[ImportedPrediction] = []
            existing_derived_keys: set[tuple[str, str]] = set()
            for ex in existing_rows:
                ex_meta = ex["provider_metadata"] or {}
                ex_market = str(ex["market"])
                ex_selection = str(ex["selection"])
                if ex_meta.get("provenance") == PROVENANCE_SCORELINE_DERIVED:
                    existing_derived_keys.add((ex_market, ex_selection))
                else:
                    existing_native.append(
                        ImportedPrediction(
                            source_page=str(row["source_page"]),
                            prediction_date=prediction_date,
                            original_date_text=str(row["original_date_text"]),
                            competition=str(row["competition_text"]),
                            home_team=str(row["home_team_text"]),
                            away_team=str(row["away_team_text"]),
                            market=ex_market,
                            selection=ex_selection,
                            provider_code=row["provider_code"],
                            provider_fixture_id=row["provider_fixture_id"],
                            provider_metadata=ex_meta,
                        )
                    )

            source_pred = ImportedPrediction(
                source_page=str(row["source_page"]),
                prediction_date=prediction_date,
                original_date_text=str(row["original_date_text"]),
                competition=str(row["competition_text"]),
                home_team=str(row["home_team_text"]),
                away_team=str(row["away_team_text"]),
                market="CORRECT_SCORE",
                selection=str(row["selection"]),
                kickoff_at=row["source_kickoff_at"],
                source_timezone=row["source_timezone"],
                provider_code=row["provider_code"],
                provider_fixture_id=row["provider_fixture_id"],
                source_published_at=row["source_published_at"],
                provider_metadata=meta,
            )
            updated_source, derived_rows = materialize_scoreline_derived_predictions(
                source_pred,
                home_goals,
                away_goals,
                provider_name=source_code,
                existing_native=existing_native,
                preserved_metadata_keys=(
                    "provider_league_id",
                    "provider_home_id",
                    "provider_away_id",
                ),
            )
            counts["skipped_native_conflicts"] += len(
                (updated_source.provider_metadata or {}).get("derived_conflicts") or ()
            )
            pending: list[ImportedPrediction] = []
            for d_row in derived_rows:
                if (d_row.market, d_row.selection) in existing_derived_keys:
                    counts["already_existing"] += 1
                else:
                    pending.append(d_row)
            counts["derived_candidates"] += len(pending)
            if not dry_run and pending:
                pub = retain_predictions(
                    connection,
                    pending,
                    source_code=source_code,
                    collected_at=collected_at,
                    commit=True,
                    date_validated=row["date_status"] == "VERIFIED",
                )
                counts["inserted"] += pub.inserted
                counts["already_existing"] += pub.existing
    return counts
