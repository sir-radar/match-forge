"""The committed OpenFootball hold manifests are well formed."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from football.product import provider_integrity_holds as holds

from scripts import release_operations as operations

V2_DECLARATION = "infrastructure/release/operations/openfootball-model-input-holds-v2.json"


def test_openfootball_manifest_loads_with_known_categories() -> None:
    manifest = holds.load_manifest(Path(holds.MANIFEST))
    assert manifest["provider"] == "openfootball"
    assert len(manifest["holds"]) == 25_393
    counts = Counter(c for h in manifest["holds"] for c in h["categories"].split("+"))
    assert counts["DUPLICATE_OF_ELIGIBLE_TWIN"] == 24_984
    assert counts["DATED_BEFORE_SEASON_START"] == 89
    assert all(h["evidence_fixture"] or h["detail"] for h in manifest["holds"])


def test_v2_manifest_is_named_by_its_declaration_and_holds_only_unverified_rows() -> None:
    (operation,) = json.loads(Path(V2_DECLARATION).read_text())["operations"]
    assert operation["handler"] == operations.DECLARED_PROVIDER_HOLD_HANDLER
    manifest = holds.load_manifest(Path(operations.provider_hold_manifest(operation)))
    assert manifest["name"] == operation["id"]
    assert manifest["provider"] == "openfootball"

    held = {h["fixture_id"] for h in manifest["holds"]}
    assert len(held) == 29_652
    assert not held & {h["fixture_id"] for h in holds.load_manifest(Path(holds.MANIFEST))["holds"]}
    counts = Counter(c for h in manifest["holds"] for c in h["categories"].split("+"))
    assert counts == {
        "DUPLICATE_OF_INELIGIBLE_TWIN": 19_207,
        "UNCORROBORATED": 10_266,
        "KICKOFF_ERROR": 708,
    }
    assert "VERIFIED" not in manifest["categories"]
    assert all(h["evidence_fixture"] or h["detail"] for h in manifest["holds"])

    selection = manifest["selection"]
    assert selection["held_here"] == len(held)
    assert selection["eligible_openfootball_rows"] == (
        selection["in_v1_manifest"] + selection["verified_left_eligible"] + len(held)
    )
    assert selection["verified_left_eligible"] == 2_886
