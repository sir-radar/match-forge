"""The committed OpenFootball manifests are well formed."""

from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

from football.product import provider_integrity_holds as holds
from football.product import provider_kickoff_corrections as kickoffs
from football.product.openfootball import SHIFTED_TIME_FILES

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


def test_kickoff_manifest_corrects_only_shifted_files_with_evidence() -> None:
    declaration = Path(V2_DECLARATION).with_name("openfootball-kickoff-corrections-v1.json")
    (operation,) = json.loads(declaration.read_text())["operations"]
    assert operation["handler"] == operations.PROVIDER_KICKOFF_HANDLER
    manifest = kickoffs.load_manifest(Path(operations.provider_hold_manifest(operation)))
    assert (manifest["name"], manifest["provider"]) == (operation["id"], "openfootball")
    rows = manifest["corrections"]
    assert {row["provider_match_id"].split("#")[0] for row in rows} == SHIFTED_TIME_FILES
    corrected = [row for row in rows if row["kickoff_at"]]
    assert (len(rows), len(corrected)) == (1_351, 242)
    assert {row["kickoff_at"] - row["wrong_kickoff_at"] for row in corrected} == {
        timedelta(hours=1)
    }
