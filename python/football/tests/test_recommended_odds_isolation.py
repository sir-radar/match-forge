"""Strict isolation gate: OddsRelay / SportyBet NG odds must never enter prediction or learning."""

from __future__ import annotations

import ast
from pathlib import Path

FOOTBALL_SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "football"
FORBIDDEN_IMPORTS = frozenset({"oddsrelay", "odds_relay"})
FORBIDDEN_TOKENS = ("ODDS_RELAY_API_KEY", "oddsrelay", "odds_relay", "sportybet_ng")
# market_catalogue.py and market_coverage.py only list bookmaker aliases in static metadata.
EXEMPT_RELATIVE_PATHS = frozenset(
    {
        "forecasting/market_catalogue.py",
        "product/market_coverage.py",
    }
)


def _imported_names(tree: ast.AST) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def _check_file_isolation(path: Path) -> list[str]:
    rel = path.relative_to(FOOTBALL_SRC_ROOT).as_posix()
    source = path.read_text(encoding="utf-8")
    violations = [
        f"{rel}: forbidden import {name}"
        for name in _imported_names(ast.parse(source, filename=str(path)))
        if any(term in name.lower() for term in FORBIDDEN_IMPORTS)
    ]
    if rel in EXEMPT_RELATIVE_PATHS:
        return violations
    lower_source = source.lower()
    for token in FORBIDDEN_TOKENS:
        if token.lower() in lower_source:
            violations.append(f"{rel}: forbidden token {token!r}")
    return violations


def test_python_prediction_and_learning_never_import_or_reference_oddsrelay() -> None:
    """Verify no Python module in src/football imports or depends on OddsRelay or SportyBet NG."""
    assert FOOTBALL_SRC_ROOT.is_dir(), f"missing {FOOTBALL_SRC_ROOT}"
    violations: list[str] = []
    for path in sorted(FOOTBALL_SRC_ROOT.rglob("*.py")):
        violations.extend(_check_file_isolation(path))
    assert not violations, "Odds isolation violated:\n" + "\n".join(violations)
