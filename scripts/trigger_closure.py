"""Name every table a migration's writes can reach through triggers and the functions they call.

A targeted release backup is only safe when it holds every table the migration can
change. Foreign key actions are followed in SQL (``release_agent.BACKUP_TABLES``);
this module reads the bodies of trigger functions, of the column defaults and CHECK
constraints on changed tables, and of every project function they call, and names the
tables those bodies write. Anything it cannot read with certainty is a gap, and a gap
makes the caller fall back to a full backup: dynamic SQL, a language other than SQL or
PL/pgSQL, a write whose table depends on the caller's search_path, or a rule.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# Functions shipped by an extension (btree_gist) are C code that writes no table.
ANALYSED_LANGUAGES = frozenset({"plpgsql", "sql"})
SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema"})

_IDENT = r'(?:"(?:[^"]|"")+"|[A-Za-z_][A-Za-z_0-9$]*)'
_NAME = rf"{_IDENT}(?:\s*\.\s*{_IDENT})?"
# One pass, so a quote inside a comment or "--" inside a string cannot hide later code.
_TOKEN = re.compile(
    r"--[^\n]*|/\*.*?\*/"
    r"|\$(?P<tag>(?:[A-Za-z_][A-Za-z_0-9]*)?)\$.*?\$(?P=tag)\$"
    r"|\b[Ee]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*'"
    r'|(?P<keep>"(?:[^"]|"")*")',
    re.DOTALL,
)
# Clauses that contain a write keyword without writing a table.
_NOT_WRITES = re.compile(
    r"\bFOR\s+(?:NO\s+KEY\s+)?UPDATE\b|\bFOR\s+(?:KEY\s+)?SHARE\b|\bDO\s+UPDATE\b"
    r"|\bDO\s+NOTHING\b|\bON\s+(?:UPDATE|DELETE)\b"
    r"|\b(?:BEFORE|AFTER|INSTEAD\s+OF|OR)\s+(?:INSERT|UPDATE|DELETE|TRUNCATE)\b",
    re.IGNORECASE,
)
_WRITE = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE(?:\s+ONLY)?|DELETE\s+FROM(?:\s+ONLY)?|MERGE\s+INTO"
    rf"|TRUNCATE(?:\s+TABLE)?(?:\s+ONLY)?|COPY)\s+({_NAME})",
    re.IGNORECASE,
)
# A bare write keyword whose table could not be read (for example "UPDATE (...)").
_WRITE_KEYWORD = re.compile(r"\b(?:INSERT|UPDATE|DELETE|MERGE|TRUNCATE|COPY)\b", re.IGNORECASE)
# TRUNCATE of several tables or with CASCADE reaches tables the pattern above does not name,
# and DDL changes tables without a write keyword.
_UNNAMED_WRITE = re.compile(
    r"\bTRUNCATE\b[^;]*?(?:,|\bCASCADE\b)"
    r"|\b(?:DROP|ALTER)\s+(?:FOREIGN\s+)?(?:TABLE|MATERIALIZED|SCHEMA|SEQUENCE|VIEW)\b"
    r"|\bREFRESH\s+MATERIALIZED\b",
    re.IGNORECASE,
)
_DYNAMIC = re.compile(r"\bEXECUTE\b", re.IGNORECASE)
_CALL = re.compile(rf"({_NAME})\s*\(")


@dataclass(frozen=True)
class Function:
    """One project function as the catalogue holds it."""

    oid: int
    schema: str
    name: str
    language: str
    source: str
    # Schemas named by a ``SET search_path`` on the function, in order; None if unset.
    search_path: tuple[str, ...] | None = None
    extension: bool = False

    @property
    def qualified(self) -> str:
        return f"{self.schema}.{self.name}"


@dataclass
class Closure:
    tables: set[str] = field(default_factory=set)
    gaps: list[str] = field(default_factory=list)
    analysed: set[int] = field(default_factory=set)


def _unquote(identifier: str) -> str:
    identifier = identifier.strip()
    if identifier.startswith('"'):
        return identifier[1:-1].replace('""', '"')
    return identifier.lower()


def _split_name(raw: str) -> tuple[str | None, str]:
    parts = [part for part in re.split(rf"\s*\.\s*(?={_IDENT})", raw.strip()) if part]
    if len(parts) == 2:
        return _unquote(parts[0]), _unquote(parts[1])
    return None, _unquote(parts[0])


def search_path(config: Iterable[str] | None) -> tuple[str, ...] | None:
    """Schemas a function's ``SET search_path`` names, or None when it sets none."""
    for entry in config or ():
        key, _, value = entry.partition("=")
        if key.strip().lower() == "search_path":
            return tuple(
                _unquote(part)
                for part in (p.strip() for p in value.split(","))
                if part and part != '"$user"' and part != "$user"
            )
    return None


