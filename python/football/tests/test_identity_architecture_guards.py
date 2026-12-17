"""Architectural guards preventing reintroduction of duplicate identity/resolution logic."""

from __future__ import annotations

import ast
import re
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "football"

_CANONICAL_ALIAS_SQL_RE = re.compile(
    r"\b(?:FROM|JOIN|INTO|UPDATE|DELETE\s+FROM)\s+football\.canonical_team_aliases\b",
    re.IGNORECASE,
)
_TEAM_ALIAS_JSON_RE = re.compile(r"\bTEAM_ALIAS_ENTRY\b")
_SERVED_SQL_RE = re.compile(
    r"NOT\s+EXISTS\s*\([^)]*football\.fixture_identity_resolutions[^)]*\)\s*"
    r"AND\s*NOT\s+EXISTS\s*\([^)]*football\.product_result_quarantines",
    re.IGNORECASE,
)

# Explicit allowlists for centralized authorities and the sole alias writer.
_CANONICAL_ALIAS_ALLOWLIST = frozenset(
    {
        "identity/resolver.py",
        "product/team_identity_aliases.py",
    }
)
_SERVED_SQL_ALLOWLIST = frozenset(
    {
        "product/fixture_lineage.py",
        # Specialized historical corroboration predicate checking representative==member.
        "product/schedule_corroboration.py",
    }
)
_SURVIVOR_CORE_RANK_ALLOWLIST = frozenset(
    {
        "product/fixture_lineage.py",
        # Thin domain adapter delegating directly to canonical_survivor_core_rank.
        "product/fixture_same_event.py",
    }
)


def find_architecture_violations(src_root: Path) -> dict[str, list[str]]:
    """Scan all source modules under ``src_root`` for centralized-authority bypasses."""
    violations: dict[str, list[str]] = {
        "edition_regex": [],
        "survivor_rank": [],
        "canonical_team_aliases": [],
        "team_alias_entry": [],
        "served_fixture_sql": [],
        "legacy_v1_team_reconciliation": [],
    }
    for path in sorted(src_root.rglob("*.py")):
        rel = str(path.relative_to(src_root))
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=rel)

        for node in ast.walk(tree):
            if (
                rel != "product/competition_identity.py"
                and isinstance(node, ast.Name)
                and (node.id == "_SEASON_SUFFIX" or node.id.startswith("_EDITION_"))
            ):
                violations["edition_regex"].append(f"{rel}:{node.lineno}:{node.id}")
            if (
                isinstance(node, ast.FunctionDef)
                and node.name == "canonical_survivor_rank"
                and rel != "product/fixture_lineage.py"
            ):
                violations["survivor_rank"].append(f"{rel}:{node.lineno}:{node.name}")
            if (
                isinstance(node, ast.FunctionDef)
                and node.name in {"canonical_survivor_core_rank", "survivor_core_rank"}
                and rel not in _SURVIVOR_CORE_RANK_ALLOWLIST
            ):
                violations["survivor_rank"].append(f"{rel}:{node.lineno}:{node.name}")

        if rel not in _CANONICAL_ALIAS_ALLOWLIST and _CANONICAL_ALIAS_SQL_RE.search(text):
            violations["canonical_team_aliases"].append(rel)
        if rel != "identity/resolver.py" and _TEAM_ALIAS_JSON_RE.search(text):
            violations["team_alias_entry"].append(rel)
        if rel not in _SERVED_SQL_ALLOWLIST and _SERVED_SQL_RE.search(text):
            violations["served_fixture_sql"].append(rel)
        if (
            path.name not in {"cli.py", "team_reconciliation.py"}
            and "football.product.team_reconciliation" in text
        ):
            violations["legacy_v1_team_reconciliation"].append(rel)
    return violations


def test_competition_edition_regexes_live_only_in_competition_identity() -> None:
    assert find_architecture_violations(SRC_ROOT)["edition_regex"] == []


def test_canonical_survivor_rank_lives_only_in_fixture_lineage() -> None:
    assert find_architecture_violations(SRC_ROOT)["survivor_rank"] == []


def test_canonical_team_aliases_routed_through_identity_resolver() -> None:
    violations = find_architecture_violations(SRC_ROOT)
    assert violations["canonical_team_aliases"] == []
    assert violations["team_alias_entry"] == []


def test_served_fixture_sql_lives_only_in_fixture_lineage() -> None:
    assert find_architecture_violations(SRC_ROOT)["served_fixture_sql"] == []


def test_no_new_modules_import_legacy_v1_team_reconciliation() -> None:
    assert find_architecture_violations(SRC_ROOT)["legacy_v1_team_reconciliation"] == []


def test_architecture_guard_detects_prohibited_bypass_consumers(tmp_path: Path) -> None:
    prohibited = tmp_path / "product" / "rogue_consumer.py"
    prohibited.parent.mkdir(parents=True)
    prohibited.write_text(
        '''
from __future__ import annotations

_EDITION_CUSTOM = r"2026"
TEAM_ALIAS_ENTRY = "{}"

def canonical_survivor_rank():
    return ()

SQL = """
SELECT * FROM football.product_fixtures f
JOIN football.canonical_team_aliases ca ON ca.team_id = f.home_team_id
WHERE NOT EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions r
    WHERE r.member_fixture_id = f.fixture_id
)
AND NOT EXISTS (
    SELECT 1 FROM football.product_result_quarantines q
    WHERE q.fixture_id = f.fixture_id
)
"""
''',
        encoding="utf-8",
    )
    violations = find_architecture_violations(tmp_path)
    assert violations["edition_regex"] == ["product/rogue_consumer.py:4:_EDITION_CUSTOM"]
    assert violations["team_alias_entry"] == ["product/rogue_consumer.py"]
    assert violations["survivor_rank"] == ["product/rogue_consumer.py:7:canonical_survivor_rank"]
    assert violations["canonical_team_aliases"] == ["product/rogue_consumer.py"]
    assert violations["served_fixture_sql"] == ["product/rogue_consumer.py"]
