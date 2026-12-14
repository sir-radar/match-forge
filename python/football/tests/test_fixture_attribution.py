"""Every writer of a guarded product_fixtures column names where the value came from.

docs/architecture/provider-integrity-center.md, section 2, Attribution. The check reads the
source, so a new writer, or a rare path no test reaches, cannot skip the attribution.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCES = (ROOT / "python/football/src/football", ROOT / "scripts")
ATTRIBUTIONS = {
    "fixture_attribution",
    "correction_attribution",
    "undo_attribution",
    "_restored_source",
}
WRITE = re.compile(r"(UPDATE|INSERT INTO)\s+football\.product_fixtures\b", re.IGNORECASE)
GUARDED = re.compile(r"\b(status|kickoff_at|home_score|away_score|result_score_basis)\s*=")


def _writes(text: str) -> bool:
    match = WRITE.search(text)
    if match is None:
        return False
    if match[1].upper() != "UPDATE":
        return True
    assigned = re.split(r"\bWHERE\b|\bFROM\b", text[match.end() :], maxsplit=1)[0]
    return GUARDED.search(assigned) is not None


def _text(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "?" for v in node.values)
    return None


def _unattributed(source: str) -> tuple[int, list[int]]:
    """(writes found, lines of those outside an attribution block)."""
    tree = ast.parse(source)
    # SQL kept in a module constant is checked where the constant is used.
    constants = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign) and _writes(_text(node.value) or "")
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found = 0
    bare: list[int] = []

    def visit(node: ast.AST, attributed: bool) -> None:
        nonlocal found
        if isinstance(node, ast.With):
            attributed = attributed or any(
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id in ATTRIBUTIONS
                for item in node.items
                for call in ast.walk(item.context_expr)
            )
        text = _text(node)
        used = (
            isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in constants
        )
        if used or (text is not None and _writes(text)):
            found += 1
            if not attributed:
                bare.append(getattr(node, "lineno", 0))
            return
        for child in ast.iter_child_nodes(node):
            visit(child, attributed)

    for node in tree.body:
        if not (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id in constants for t in node.targets)
        ):
            visit(node, False)
    return found, bare


def test_every_fixture_writer_is_attributed() -> None:
    found = 0
    bare: list[str] = []
    for root in SOURCES:
        for path in sorted(root.rglob("*.py")):
            count, lines = _unattributed(path.read_text())
            found += count
            bare += [f"{path.relative_to(ROOT)}:{line}" for line in lines]
    assert bare == []
    assert found >= 20  # The scan still recognises the writers.


def test_the_scan_finds_a_bare_write() -> None:
    bare = 'def f(c):\n    c.execute("UPDATE football.product_fixtures SET kickoff_at=%s")\n'
    assert _unattributed(bare) == (1, [2])
    constant = 'Q = "INSERT INTO football.product_fixtures (x)"\ndef f(c):\n    c.execute(Q)\n'
    assert _unattributed(constant) == (1, [3])
    forecast = (
        'X = "UPDATE football.product_fixtures SET forecast_availability=%s WHERE status=%s"\n'
    )
    assert _unattributed(forecast) == (0, [])
