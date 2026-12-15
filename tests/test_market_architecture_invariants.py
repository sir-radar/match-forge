"""Architecture-level invariants preventing duplicate market registries."""

from __future__ import annotations

import ast
from pathlib import Path

from football.markets.interpreter import interpret_market
from football.markets.settlement import MatchSettlementData, settle_market
from football.product.domain import (
    external_settlement_state,
    map_external_market,
)

PRODUCT_ROOT = (
    Path(__file__).resolve().parent.parent / "python" / "football" / "src" / "football" / "product"
)


def test_domain_and_central_interpreter_agree_on_all_markets() -> None:
    samples = [
        "1",
        "X",
        "2",
        "1X",
        "X2",
        "12",
        "DNB(1)",
        "DNB(2)",
        "GG",
        "GG/BTTS",
        "NG",
        "Both Teams to Score No",
        "HWEH",
        "AWEH",
        "O2.5,3",
        "OV1.5",
        "UN3.5",
        "Under 4.5",
        "Home/Home",
        "2:1",
    ]
    for raw in samples:
        central = interpret_market(raw).as_pair()
        compat = map_external_market(raw)
        assert central is not None
        assert compat == central


def test_domain_and_central_settlement_agree() -> None:
    cases = [
        ("RESULT_1X2", "HOME_WIN", 2, 1),
        ("DOUBLE_CHANCE", "HOME_OR_DRAW", 1, 1),
        ("DRAW_NO_BET", "HOME", 1, 1),
        ("BTTS", "BTTS_NO", 2, 0),
        ("TOTAL_GOALS", "TOTAL_OVER_2_75", 2, 1),
        ("CORRECT_SCORE", "SCORE_2_1", 2, 1),
    ]
    for market_id, selection, h, a in cases:
        central = settle_market(
            market_id,
            selection,
            MatchSettlementData("FINISHED", "REGULATION_90", h, a),
        ).state
        compat = external_settlement_state(market_id, selection, "FINISHED", h, a, "REGULATION_90")
        assert compat == central


def test_no_competing_market_alias_registries_in_product_consumers() -> None:
    forbidden_names = {"_PICK_ALIASES", "_slybet_selection"}
    alias_signature_keys = {"home win", "1x", "btts", "over 2.5"}
    for path in sorted(PRODUCT_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in forbidden_names:
                raise AssertionError(f"Forbidden duplicate helper {node.name} in {path}")
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in forbidden_names:
                        raise AssertionError(f"Forbidden duplicate dict {target.id} in {path}")
            if isinstance(node, ast.Dict):
                keys = {
                    k.value.casefold()
                    for k in node.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)
                }
                if len(keys & alias_signature_keys) >= 2:
                    raise AssertionError(
                        f"Competing market alias dict in {path}: "
                        f"{sorted(keys & alias_signature_keys)}"
                    )
