"""Architectural guards preventing reintroduction of duplicate identity/resolution logic."""

from __future__ import annotations

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "football"


def test_competition_edition_regexes_live_only_in_competition_identity() -> None:
    offenders: list[str] = []
    for path in sorted((SRC_ROOT / "product").glob("*.py")):
        if path.name == "competition_identity.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and (
                node.id == "_SEASON_SUFFIX" or node.id.startswith("_EDITION_")
            ):
                offenders.append(f"{path.name}:{node.lineno}:{node.id}")
    assert offenders == []


def test_canonical_survivor_rank_lives_only_in_fixture_lineage() -> None:
    offenders: list[str] = []
    for path in sorted((SRC_ROOT / "product").glob("*.py")):
        if path.name == "fixture_lineage.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "canonical_survivor_rank":
                offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []


def test_canonical_team_aliases_routed_through_identity_resolver() -> None:
    guarded = [
        SRC_ROOT / "rivalries" / "bindings.py",
        SRC_ROOT / "product" / "external_prediction_association.py",
    ]
    for path in guarded:
        text = path.read_text(encoding="utf-8")
        assert "FROM football.canonical_team_aliases" not in text, path.name
        assert "IdentityResolver" in text, path.name


def test_no_new_modules_import_legacy_v1_team_reconciliation() -> None:
    offenders: list[str] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        if path.name in {"cli.py", "team_reconciliation.py"}:
            continue
        text = path.read_text(encoding="utf-8")
        if "football.product.team_reconciliation" in text:
            offenders.append(str(path.relative_to(SRC_ROOT)))
    assert offenders == []
