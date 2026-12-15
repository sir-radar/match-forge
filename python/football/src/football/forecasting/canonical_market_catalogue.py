"""Authoritative canonical market catalogue across all MatchForge registries.

Synthesizes MatchForge's existing market sources without maintaining a separate
manual market list:
- ``market_projection.score_markets()``: the 28 production-served full-time
  regulation markets projected from the Champion score distribution.
- ``market_catalogue.market_catalogue()``: all 81 statistical target
  definitions (goals, periods, corners, cards, team stats, players, joint).
- ``market_coverage.COVERAGE``: bookmaker-recognisable market aliases and
  readiness statuses (including 31 coverage-only recognized markets).
- ``product.domain``: external prediction normalization & settlement support.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any

from football.forecasting.market_catalogue import MarketDefinition, market_catalogue
from football.forecasting.market_projection import Market as ProjectedMarket
from football.forecasting.market_projection import score_markets
from football.forecasting.runtime_models import CURRENT_CHAMPION_ID
from football.markets.taxonomy import (
    EXTERNAL_RECOGNITION_MARKETS,
    MARKET_SPECS,
    market_aliases_map,
)
from football.markets.taxonomy import (
    EXTERNAL_SETTLEMENT_MARKETS as _TAXONOMY_SETTLEMENT_MARKETS,
)
from football.product.market_coverage import COVERAGE, CoverageEntry

EXTERNAL_NORMALIZATION_MARKETS = EXTERNAL_RECOGNITION_MARKETS
EXTERNAL_SETTLEMENT_MARKETS = _TAXONOMY_SETTLEMENT_MARKETS

_EXTERNAL_ALIASES: dict[str, tuple[str, ...]] = market_aliases_map()

_KNOWN_INCONSISTENCIES: dict[str, tuple[str, ...]] = {
    "RESULT_1X2": (
        "Projection uses HOME/DRAW/AWAY selection keys while external predictions "
        "use HOME_WIN/DRAW/AWAY_WIN.",
    ),
    "DOUBLE_CHANCE": ("Projection uses AWAY_OR_DRAW while external predictions use DRAW_OR_AWAY.",),
    "BTTS": (
        "Projection uses YES/NO while external normalization only maps BTTS_YES "
        "(BTTS_NO / NG is unmapped).",
    ),
    "TOTAL_GOALS": (
        "External normalization & reliability only support lines 1.5, 2.5, and 3.5; "
        "projection supports 0.5-6.5 and Asian lines.",
    ),
    "CORRECT_SCORE": (
        "External predictions settle CORRECT_SCORE but _selection_probability() "
        "does not compare it against score_matrix.",
    ),
}

_COVERAGE_FAMILY_TO_CATEGORY: dict[str, str] = {
    "A": "GOAL_TIMING",
    "B": "GOAL_TIMING",
    "C": "CORRECT_SCORE",
    "D": "COMBINED",
    "E": "PERIODS",
    "F": "GOAL_TIMING",
    "G": "CORNERS",
    "H": "CARDS",
    "I": "TEAM_STATISTICS",
    "J": "PLAYERS",
    "K": "KNOCKOUT_LIVE",
    "L": "JOINT",
}


@dataclass(frozen=True, slots=True)
class CanonicalMarketEntry:
    """Single canonical market definition in the MatchForge catalogue."""

    market_id: str
    display_name: str
    category: str
    aliases: tuple[str, ...]
    prediction_enabled: bool
    support_status: str
    external_normalization_supported: bool
    settlement_supported: bool
    producing_models: tuple[str, ...]
    deprecated: bool = False
    inconsistencies: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["aliases"] = list(self.aliases)
        payload["producing_models"] = list(self.producing_models)
        payload["inconsistencies"] = list(self.inconsistencies)
        return payload


def _humanize_market_id(market_id: str) -> str:
    special = {
        "RESULT_1X2": "Match Result (1X2)",
        "BTTS": "Both Teams to Score (BTTS)",
        "HT_FT": "Half-Time / Full-Time",
    }
    if market_id in special:
        return special[market_id]
    return market_id.replace("_", " ").title()


def _merge_aliases(*groups: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    seen: dict[str, str] = {}
    for group in groups:
        for raw in group:
            cleaned = raw.strip()
            if not cleaned:
                continue
            key = cleaned.casefold()
            if key not in seen:
                seen[key] = cleaned
    return tuple(seen.values())


def _support_status_from_coverage(entry: CoverageEntry | None) -> str:
    if entry is None or entry.status is None:
        return "RECOGNIZED_ONLY"
    mapping = {
        "RESEARCH_REQUIRED": "RESEARCH_ONLY",
        "DATA_COLLECTION_REQUIRED": "DATA_COLLECTION_REQUIRED",
        "INSUFFICIENT_PLAYER_DATA": "INSUFFICIENT_PLAYER_DATA",
        "SEMANTIC_MISMATCH": "SEMANTIC_MISMATCH",
    }
    return mapping.get(entry.status.value, "RECOGNIZED_ONLY")


def _coverage_index() -> tuple[dict[str, list[CoverageEntry]], list[CoverageEntry]]:
    by_target: dict[str, list[CoverageEntry]] = {}
    unmapped: list[CoverageEntry] = []
    for entry in COVERAGE:
        target = entry.projection or entry.catalogue
        if target:
            by_target.setdefault(target, []).append(entry)
        else:
            unmapped.append(entry)
    return by_target, unmapped


def _projected_index() -> dict[str, list[ProjectedMarket]]:
    grouped: dict[str, list[ProjectedMarket]] = {}
    for market in score_markets():
        grouped.setdefault(market.market_id, []).append(market)
    return grouped


def _display_name_for_definition(
    definition: MarketDefinition,
    projected: list[ProjectedMarket],
    cov_entries: list[CoverageEntry],
) -> str:
    if definition.market_id == "RESULT_1X2":
        return "Match Result (1X2)"
    if definition.market_id == "BTTS":
        return "Both Teams to Score (BTTS)"
    if len(projected) == 1:
        return projected[0].label
    if cov_entries:
        return cov_entries[0].label
    return _humanize_market_id(definition.market_id)


def _category_for_definition(
    definition: MarketDefinition,
    projected: list[ProjectedMarket],
) -> str:
    if projected:
        return projected[0].group
    return definition.group


SUPPORTED_TOTAL_GOAL_LINES: tuple[str, ...] = ("1.5", "2.5", "3.5", "4.5", "5.5")

_TOTAL_GOAL_LINE_EXTERNAL: frozenset[str] = frozenset({"1.5", "2.5", "3.5"})

_TOTAL_GOAL_LINE_ALIASES: dict[str, tuple[str, ...]] = {
    "1.5": (
        "O/U 1.5",
        "Over/Under 1.5",
        "Total Goals 1.5",
        "over 1.5",
        "under 1.5",
        "ov1.5",
        "o1.5",
        "+1.5",
        "u1.5",
        "-1.5",
    ),
    "2.5": (
        "O/U 2.5",
        "Over/Under 2.5",
        "Total Goals 2.5",
        "over 2.5",
        "under 2.5",
        "ov2.5",
        "o2.5",
        "+2.5",
        "u2.5",
        "-2.5",
    ),
    "3.5": (
        "O/U 3.5",
        "Over/Under 3.5",
        "Total Goals 3.5",
        "over 3.5",
        "under 3.5",
        "ov3.5",
        "o3.5",
        "+3.5",
        "u3.5",
        "-3.5",
    ),
    "4.5": (
        "O/U 4.5",
        "Over/Under 4.5",
        "Total Goals 4.5",
        "over 4.5",
        "under 4.5",
        "ov4.5",
        "o4.5",
        "+4.5",
        "u4.5",
        "-4.5",
    ),
    "5.5": (
        "O/U 5.5",
        "Over/Under 5.5",
        "Total Goals 5.5",
        "over 5.5",
        "under 5.5",
        "ov5.5",
        "o5.5",
        "+5.5",
        "u5.5",
        "-5.5",
    ),
}


def _total_goal_line_entries(champion_models: tuple[str, ...]) -> list[CanonicalMarketEntry]:
    entries: list[CanonicalMarketEntry] = []
    for line in SUPPORTED_TOTAL_GOAL_LINES:
        suffix = line.replace(".", "_")
        ext_supported = line in _TOTAL_GOAL_LINE_EXTERNAL
        entries.append(
            CanonicalMarketEntry(
                market_id=f"TOTAL_GOALS_{suffix}",
                display_name=f"Over/Under {line} Goals",
                category="GOALS",
                aliases=_TOTAL_GOAL_LINE_ALIASES[line],
                prediction_enabled=True,
                support_status="PREDICTION_ENABLED",
                external_normalization_supported=ext_supported,
                settlement_supported=ext_supported,
                producing_models=champion_models,
                deprecated=False,
                inconsistencies=(),
            )
        )
    return entries


@lru_cache(maxsize=1)
def canonical_market_catalogue() -> tuple[CanonicalMarketEntry, ...]:
    """Return every canonical market recognized by MatchForge in deterministic order."""
    champion_models = (CURRENT_CHAMPION_ID,)
    projected_map = _projected_index()
    cov_by_target, cov_unmapped = _coverage_index()

    entries: list[CanonicalMarketEntry] = []
    seen_ids: set[str] = set()

    for definition in market_catalogue():
        market_id = definition.market_id
        seen_ids.add(market_id)
        if market_id == "TOTAL_GOALS":
            entries.append(
                CanonicalMarketEntry(
                    market_id="TOTAL_GOALS",
                    display_name="Over/Under",
                    category="GOALS",
                    aliases=("OVER_UNDER", "Over/Under", "Total goals", "O/U", "Goal line"),
                    prediction_enabled=False,
                    support_status="DEPRECATED",
                    external_normalization_supported=True,
                    settlement_supported=True,
                    producing_models=(),
                    deprecated=True,
                    inconsistencies=(
                        "Superseded by per-line canonical markets TOTAL_GOALS_1_5 through "
                        "TOTAL_GOALS_5_5; retained for historical alias and audit compatibility.",
                    ),
                )
            )
            for line_entry in _total_goal_line_entries(champion_models):
                seen_ids.add(line_entry.market_id)
                entries.append(line_entry)
            continue
        projected = projected_map.get(market_id, [])
        cov_entries = cov_by_target.get(market_id, [])
        prediction_enabled = bool(projected)
        support_status = (
            "PREDICTION_ENABLED"
            if prediction_enabled
            else _support_status_from_coverage(cov_entries[0] if cov_entries else None)
        )
        aliases = _merge_aliases(
            tuple(c.key for c in cov_entries if c.key != market_id),
            tuple(c.label for c in cov_entries),
            *(c.aliases for c in cov_entries),
            _EXTERNAL_ALIASES.get(market_id, ()),
        )
        entries.append(
            CanonicalMarketEntry(
                market_id=market_id,
                display_name=_display_name_for_definition(definition, projected, cov_entries),
                category=_category_for_definition(definition, projected),
                aliases=aliases,
                prediction_enabled=prediction_enabled,
                support_status=support_status,
                external_normalization_supported=market_id in EXTERNAL_NORMALIZATION_MARKETS,
                settlement_supported=market_id in EXTERNAL_SETTLEMENT_MARKETS,
                producing_models=champion_models if prediction_enabled else (),
                deprecated=False,
                inconsistencies=_KNOWN_INCONSISTENCIES.get(market_id, ()),
            )
        )

    for cov in cov_unmapped:
        market_id = cov.key
        if market_id in seen_ids:
            continue
        seen_ids.add(market_id)
        category = (
            "KNOCKOUT_LIVE"
            if market_id == "TO_QUALIFY"
            else _COVERAGE_FAMILY_TO_CATEGORY.get(cov.family, "RECOGNIZED_ONLY")
        )
        entries.append(
            CanonicalMarketEntry(
                market_id=market_id,
                display_name=cov.label,
                category=category,
                aliases=_merge_aliases(cov.aliases, _EXTERNAL_ALIASES.get(market_id, ())),
                prediction_enabled=False,
                support_status=_support_status_from_coverage(cov),
                external_normalization_supported=market_id in EXTERNAL_NORMALIZATION_MARKETS,
                settlement_supported=market_id in EXTERNAL_SETTLEMENT_MARKETS,
                producing_models=(),
                deprecated=False,
                inconsistencies=(
                    "Recognized in market_coverage.py only; no statistical target in "
                    "market_catalogue.py.",
                ),
            )
        )

    for spec in MARKET_SPECS:
        if spec.market_id in seen_ids:
            continue
        seen_ids.add(spec.market_id)
        entries.append(
            CanonicalMarketEntry(
                market_id=spec.market_id,
                display_name=spec.display_name,
                category=spec.category.value,
                aliases=_merge_aliases(spec.aliases),
                prediction_enabled=False,
                support_status="RECOGNIZED_ONLY",
                external_normalization_supported=spec.external_recognition_supported,
                settlement_supported=spec.external_settlement_supported,
                producing_models=(),
                deprecated=False,
                inconsistencies=(),
            )
        )

    return tuple(entries)


def catalogue_as_dicts() -> list[dict[str, Any]]:
    """Return the canonical market catalogue as JSON-serializable dictionaries."""
    return [entry.to_dict() for entry in canonical_market_catalogue()]


def sync_canonical_market_catalogue(conn: Any) -> int:
    """Upsert every canonical market into ``football.market_catalogue``.

    Newly registered markets automatically appear in Admin threshold management
    and inherit the persisted global default threshold until overridden.
    """
    sql = """
        INSERT INTO football.market_catalogue (
            market_id, display_name, category, aliases, prediction_enabled,
            support_status, external_normalization_supported, settlement_supported,
            producing_models, deprecated, inconsistencies, updated_at
        )
        VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, now())
        ON CONFLICT (market_id) DO UPDATE SET
            display_name = EXCLUDED.display_name,
            category = EXCLUDED.category,
            aliases = EXCLUDED.aliases,
            prediction_enabled = EXCLUDED.prediction_enabled,
            support_status = EXCLUDED.support_status,
            external_normalization_supported = EXCLUDED.external_normalization_supported,
            settlement_supported = EXCLUDED.settlement_supported,
            producing_models = EXCLUDED.producing_models,
            deprecated = EXCLUDED.deprecated,
            inconsistencies = EXCLUDED.inconsistencies,
            updated_at = now()
    """
    entries = canonical_market_catalogue()
    with conn.cursor() as cur:
        for entry in entries:
            cur.execute(
                sql,
                (
                    entry.market_id,
                    entry.display_name,
                    entry.category,
                    json.dumps(list(entry.aliases)),
                    entry.prediction_enabled,
                    entry.support_status,
                    entry.external_normalization_supported,
                    entry.settlement_supported,
                    json.dumps(list(entry.producing_models)),
                    entry.deprecated,
                    json.dumps(list(entry.inconsistencies)),
                ),
            )
    return len(entries)