def code_only(source: str) -> str:
    """The body without comments, strings or nested dollar-quoted text."""
    return _TOKEN.sub(lambda match: match.group("keep") or " ", source)


def body_effects(
    function: Function,
    relations: Mapping[str, frozenset[str]],
    functions_by_name: Mapping[str, list[Function]],
) -> tuple[set[str], set[int], list[str]]:
    """Tables ``function`` writes directly, project functions it may call, and gaps.

    ``relations`` maps a schema to the relation names it holds, so an unqualified
    write resolves against the function's own ``SET search_path``.
    """
    where = f"{function.qualified} (oid {function.oid})"
    if function.extension:
        return set(), set(), []
    if function.language not in ANALYSED_LANGUAGES:
        return set(), set(), [f"{where} is written in {function.language}, which is not read."]
    code = code_only(function.source)
    gaps: list[str] = []
    if function.language == "plpgsql" and _DYNAMIC.search(code):
        gaps.append(f"{where} runs dynamic SQL (EXECUTE).")
    if unnamed := _UNNAMED_WRITE.search(code):
        statement = " ".join(unnamed.group(0).split()[:2]).upper()
        gaps.append(f"{where} has a {statement} that may reach tables it does not name.")
    code = _NOT_WRITES.sub(" ", code)
    tables = _writes(function, code, relations, gaps)
    calls: set[int] = set()
    for match in _CALL.finditer(code):
        schema, name = _split_name(match.group(1))
        for candidate in functions_by_name.get(name, ()):
            if schema is None or candidate.schema == schema:
                calls.add(candidate.oid)
    return tables, calls, gaps


def _writes(
    function: Function, code: str, relations: Mapping[str, frozenset[str]], gaps: list[str]
) -> set[str]:
    """Tables the statements in ``code`` write; appends what cannot be named to ``gaps``."""
    where = f"{function.qualified} (oid {function.oid})"
    tables: set[str] = set()
    spans: list[tuple[int, int]] = []
    for match in _WRITE.finditer(code):
        spans.append(match.span())
        schema, name = _split_name(match.group(1))
        if schema is None:
            schema = _resolve(name, function.search_path, relations)
        if schema is None:
            gaps.append(
                f"{where} writes {name} without a schema, so the table depends on"
                " the caller's search_path."
            )
        elif schema in SYSTEM_SCHEMAS:
            gaps.append(f"{where} writes the system table {schema}.{name}.")
        else:
            tables.add(f"{schema}.{name}")
    for keyword in _WRITE_KEYWORD.finditer(code):
        if not any(start <= keyword.start() < end for start, end in spans):
            gaps.append(f"{where} has a {keyword.group(0).upper()} whose table could not be read.")
            break
    return tables


def _resolve(
    name: str, path: tuple[str, ...] | None, relations: Mapping[str, frozenset[str]]
) -> str | None:
    if path is None:
        return None
    for schema in path:
        if schema == "pg_temp":
            continue
        if name in relations.get(schema, frozenset()):
            return schema
    return None


def closure(
    roots: Iterable[int],
    functions: Mapping[int, Function],
    relations: Mapping[str, frozenset[str]],
) -> Closure:
    """Follow ``roots`` and every project function they may call; collect writes and gaps."""
    by_name: dict[str, list[Function]] = {}
    for known in functions.values():
        by_name.setdefault(known.name, []).append(known)
    result = Closure()
    pending = list(roots)
    while pending:
        oid = pending.pop()
        if oid in result.analysed:
            continue
        result.analysed.add(oid)
        function = functions.get(oid)
        if function is None:
            result.gaps.append(f"Function oid {oid} is not a readable project function.")
            continue
        tables, calls, gaps = body_effects(function, relations, by_name)
        result.tables |= tables
        result.gaps += gaps
        pending.extend(calls - result.analysed)
    return result
