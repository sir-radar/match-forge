"""The committed OpenFootball hold manifest is well formed."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from football.product import provider_integrity_holds as holds


def test_openfootball_manifest_loads_with_known_categories() -> None:
    manifest = holds.load_manifest(Path(holds.MANIFEST))
    assert manifest["provider"] == "openfootball"
    assert len(manifest["holds"]) == 25_393
    counts = Counter(c for h in manifest["holds"] for c in h["categories"].split("+"))
    assert counts["DUPLICATE_OF_ELIGIBLE_TWIN"] == 24_984
    assert counts["DATED_BEFORE_SEASON_START"] == 89
    assert all(h["evidence_fixture"] or h["detail"] for h in manifest["holds"])
