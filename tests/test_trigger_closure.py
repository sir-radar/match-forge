"""Which tables trigger functions write, and when they cannot be named (fail closed)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.cluster_identity import (
    IdentityMismatch,
    operating_identifier,
    refusal,
    require,
)
from scripts.trigger_closure import Function, closure, code_only, search_path

RELATIONS = {
    "football": frozenset({"queue", "pending_days", "audit"}),
    "public": frozenset({"queue"}),
}


def fn(oid: int, source: str, *, name: str | None = None, **extra: object) -> Function:
    values: dict[str, object] = {
        "oid": oid,
        "schema": "football",
        "name": name or f"f{oid}",
        "language": "plpgsql",
        "source": source,
    }
    values.update(extra)
    return Function(**values)  # type: ignore[arg-type]


def run(*functions: Function, roots: tuple[int, ...] = (1,)) -> tuple[set[str], list[str]]:
    found = closure(roots, {f.oid: f for f in functions}, RELATIONS)
    return found.tables, found.gaps


def test_qualified_writes_are_named() -> None:
    tables, gaps = run(
        fn(
            1,
            "BEGIN INSERT INTO football.pending_days (d) SELECT 1 ON CONFLICT DO NOTHING;"
            ' UPDATE ONLY football.audit SET n = n + 1; DELETE FROM "football".queue;'
            " RETURN NULL; END",
        )
    )
    assert tables == {"football.pending_days", "football.audit", "football.queue"}
    assert gaps == []


def test_read_only_clauses_and_strings_are_not_writes() -> None:
    tables, gaps = run(
        fn(
            1,
            "BEGIN -- UPDATE football.audit in a comment\n"
            " IF TG_OP IN ('INSERT', 'UPDATE') THEN"
            " PERFORM 1 FROM football.queue FOR UPDATE SKIP LOCKED;"
            " INSERT INTO football.audit VALUES (1) ON CONFLICT (id) DO UPDATE SET n = 1;"
            " END IF; /* DELETE FROM football.queue */ RAISE NOTICE 'DELETE FROM x';"
            " RETURN NEW; END",
        )
    )
    assert tables == {"football.audit"}
    assert gaps == []


def test_unqualified_write_resolves_only_through_the_functions_search_path() -> None:
    body = "BEGIN INSERT INTO queue VALUES (1); RETURN NULL; END"
    assert run(fn(1, body, search_path=("pg_catalog", "football", "pg_temp"))) == (
        {"football.queue"},
        [],
    )
    tables, gaps = run(fn(1, body))
    assert tables == set()
    assert "without a schema" in gaps[0]


def test_dynamic_sql_and_unread_languages_are_gaps() -> None:
    _, gaps = run(fn(1, "BEGIN EXECUTE format('DELETE FROM %I', TG_TABLE_NAME); END"))
    assert "dynamic SQL" in gaps[0]
    _, gaps = run(fn(1, "obj_file", language="c"))
    assert "written in c" in gaps[0]
    _, gaps = run(fn(1, "BEGIN UPDATE (SELECT 1) SET x = 1; END"))
    assert gaps, "an UPDATE whose table cannot be read is a gap"


@pytest.mark.parametrize(
    "statement",
    [
        "TRUNCATE football.queue, football.audit",
        "TRUNCATE football.queue CASCADE",
        "DROP TABLE football.audit",
        "ALTER TABLE football.audit DISABLE TRIGGER ALL",
        "REFRESH MATERIALIZED VIEW football.audit",
    ],
)
def test_statements_reaching_unnamed_tables_are_gaps(statement: str) -> None:
    assert run(fn(1, f"BEGIN {statement}; RETURN NULL; END"))[1]
    # The same words in a later statement do not turn a plain TRUNCATE into a gap.
    body = "BEGIN TRUNCATE football.queue; PERFORM f(1, 2); RETURN NULL; END"
    assert run(fn(1, body)) == ({"football.queue"}, [])


def test_called_project_functions_are_followed_recursively() -> None:
    tables, gaps = run(
        fn(1, "BEGIN PERFORM football.enqueue(NEW.id); RETURN NULL; END"),
        fn(2, "BEGIN PERFORM helper(); INSERT INTO football.queue VALUES (1); END", name="enqueue"),
        fn(3, "SELECT 1", name="helper", language="sql"),
        fn(4, "BEGIN DELETE FROM football.audit; END", name="unrelated"),
    )
    assert tables == {"football.queue"}
    assert gaps == []
    tables, gaps = run(
        fn(1, "BEGIN PERFORM football.f2(); END"),
        fn(2, "BEGIN PERFORM football.f1(); UPDATE football.audit SET n = 0; END"),
    )
    assert tables == {"football.audit"} and gaps == [], "cycles terminate"


def test_extension_functions_and_unknown_roots() -> None:
    assert run(fn(1, "gbt_int4_consistent", language="c", extension=True)) == (set(), [])
    _, gaps = run(roots=(99,))
    assert "oid 99" in gaps[0]


def test_comment_and_quote_markers_inside_each_other_never_hide_a_write() -> None:
    for prefix in (
        "x := 'a -- b';",
        "x := '/*';",
        "x := E'it\\'s --';",
        "-- don't\n",
        'x := "o\'k";',
    ):
        tables, _ = run(fn(1, f"BEGIN {prefix} DELETE FROM football.audit; END"))
        assert tables == {"football.audit"}, prefix


def test_helpers() -> None:
    assert search_path(['search_path="football", pg_temp']) == ("football", "pg_temp")
    assert search_path(["work_mem=4MB"]) is None
    assert "DELETE" not in code_only("$q$DELETE FROM x$q$ || 'DELETE'")


def test_cluster_identity_requires_configuration_and_a_match(tmp_path: Path) -> None:
    with pytest.raises(IdentityMismatch, match="not configured"):
        require({"read": "1"}, None)
    with pytest.raises(IdentityMismatch, match="migration connection reaches cluster 2"):
        require({"read": "1", "migration": "2"}, "1")
    require({"read": "1", "migration": "1"}, "1")

    config = tmp_path / "agent.json"
    with pytest.raises(ValueError, match="does not pin"):
        operating_identifier(config)
    assert operating_identifier() == "7679328148388241450"
    config.write_text('{"database_system_identifier": "7679328148388241450"}')
    assert operating_identifier(config) == "7679328148388241450"
    config.write_text('{"database_system_identifier": "prod"}')
    with pytest.raises(ValueError, match="decimal"):
        operating_identifier(config)

    assert refusal("7679328148388241450", "7679328148388241450")
    assert refusal("7718750379369582633", "7679328148388241450") is None
