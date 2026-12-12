"""Conservative, statement-aware effect analysis of a Goose migration's Up SQL.

The release agent and CI both use this module, so a migration is judged the
same way before merge and before release. It never connects to a database.

Every statement gets one effect, ordered from least to most protective:

``ADDITIVE_MIGRATION``
    Adds objects or nullable columns. No row changes; existing writes behave
    as before.
``BEHAVIOR_CHANGE``
    Changes no rows while migrating, but changes what future writes do:
    triggers, functions, procedures, constraints, defaults, views, policies,
    renames, and dropping such objects. Function and trigger bodies are
    runtime behaviour; they are inspected, not treated as executed SQL.
``DATA_MUTATION``
    Changes, rewrites or may change rows while migrating, or its effect cannot
    be established (``DO`` blocks, function calls, dynamic SQL, unrecognised
    statements). Failing closed means landing here.
``DESTRUCTIVE``
    Removes stored data: dropping tables, columns, schemas or types,
    ``TRUNCATE``, ``DELETE`` without ``WHERE``, ``CASCADE``.

Trigger event lists such as ``AFTER INSERT OR UPDATE OR DELETE`` are part of a
``CREATE TRIGGER`` statement, so they never count as executed DML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

ORDER = ("ADDITIVE_MIGRATION", "BEHAVIOR_CHANGE", "DATA_MUTATION", "DESTRUCTIVE")
RUNTIME, IMMEDIATE = "RUNTIME", "IMMEDIATE"


def rank(effect: str) -> int:
    return ORDER.index(effect)


@dataclass(frozen=True)
class Finding:
    line: int
    effect: str
    timing: str  # IMMEDIATE: rows change while migrating. RUNTIME: future writes change.
    statement: str
    reason: str

    def describe(self) -> dict[str, object]:
        return {
            "line": self.line,
            "effect": self.effect,
            "timing": self.timing,
            "statement": self.statement,
            "reason": self.reason,
        }


@dataclass
class Statement:
    line: int
    code: str  # SQL with comments removed and literals/bodies replaced by placeholders
    bodies: list[str] = field(default_factory=list)  # dollar-quoted text, in order
    literals: list[str] = field(default_factory=list)  # single-quoted text, in order

    @property
    def words(self) -> list[str]:
        return re.findall(r"[A-Za-z_][A-Za-z_0-9$]*", self.code.upper())

    @property
    def summary(self) -> str:
        return " ".join(self.code.split())[:80]


class SQLSyntaxError(ValueError):
    pass


DOLLAR = re.compile(r"\$([A-Za-z_][A-Za-z_0-9]*)?\$")


def split(sql: str, first_line: int = 1) -> list[Statement]:  # noqa: C901 - one tokenizer loop
    """Split SQL into statements outside comments, quotes and dollar-quoted bodies."""
    statements: list[Statement] = []
    code: list[str] = []
    bodies: list[str] = []
    literals: list[str] = []
    line, start, i, n = first_line, None, 0, len(sql)

    def flush() -> None:
        nonlocal code, bodies, literals, start
        text = "".join(code).strip()
        if text:
            statements.append(Statement(start or line, text, bodies, literals))
        code, bodies, literals, start = [], [], [], None

    while i < n:
        c = sql[i]
        if c == "\n":
            line += 1
        if sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end < 0 else end
            continue
        if sql.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            if depth:
                raise SQLSyntaxError(f"Unterminated block comment at line {line}.")
            line += sql.count("\n", i, j)
            code.append(" ")
            i = j
            continue
        if not c.isspace() and start is None:
            start = line
        if c == "'":
            escaped = i > 0 and sql[i - 1] in "eE" and (i < 2 or not sql[i - 2].isalnum())
            j, value = i + 1, []
            while True:
                if j >= n:
                    raise SQLSyntaxError(f"Unterminated string at line {line}.")
                if escaped and sql[j] == "\\":
                    value.append(sql[j : j + 2])
                    j += 2
                    continue
                if sql[j] == "'":
                    if sql.startswith("''", j):
                        value.append("'")
                        j += 2
                        continue
                    break
                value.append(sql[j])
                j += 1
            literals.append("".join(value))
            line += sql.count("\n", i, j)
            code.append("''")
            i = j + 1
            continue
        if c == '"':
            j = sql.find('"', i + 1)
            while j >= 0 and sql.startswith('""', j):
                j = sql.find('"', j + 2)
            if j < 0:
                raise SQLSyntaxError(f"Unterminated quoted identifier at line {line}.")
            name = sql[i + 1 : j].replace('""', '"')
            code.append(name if re.fullmatch(r"[a-z_][a-z_0-9$]*", name) else "quoted_identifier")
            line += sql.count("\n", i, j)
            i = j + 1
            continue
        if c == "$" and (match := DOLLAR.match(sql, i)) and (i == 0 or not sql[i - 1].isalnum()):
            tag = match[0]
            end = sql.find(tag, match.end())
            if end < 0:
                raise SQLSyntaxError(f"Unterminated dollar-quoted body at line {line}.")
            bodies.append(sql[match.end() : end])
            line += sql.count("\n", i, end)
            code.append(" $body$ ")
            i = end + len(tag)
            continue
        if c == ";":
            flush()
            i += 1
            continue
        code.append(c)
        i += 1
    flush()
    return statements


# -- runtime bodies -------------------------------------------------------------

DYNAMIC = re.compile(r"\bEXECUTE\b(?!\s+(?:FUNCTION|PROCEDURE)\b)", re.IGNORECASE)
BODY_DDL = re.compile(
    r"\b(?:DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|COPY|VACUUM|CLUSTER|REINDEX)\b", re.IGNORECASE
)
BODY_DML = re.compile(r"\b(?:INSERT|UPDATE|DELETE|MERGE)\b", re.IGNORECASE)


def body_code(body: str, line: int) -> str:
    try:
        return " ; ".join(s.code for s in split(body, line))
    except SQLSyntaxError:
        # A body that does not tokenize as SQL (another language) cannot be checked.
        return "EXECUTE unparsed_body"


def runtime_body(statement: Statement, kind: str) -> list[Finding]:
    """Inspect a function, procedure or trigger body as future behaviour."""
    sources = statement.bodies or [
        v for v in statement.literals if re.search(r"\b(BEGIN|SELECT|RETURN)\b", v, re.I)
    ]
    findings = []
    for body in sources:
        code = body_code(body, statement.line)
        if DYNAMIC.search(code):
            findings.append(
                Finding(
                    statement.line,
                    "DATA_MUTATION",
                    RUNTIME,
                    statement.summary,
                    f"{kind} body runs dynamic SQL; its effect cannot be established.",
                )
            )
        elif BODY_DDL.search(code):
            word = BODY_DDL.search(code)[0].upper()  # type: ignore[index]
            findings.append(
                Finding(
                    statement.line,
                    "DATA_MUTATION",
                    RUNTIME,
                    statement.summary,
                    f"{kind} body runs {word} when invoked; runtime DDL is not verifiable.",
                )
            )
        elif BODY_DML.search(code):
            findings.append(
                Finding(
                    statement.line,
                    "BEHAVIOR_CHANGE",
                    RUNTIME,
                    statement.summary,
                    f"{kind} body writes rows when invoked; future write behaviour changes.",
                )
            )
    return findings


# -- top-level statements --------------------------------------------------------

STABLE_DEFAULTS = {
    "NOW",
    "CURRENT_TIMESTAMP",
    "CURRENT_DATE",
    "CURRENT_TIME",
    "LOCALTIMESTAMP",
    "TRANSACTION_TIMESTAMP",
    "STATEMENT_TIMESTAMP",
}
DESTRUCTIVE_DROPS = {
    "TABLE",
    "SCHEMA",
    "SEQUENCE",
    "TYPE",
    "DOMAIN",
    "MATERIALIZED",
    "EXTENSION",
    "DATABASE",
    "OWNED",
    "FOREIGN",
    "TABLESPACE",
}
BEHAVIOR_DROPS = {
    "TRIGGER",
    "FUNCTION",
    "PROCEDURE",
    "VIEW",
    "INDEX",
    "POLICY",
    "RULE",
    "AGGREGATE",
    "OPERATOR",
    "CAST",
    "COLLATION",
    "STATISTICS",
    "PUBLICATION",
    "SUBSCRIPTION",
    "EVENT",
}
UNSUPPORTED = {
    ("ALTER", "SYSTEM"),
    ("ALTER", "DATABASE"),
    ("ALTER", "ROLE"),
    ("ALTER", "USER"),
    ("CREATE", "ROLE"),
    ("CREATE", "USER"),
    ("CREATE", "DATABASE"),
    ("DROP", "ROLE"),
    ("DROP", "USER"),
}


def top_level_commas(code: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for c in code:
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        if c == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(c)
    parts.append("".join(current))
    return parts


COLUMN_CLAUSES = {
    "CHECK",
    "REFERENCES",
    "NOT",
    "NULL",
    "CONSTRAINT",
    "UNIQUE",
    "PRIMARY",
    "GENERATED",
    "COLLATE",
}


def default_expression(text: str) -> str:
    """The DEFAULT expression up to the next column clause outside parentheses."""
    depth = 0
    for match in re.finditer(r"\(|\)|[A-Z_]+", text):
        token = match[0]
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif depth == 0 and token in COLUMN_CLAUSES:
            return text[: match.start()]
    return text


def calls_functions(code: str) -> bool:
    """True if a non-keyword identifier is followed by '(' (a function call)."""
    for match in re.finditer(r"([A-Za-z_][A-Za-z_0-9$.]*)\s*\(", code):
        name = match[1].rsplit(".", 1)[-1].upper()
        if name not in {"IN", "VALUES", "EXISTS", "ANY", "ALL", "CAST", "COALESCE", "ROW"}:
            return True
    return False


_IDENT = r'(?:"[A-Za-z_][A-Za-z_0-9]*"|[A-Za-z_][A-Za-z_0-9]*)'
_TABLE_REF = rf"({_IDENT}(?:\s*\.\s*{_IDENT})?)"
# UPDATE also appears in trigger events (OR UPDATE, AFTER UPDATE OF/ON), ON CONFLICT DO
# UPDATE SET, MERGE ... THEN UPDATE, foreign keys (ON UPDATE CASCADE) and row locks (FOR
# UPDATE OF). It names a table only where a statement or a CTE body starts.
_DML_PATTERNS = (
    re.compile(rf"(?:^|[()])\s*UPDATE\s+(?:ONLY\s+)?{_TABLE_REF}", re.IGNORECASE),
    re.compile(rf"\bINSERT\s+INTO\s+{_TABLE_REF}", re.IGNORECASE),
    re.compile(rf"\bDELETE\s+FROM\s+(?:ONLY\s+)?{_TABLE_REF}", re.IGNORECASE),
    re.compile(rf"\bMERGE\s+INTO\s+(?:ONLY\s+)?{_TABLE_REF}", re.IGNORECASE),
)
_DDL_PATTERNS = {
    "TRUNCATE": re.compile(rf"^TRUNCATE\s+(?:TABLE\s+)?(?:ONLY\s+)?{_TABLE_REF}", re.IGNORECASE),
    "ALTER": re.compile(
        rf"^ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{_TABLE_REF}", re.IGNORECASE
    ),
    "DROP": re.compile(rf"^DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?{_TABLE_REF}", re.IGNORECASE),
    "CREATE": re.compile(
        rf"^CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
        rf"(?:{_IDENT}\s+)?ON\s+(?:ONLY\s+)?{_TABLE_REF}",
        re.IGNORECASE,
    ),
}
_CREATE_TABLE = re.compile(
    r"^CREATE\s+(?:(?:GLOBAL|LOCAL)\s+)?(?P<temp>TEMP(?:ORARY)?\s+)?(?:UNLOGGED\s+)?TABLE\s+"
    rf"(?P<maybe>IF\s+NOT\s+EXISTS\s+)?{_TABLE_REF}",
    re.IGNORECASE,
)
_CREATE_TRIGGER = re.compile(
    r"^CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:CONSTRAINT\s+)?TRIGGER|RULE)\b", re.IGNORECASE
)
_DML_HEADS = {"INSERT", "UPDATE", "DELETE", "MERGE", "WITH"}
# Every other UPDATE keyword must be one of these clauses, or the statement is not understood.
_UPDATE_CLAUSE = re.compile(r"\b(?:DO|THEN|FOR(?:\s+NO\s+KEY)?)\s+UPDATE\b", re.IGNORECASE)
_QUALIFIED_CALL = re.compile(rf"\b({_IDENT})\s*\.\s*{_IDENT}\s*\(")
_COLUMN_LIST = re.compile(rf"\b(INTO|REFERENCES)\s+{_TABLE_REF}", re.IGNORECASE)


def calls_project_functions(code: str) -> bool:
    """True if a schema-qualified function outside pg_catalog runs; it may write any table."""
    calls = _QUALIFIED_CALL.findall(_COLUMN_LIST.sub(" ", code))
    return any(schema.lower() != "pg_catalog" for schema in calls)


DATA_RANK = ORDER.index("DATA_MUTATION")


def rank_of(finding: Finding) -> int:
    return -1 if finding.effect == "UNSUPPORTED" else rank(finding.effect)


def table_name(raw: str) -> str:
    return re.sub(r"\s+", "", raw).lower()


def written_tables(head: str, code: str) -> list[str]:
    if head in _DML_HEADS:
        return [table_name(m[1]) for p in _DML_PATTERNS for m in p.finditer(code)]
    pattern = _DDL_PATTERNS.get(head)
    match = pattern.match(code) if pattern else None
    return [table_name(match[1])] if match else []


def write_gap(s: Statement, named: bool, reason: str) -> str | None:
    """Why a statement that changes rows may write a table ``written_tables`` did not name."""
    head = s.words[0]
    if not named or (head == "TRUNCATE" and "," in s.code):
        return reason
    if calls_project_functions(s.code):
        return "calls a function that may write other tables."
    known = len(_DML_PATTERNS[0].findall(s.code)) + len(_UPDATE_CLAUSE.findall(s.code))
    if head in _DML_HEADS and s.words.count("UPDATE") != known:
        return "an UPDATE clause is not recognised."
    return None


class Analyzer:
    def __init__(self) -> None:
        self.findings: list[Finding] = []
        self.target_tables: list[str] = []
        self.created_tables: list[str] = []
        self.creates_triggers = False
        self.target_gaps: list[str] = []

    def add(self, s: Statement, effect: str, reason: str, timing: str = IMMEDIATE) -> None:
        self.findings.append(Finding(s.line, effect, timing, s.summary, reason))

    def _collect_tables(self, s: Statement, found: list[Finding]) -> None:
        """Record the tables ``s`` writes, or why they cannot all be named.

        A gap means a targeted backup could miss rows, so callers must back up everything.
        """
        head = s.words[0] if s.words else ""
        created = _CREATE_TABLE.match(s.code)
        # New tables hold no rows to protect. With IF NOT EXISTS the table may be old.
        if created and not created["maybe"]:
            self.created_tables.append(table_name(created[3]))
        self.creates_triggers |= _CREATE_TRIGGER.match(s.code) is not None
        if head == "SET" and "SEARCH_PATH" in s.words:
            self.target_gaps.append(f"Line {s.line}: search_path changes what names resolve to.")
        targets = written_tables(head, s.code)
        for name in targets:
            if name in self.created_tables or name in self.target_tables:
                continue
            self.target_tables.append(name)
            if "." not in name or "quoted_identifier" in name:
                self.target_gaps.append(f"Line {s.line}: table {name} is not schema-qualified.")
        writes = [f for f in found if f.timing == IMMEDIATE and rank_of(f) >= DATA_RANK]
        if writes and (gap := write_gap(s, bool(targets or created), writes[0].reason)):
            self.target_gaps.append(f"Line {s.line}: {gap}")

    def statement(self, s: Statement) -> None:
        before = len(self.findings)
        self._classify(s)
        self._collect_tables(s, self.findings[before:])

    def _classify(self, s: Statement) -> None:  # noqa: C901, PLR0911, PLR0912 - one dispatch table
        words = s.words
        if not words:
            return
        head, second = words[0], words[1] if len(words) > 1 else ""
        upper = s.code.upper()
        if (head, second) in UNSUPPORTED:
            self.add(s, "UNSUPPORTED", f"{head} {second} is outside migration scope.")
            return
        if head in {"SET", "RESET", "LOCK", "BEGIN", "COMMIT", "START", "ANALYZE", "NOTIFY"}:
            if head == "SET" and second == "ROLE":
                self.add(
                    s, "DATA_MUTATION", "SET ROLE changes the privileges later statements use."
                )
            return
        if head in {"COMMENT", "SECURITY"} or (head == "GRANT"):
            return
        if head == "REVOKE":
            self.add(
                s, "BEHAVIOR_CHANGE", "Revoking privileges can refuse existing writers.", RUNTIME
            )
            return
        if head == "TRUNCATE":
            self.add(s, "DESTRUCTIVE", "TRUNCATE removes every row.")
            return
        if head == "DELETE":
            if "WHERE" in words:
                self.add(s, "DATA_MUTATION", "DELETE removes rows while migrating.")
            else:
                self.add(s, "DESTRUCTIVE", "DELETE without WHERE removes every row.")
            return
        if head in {"INSERT", "UPDATE", "MERGE", "COPY"}:
            self.add(s, "DATA_MUTATION", f"{head} changes rows while migrating.")
            return
        if head in {"WITH", "SELECT", "VALUES", "TABLE", "EXPLAIN", "SHOW"}:
            self.query(s, words)
            return
        if head in {
            "CALL",
            "DO",
            "EXECUTE",
            "PERFORM",
            "REFRESH",
            "CLUSTER",
            "VACUUM",
            "IMPORT",
            "LOAD",
            "PREPARE",
        }:
            effect = "DATA_MUTATION"
            if head == "DO" and any(BODY_DDL.search(body_code(b, s.line)) for b in s.bodies):
                effect = (
                    "DESTRUCTIVE"
                    if re.search(
                        r"\b(DROP|TRUNCATE)\b",
                        " ".join(body_code(b, s.line) for b in s.bodies),
                        re.I,
                    )
                    else effect
                )
            self.add(s, effect, f"{head} executes code whose effect cannot be established.")
            return
        if head == "REINDEX":
            self.add(s, "BEHAVIOR_CHANGE", "REINDEX rebuilds indexes and blocks writers.", RUNTIME)
            return
        if head == "DROP":
            self.drop(s, words)
            return
        if head == "CREATE":
            self.create(s, words, upper)
            return
        if head == "ALTER":
            self.alter(s, words, upper)
            return
        self.add(
            s, "DATA_MUTATION", f"Unrecognised statement {head}; safety cannot be established."
        )

    def query(self, s: Statement, words: list[str]) -> None:
        if {"INSERT", "UPDATE", "DELETE", "MERGE"} & set(words):
            self.add(s, "DATA_MUTATION", "Data-modifying query changes rows while migrating.")
        elif "INTO" in words:
            self.add(s, "DATA_MUTATION", "SELECT INTO creates and fills a table while migrating.")
        elif calls_functions(s.code) or s.bodies:
            self.add(s, "DATA_MUTATION", "Query calls functions whose side effects are unknown.")

    def drop(self, s: Statement, words: list[str]) -> None:
        kind = words[1] if len(words) > 1 else ""
        if "CASCADE" in words:
            self.add(s, "DESTRUCTIVE", "DROP ... CASCADE can remove dependent tables or columns.")
        elif kind in BEHAVIOR_DROPS:
            self.add(
                s,
                "BEHAVIOR_CHANGE",
                f"Dropping a {kind.lower()} changes runtime behaviour.",
                RUNTIME,
            )
        elif kind in DESTRUCTIVE_DROPS:
            self.add(s, "DESTRUCTIVE", f"DROP {kind} removes stored data or definitions.")
        else:
            self.add(s, "DESTRUCTIVE", f"DROP {kind} is not recognised; treated as destructive.")

    def create(self, s: Statement, words: list[str], upper: str) -> None:  # noqa: C901
        rest = [
            w
            for w in words[1:]
            if w
            not in {
                "OR",
                "REPLACE",
                "TEMP",
                "TEMPORARY",
                "UNLOGGED",
                "GLOBAL",
                "LOCAL",
                "UNIQUE",
                "TRUSTED",
                "RECURSIVE",
                "CONSTRAINT",
            }
        ]
        kind = rest[0] if rest else ""
        replace = re.match(r"\s*CREATE\s+OR\s+REPLACE\b", upper) is not None
        if kind in {"FUNCTION", "PROCEDURE"}:
            self.add(
                s,
                "BEHAVIOR_CHANGE",
                f"Defines a {kind.lower()}; callers change behaviour.",
                RUNTIME,
            )
            self.findings.extend(runtime_body(s, kind.title()))
        elif kind == "TRIGGER" or kind == "EVENT":
            self.add(
                s,
                "BEHAVIOR_CHANGE",
                "Trigger changes future write behaviour; it does not fire while migrating.",
                RUNTIME,
            )
        elif kind in {"RULE", "POLICY"}:
            self.add(
                s, "BEHAVIOR_CHANGE", f"{kind.title()} changes future reads or writes.", RUNTIME
            )
        elif kind == "VIEW":
            if replace:
                self.add(
                    s, "BEHAVIOR_CHANGE", "Replacing a view changes what readers see.", RUNTIME
                )
        elif kind == "MATERIALIZED":
            if not re.search(r"\bWITH\s+NO\s+DATA\b", upper):
                self.add(s, "DATA_MUTATION", "Materialized view runs its query while migrating.")
        elif kind == "TABLE":
            if re.search(r"\bAS\b\s*(\(\s*)?(SELECT|WITH|VALUES|TABLE|EXECUTE)\b", upper):
                self.add(s, "DATA_MUTATION", "CREATE TABLE AS fills a table while migrating.")
            elif re.search(r"\bPARTITION\s+OF\b", upper):
                self.add(
                    s, "BEHAVIOR_CHANGE", "New partition changes where rows are routed.", RUNTIME
                )
        elif kind == "EXTENSION":
            self.add(s, "BEHAVIOR_CHANGE", "Extension scripts add functions and types.", RUNTIME)
        elif kind in {
            "INDEX",
            "SCHEMA",
            "TYPE",
            "SEQUENCE",
            "DOMAIN",
            "STATISTICS",
            "COLLATION",
            "AGGREGATE",
            "OPERATOR",
            "CAST",
            "TEXT",
        }:
            return
        else:
            self.add(s, "DATA_MUTATION", f"CREATE {kind} is not recognised; fails closed.")

    def alter(self, s: Statement, words: list[str], upper: str) -> None:
        kind = words[1] if len(words) > 1 else ""
        if kind == "TABLE":
            body = re.sub(
                r"^\s*ALTER\s+TABLE\s+(IF\s+EXISTS\s+)?(ONLY\s+)?[\w.$]+\s*\*?", "", upper
            )
            for action in top_level_commas(body):
                self.table_action(s, action.strip())
        elif kind == "TYPE":
            if re.search(r"\bADD\s+VALUE\b", upper):
                return
            if re.search(r"\b(RENAME|OWNER|SET\s+SCHEMA)\b", upper):
                self.add(
                    s, "BEHAVIOR_CHANGE", "Renaming or moving a type changes callers.", RUNTIME
                )
            else:
                self.add(s, "DATA_MUTATION", "ALTER TYPE can rewrite stored values.")
        elif kind == "SEQUENCE":
            if re.search(r"\b(RESTART|START)\b", upper):
                self.add(s, "DATA_MUTATION", "Restarting a sequence can reissue existing keys.")
            else:
                self.add(s, "BEHAVIOR_CHANGE", "ALTER SEQUENCE changes future values.", RUNTIME)
        elif kind == "MATERIALIZED" and re.search(r"\b(SET\s+TABLESPACE|CLUSTER)\b", upper):
            self.add(s, "DATA_MUTATION", "Rewrites a materialized view.")
        elif kind in {
            "INDEX",
            "VIEW",
            "MATERIALIZED",
            "FUNCTION",
            "PROCEDURE",
            "TRIGGER",
            "POLICY",
            "SCHEMA",
            "DOMAIN",
            "EXTENSION",
            "RULE",
            "STATISTICS",
            "DEFAULT",
            "EVENT",
            "AGGREGATE",
        }:
            self.add(s, "BEHAVIOR_CHANGE", f"ALTER {kind} changes runtime behaviour.", RUNTIME)
        else:
            self.add(s, "DATA_MUTATION", f"ALTER {kind} is not recognised; fails closed.")

    def table_action(self, s: Statement, action: str) -> None:  # noqa: C901, PLR0911, PLR0912
        def add(effect: str, reason: str, timing: str = IMMEDIATE) -> None:
            self.add(s, effect, reason, timing)

        if re.match(r"ADD\s+(CONSTRAINT|PRIMARY|UNIQUE|CHECK|FOREIGN|EXCLUDE)\b", action):
            add("BEHAVIOR_CHANGE", "New constraint restricts future writes.", RUNTIME)
        elif re.match(r"ADD\b", action):
            column = re.sub(r"^ADD\s+(COLUMN\s+)?(IF\s+NOT\s+EXISTS\s+)?", "", action)
            if re.search(r"\bGENERATED\b.*\bSTORED\b", column):
                add("DATA_MUTATION", "Stored generated column rewrites every row.")
            elif match := re.search(r"\bDEFAULT\b(.*)", column):
                expression = default_expression(match[1])
                calls = {m.upper() for m in re.findall(r"([A-Za-z_][\w$.]*)\s*\(", expression)}
                keywords = set(re.findall(r"[A-Z_]+", expression))
                if calls - STABLE_DEFAULTS or "NEXTVAL" in keywords:
                    add("DATA_MUTATION", "Volatile default fills every existing row.")
                else:
                    add(
                        "BEHAVIOR_CHANGE",
                        "Default applies to existing rows and future inserts.",
                        RUNTIME,
                    )
            if re.search(r"\b(REFERENCES|CHECK|UNIQUE|PRIMARY)\b", column):
                add("BEHAVIOR_CHANGE", "Column constraint restricts future writes.", RUNTIME)
        elif re.match(r"DROP\b", action) and not re.match(r"DROP\s+CONSTRAINT\b", action):
            add("DESTRUCTIVE", "Dropping a column removes stored data.")
        elif re.match(r"DROP\s+CONSTRAINT\b", action):
            add(
                "DESTRUCTIVE" if "CASCADE" in action else "BEHAVIOR_CHANGE",
                "Dropping a constraint changes which writes are accepted.",
                RUNTIME,
            )
        elif re.match(r"ALTER\b", action):
            if re.search(r"\b(TYPE|SET\s+DATA\s+TYPE)\b", action):
                add("DATA_MUTATION", "Changing a column type rewrites stored values.")
            elif re.search(r"\b(SET\s+EXPRESSION|ADD\s+GENERATED|DROP\s+EXPRESSION)\b", action):
                add("DATA_MUTATION", "Changing a generated column rewrites stored values.")
            else:
                add("BEHAVIOR_CHANGE", "Column default, nullability or storage changes.", RUNTIME)
        elif (
            re.match(r"VALIDATE\s+CONSTRAINT\b", action)
            or re.match(r"(ENABLE|DISABLE|FORCE|NO\s+FORCE)\b", action)
            or re.match(r"(RENAME|OWNER|SET\s+SCHEMA|CLUSTER\s+ON|SET\s+WITHOUT|REPLICA)\b", action)
        ):
            add("BEHAVIOR_CHANGE", "Table definition or trigger behaviour changes.", RUNTIME)
        elif re.match(r"SET\s*\(|RESET\s*\(|SET\s+STATISTICS|ALTER\s+CONSTRAINT", action):
            add("BEHAVIOR_CHANGE", "Table storage or constraint settings change.", RUNTIME)
        elif re.match(r"(SET\s+(LOGGED|UNLOGGED|TABLESPACE|ACCESS\s+METHOD))\b", action):
            add("DATA_MUTATION", "Rewrites the table.")
        elif re.match(r"(DETACH|NO\s+INHERIT)\b", action):
            add("DESTRUCTIVE", "Detaching removes rows from the parent table.")
        else:
            add(
                "DATA_MUTATION",
                f"ALTER TABLE action {action.split()[0] if action else ''}"
                " is not recognised; fails closed.",
            )


@dataclass(frozen=True)
class Analysis:
    effect: str  # the strongest effect found; UNSUPPORTED is reported separately
    findings: tuple[Finding, ...]
    unsupported: tuple[Finding, ...]
    target_tables: tuple[str, ...] = ()  # existing tables the migration writes or alters
    created_tables: tuple[str, ...] = ()
    creates_triggers: bool = False
    # Why target_tables may miss a written table. Empty only when every write is accounted for.
    target_gaps: tuple[str, ...] = ()

    @property
    def immediate_data_change(self) -> bool:
        return any(
            f.timing == IMMEDIATE and rank(f.effect) >= rank("DATA_MUTATION") for f in self.findings
        )

    @property
    def runtime_behavior_change(self) -> bool:
        return any(f.timing == RUNTIME for f in self.findings)

    def describe(self) -> dict[str, object]:
        return {
            "detected_effect": self.effect,
            "immediate_data_change": self.immediate_data_change,
            "runtime_behavior_change": self.runtime_behavior_change,
            "target_tables": list(self.target_tables),
            "created_tables": list(self.created_tables),
            "creates_triggers": self.creates_triggers,
            "target_gaps": list(self.target_gaps),
            "findings": [f.describe() for f in (*self.unsupported, *self.findings)],
        }


def analyze(up_sql: str, first_line: int = 1) -> Analysis:
    """Analyze the Goose Up section. Raises ``SQLSyntaxError`` if it cannot be split."""
    analyzer = Analyzer()
    for statement in split(up_sql, first_line):
        analyzer.statement(statement)
    unsupported = tuple(f for f in analyzer.findings if f.effect == "UNSUPPORTED")
    findings = tuple(f for f in analyzer.findings if f.effect != "UNSUPPORTED")
    effect = max((f.effect for f in findings), key=rank, default="ADDITIVE_MIGRATION")
    return Analysis(
        effect,
        findings,
        unsupported,
        tuple(analyzer.target_tables),
        tuple(analyzer.created_tables),
        analyzer.creates_triggers,
        tuple(analyzer.target_gaps),
    )
