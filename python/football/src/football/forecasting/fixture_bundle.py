"""Versioned per-fixture prediction bundles with honest dispositions (V3 M12).

One immutable bundle per fixture and cutoff gathers every market entry:

- SERVED entries come only from the current Champion (no other route activates
  before G3 and M16) and repeat its payload unchanged, so existing readers keep
  reading exactly what they read today;
- SHADOW entries carry independent candidates with their readiness (NATIVE or
  COLD_START); they are never served;
- a family that fails yields a FAILED entry with its reason and never blocks the
  other entries (partial success);
- a market without qualified support (for example corners and cards while
  SUPPORT_BLOCKED) yields an UNSUPPORTED entry with its qualification reason;
- a served market with no Champion payload is UNSUPPORTED, never silently filled.

The bundle's version is the SHA-256 of its canonical entries; new inputs give a new
version, an existing bundle is never mutated.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from football.contracts.source import canonical_json_bytes

CONTRACT = "fixture-prediction-bundle-v1"
SERVED, SHADOW = "SERVED", "SHADOW"
FAILED, UNSUPPORTED = "FAILED", "UNSUPPORTED"


class BundleError(ValueError):
    """A bundle request breaks the bundle contract."""


@dataclass(frozen=True, slots=True)
class MarketEntry:
    market: str
    family: str
    stage: str
    disposition: str
    payload: Mapping[str, Any] | None = None
    artifact_sha256: str | None = None
    reason: str | None = None

    def record(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "family": self.family,
            "stage": self.stage,
            "disposition": self.disposition,
            "payload": dict(self.payload) if self.payload is not None else None,
            "artifact_sha256": self.artifact_sha256,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class FixtureBundle:
    fixture_id: UUID
    football_cutoff: datetime
    knowledge_cutoff: datetime
    entries: tuple[MarketEntry, ...]

    @property
    def version_sha256(self) -> str:
        return hashlib.sha256(canonical_json_bytes(self.record())).hexdigest()

    def record(self) -> dict[str, Any]:
        return {
            "contract": CONTRACT,
            "fixture_id": str(self.fixture_id),
            "football_cutoff": self.football_cutoff.isoformat(),
            "knowledge_cutoff": self.knowledge_cutoff.isoformat(),
            "entries": [e.record() for e in self.entries],
        }

    def served(self, market: str) -> MarketEntry:
        for entry in self.entries:
            if entry.market == market and entry.stage == SERVED:
                return entry
        raise BundleError(f"no served entry for {market}")


Shadow = Callable[[], tuple[Mapping[str, Any], str, str]]  # payload, readiness, artifact


def assemble(
    fixture_id: UUID,
    football_cutoff: datetime,
    knowledge_cutoff: datetime,
    *,
    champion: Mapping[str, tuple[str, Mapping[str, Any], str]],
    shadows: Mapping[str, tuple[str, Shadow]],
    unsupported: Mapping[str, tuple[str, str]],
    served_markets: tuple[str, ...] = ("1X2", "GOALS"),
) -> FixtureBundle:
    """``champion``: market -> (family, payload, artifact); ``shadows``: market ->
    (family, callable returning payload, readiness, artifact); ``unsupported``:
    market -> (family, qualification reason)."""
    if (
        football_cutoff.tzinfo is None
        or football_cutoff.utcoffset() is None
        or knowledge_cutoff.tzinfo is None
        or knowledge_cutoff.utcoffset() is None
    ):
        raise BundleError("football_cutoff and knowledge_cutoff must be timezone-aware")
    if football_cutoff > knowledge_cutoff:
        raise BundleError("the football cutoff must not follow the knowledge cutoff")
    overlap = set(unsupported) & (set(champion) | set(shadows))
    if overlap:
        raise BundleError(f"an unsupported market cannot also be predicted: {sorted(overlap)}")
    entries: list[MarketEntry] = []
    for market in served_markets:
        if market in champion:
            family, payload, artifact = champion[market]
            entries.append(MarketEntry(market, family, SERVED, "CHAMPION", payload, artifact))
        else:
            entries.append(
                MarketEntry(market, "champion", SERVED, UNSUPPORTED, reason="NO_CHAMPION_PAYLOAD")
            )
    for market, (family, produce) in sorted(shadows.items()):
        try:
            payload, readiness, artifact = produce()
        except Exception as error:  # noqa: BLE001 - one family's failure is recorded, not raised
            entries.append(
                MarketEntry(
                    market, family, SHADOW, FAILED, reason=f"{type(error).__name__}: {error}"
                )
            )
            continue
        entries.append(MarketEntry(market, family, SHADOW, readiness, payload, artifact))
    for market, (family, reason) in sorted(unsupported.items()):
        entries.append(MarketEntry(market, family, SHADOW, UNSUPPORTED, reason=reason))
    order = {SERVED: 0, SHADOW: 1}
    entries.sort(key=lambda e: (order[e.stage], e.market, e.family))
    return FixtureBundle(fixture_id, football_cutoff, knowledge_cutoff, tuple(entries))
