"""Select CI jobs from the exact Git trees compared by the workflow."""

from __future__ import annotations

import argparse
import ast
import functools
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path

VERSION = "5"
STORAGE = frozenset({"storage", "storage-identity", "storage-recovery"})
FULL = STORAGE | {"python", "go", "rust", "frontend", "browser", "live", "policy"}
JOBS = FULL | {"go-serving", "rehearsal"}
INTEGRATION = STORAGE | {"live", "go-serving"}
# Jobs that run manifest integration tests and can narrow them to a focused list.
SHARD_JOBS = STORAGE | {"live"}
SHA = re.compile(r"[a-f0-9]{40}")
ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOTS = (
    "go",
    "web",
    "python/football/src",
    "tests/integration",
    "compose.yaml",
    "compose.worktree.yaml",
    "infrastructure",
)
SCRIPT_REFERENCE = re.compile(
    r"""scripts[/.]([A-Za-z0-9_/-]+(?:\.[A-Za-z0-9_-]+)?)|"""
    r"""from scripts import ([A-Za-z0-9_, \t]+)"""
)
RESEARCH = [
    "acquire",
    "analyze",
    "audit",
    "benchmark",
    "build_historical",
    "fit",
    "gate5",
    "inspect",
    "investigate_pitchapi",
    "prepare_full_coverage",
    "prepare_pitchapi",
    "project_v4",
    "qualify",
    "rivalry",
    "run",
    "screen",
    "stage_phase3a",
    "verify_phase3a",
]
DELIVERY = frozenset(
    f"scripts/{name}.py"
    for name in (
        "install_pr_delivery",
        "pr_assessment",
        "pr_ci_settings",
        "pr_controller",
        "pr_delivery",
        "pr_follow_ups",
        "pr_freshness",
        "pr_github",
        "pr_policy",
        "pr_review_checks",
        "pr_review_refresh",
        "pr_service",
        "pr_settings",
    )
) | {
    ".github/workflows/pr-delivery-events.yml",
    "schemas/contracts/pr-self-review.schema.json",
    "tests/test_pr_delivery.py",
    "tests/test_pr_review_refresh.py",
    "AGENTS.md",
    "CLAUDE.md",
}
RELEASE_DECISIONS = frozenset(
    f"scripts/{name}.py"
    for name in ("release_agent", "release_preflight", "release_risk", "release_sql")
)
LOCAL = {
    "scripts/bootstrap.sh",
    "scripts/doctor.sh",
    "scripts/check_docs.py",
    "scripts/dev.sh",
    "scripts/dev_watch.py",
    "scripts/check_architecture_boundaries.py",
    "scripts/verify_code_intelligence.py",
    "scripts/code-intelligence.sh",
    "scripts/verify_pretraining_snapshot.py",
}
CI_POLICY = {
    ".github/workflows/ci-performance.yml",
    "scripts/ci_performance.py",
    "tests/test_ci_change_classification.py",
    "tests/test_ci_performance.py",
}
NUMERICAL = (
    "python/football/src/football/forecasting/dixon_coles*.py",
    "python/football/tests/test_dixon_coles_shared_match_pace.py",
    "python/football/tests/test_market_projection.py",
)
PYTHON_RUNTIME = STORAGE | {"python", "live"}
WEB_LIVE = (
    "web/app/api/*",
    "web/lib/api.ts",
    "web/lib/admin-server.ts",
    "web/lib/contracts.ts",
    "web/lib/live-events.ts",
    "web/lib/*resolution*.ts",
    "web/lib/owner-session.ts",
    "web/package.json",
    "web/pnpm-lock.yaml",
    "web/next.config.*",
    "web/playwright*.config.*",
    "web/e2e/*backend*",
    "web/e2e/*real*",
    "web/e2e/resolution-*.spec.ts",
)
WEB_STATIC = ("web/*.test.*", "web/*.spec.*", "web/eslint.config.*", "web/vitest.config.*")
PROSE = ("*.md", "*.mdx", "*.rst")


@dataclass(frozen=True)
class Scope:
    reason: str
    jobs: frozenset[str] = frozenset()
    go_checks: bool = False
    numerical: bool = False
    # Python unit tests this change can affect; None means the whole suite.
    tests: frozenset[str] | None = None
    # Integration test files this change can affect; None means every test in the
    # shards this scope selects (other shards keep their own focus).
    integration_tests: frozenset[str] | None = None
    # The core shard also runs the Go database suites (storage and app) when focused.
    go_database: bool = False
    # Files whose behaviour this input changes; select() classifies each as changed.
    consumers: tuple[str, ...] = ()
    # Narrow Python tests to the dependents of this module instead of the path itself.
    test_proxy: str = ""
    # Shards that run every test even when integration_tests is a focused list.
    full_shards: frozenset[str] = frozenset()

    @classmethod
    def full(cls, reason: str) -> Scope:
        return cls(reason, FULL, go_checks=True, numerical=True, go_database=True)


@dataclass(frozen=True)
class Change:
    path: str
    status: str
    # The changed input whose consumer this path is; empty for a path in the diff.
    via: str = ""


@dataclass
class Selection:
    base: str
    head: str
    mode: str
    changes: list[tuple[Change, Scope]] = field(default_factory=list)
    extra: Scope = Scope("component-selection")
    # Manifest integration test file -> the plan job whose shard runs it.
    shards: dict[str, str] = field(default_factory=dict)

    @property
    def scopes(self) -> list[Scope]:
        return [self.extra, *(scope for _, scope in self.changes)]

    def shard_jobs(self, scope: Scope) -> set[str]:
        """The shards a scope runs: those it names, plus each focused test's own shard."""
        named = set(scope.jobs & SHARD_JOBS)
        if scope.integration_tests is not None:
            named |= {self.shards[t] for t in scope.integration_tests if t in self.shards}
        return named

    @property
    def go_database(self) -> bool:
        return any(scope.go_database for scope in self.scopes)

    @property
    def integration_focus(self) -> dict[str, str]:
        """Each selected shard's tests: `all`, or the space-separated affected files.

        Fallback is per shard: a scope without a known affected-test set widens only
        the shards it selects. Only a pull request narrows; main and scheduled runs
        keep every test of every selected shard.
        """
        focus: dict[str, str] = {}
        narrow = self.mode == "pr" and bool(self.shards)
        for job in sorted(self.raw_jobs & SHARD_JOBS):
            owners = [scope for scope in self.scopes if job in self.shard_jobs(scope)]
            if not narrow or any(
                scope.integration_tests is None or job in scope.full_shards for scope in owners
            ):
                focus[job] = "all"
                continue
            tests = sorted(
                {
                    test
                    for scope in owners
                    for test in scope.integration_tests or ()
                    if self.shards.get(test) == job
                }
            )
            if any(not re.fullmatch(r"tests/integration/test_[A-Za-z0-9_]+\.py", t) for t in tests):
                focus[job] = "all"
            else:
                focus[job] = " ".join(tests) or "none"
        return focus

    @property
    def raw_jobs(self) -> set[str]:
        jobs: set[str] = set()
        for scope in self.scopes:
            jobs |= scope.jobs | self.shard_jobs(scope)
            if scope.go_database and scope.jobs:
                jobs.add("storage")  # the core shard runs the Go database suites
        if "browser" in jobs:
            jobs.add("frontend")
        return jobs

    @property
    def jobs(self) -> set[str]:
        jobs = self.raw_jobs
        focus = self.integration_focus
        # Focused verification: a shard with no affected test is omitted, except the
        # core shard when it runs the Go database suites or applies new migrations.
        for job, tests in focus.items():
            if tests == "none" and not (job == "storage" and self.go_database):
                jobs.discard(job)
        if jobs & INTEGRATION:
            jobs.add("go")
        if "live" in jobs:
            jobs.update(("frontend", "browser"))
        if "browser" in jobs:
            jobs.add("frontend")
        # A full core run (or its Go database suites) includes the Go serving checks.
        if "storage" in jobs and (focus.get("storage") == "all" or self.go_database):
            jobs.discard("go-serving")
        return jobs

    @property
    def reason(self) -> str:
        if self.extra.reason != "component-selection":
            return self.extra.reason
        scopes = [scope for _, scope in self.changes]
        if wide := next((scope.reason for scope in scopes if scope.jobs == FULL), None):
            return wide
        if not self.jobs:
            return "documentation-only"
        if self.jobs == {"policy"}:
            return (
                "delivery-policy"
                if any(s.reason == "delivery-policy" for s in scopes)
                else "ci-policy"
            )
        return "component-selection"

    @property
    def python_tests(self) -> str:
        """`all`, `none`, or the space-separated unit test files the Python job runs.

        Only a pull request narrows the suite; main and scheduled runs keep the whole
        suite and its coverage gate. Any Python owner without a known test set widens
        the run to every test.
        """
        if "python" not in self.jobs:
            return "none"
        selected = [scope for scope in self.scopes if "python" in scope.jobs]
        if self.mode != "pr" or not selected or any(s.tests is None for s in selected):
            return "all"
        tests = sorted(set().union(*(scope.tests or () for scope in selected)))
        if any(not re.fullmatch(r"[A-Za-z0-9_./-]+\.py", test) for test in tests):
            return "all"
        return " ".join(tests) or "none"

    @property
    def integration_tests(self) -> str:
        """`all`, `none`, or every focused shard's test files, for single-list callers.

        `all` when any selected shard runs in full; `integration_focus` keeps the
        per-shard detail that local CI runs.
        """
        focus = {job: tests for job, tests in self.integration_focus.items() if job in self.jobs}
        if not focus:
            return "none"
        if "all" in focus.values():
            return "all"
        tests = sorted({t for tests in focus.values() if tests != "none" for t in tests.split()})
        return " ".join(tests) or "none"

    @property
    def wide_reasons(self) -> list[str]:
        """Why any part of the plan runs without a focused test list: `path: reason`."""
        found = []
        if self.extra.reason != "component-selection":
            found.append(f"(selection): {self.extra.reason}")
        for change, scope in self.changes:
            wide = []
            if scope.jobs == FULL:
                wide.append("full CI")
            elif self.mode == "pr":
                if scope.integration_tests is None and scope.jobs & SHARD_JOBS:
                    wide.append("all tests in " + ", ".join(sorted(scope.jobs & SHARD_JOBS)))
                if "python" in scope.jobs and scope.tests is None:
                    wide.append("all Python unit tests")
            if wide:
                via = f" (consumer of {change.via})" if change.via else ""
                found.append(f"{change.path}{via}: {scope.reason} -> {'; '.join(wide)}")
        return found

    def outputs(self) -> dict[str, str]:
        scopes = self.scopes
        focus = {job: tests for job, tests in self.integration_focus.items() if job in self.jobs}
        return {
            "policy_version": VERSION,
            # GitHub Actions drops empty job outputs, even on successful jobs.
            "base": self.base or "unavailable",
            "sha": self.head,
            "mode": self.mode,
            "integration": str(bool(self.jobs & INTEGRATION)).lower(),
            "plan": json.dumps(sorted(self.jobs), separators=(",", ":")),
            "go_checks": str(any(scope.go_checks for scope in scopes)).lower(),
            "numerical": str(any(scope.numerical for scope in scopes)).lower(),
            "go_database": str(self.go_database and "storage" in self.jobs).lower(),
            "reason": self.reason,
            "python_tests": self.python_tests,
            "integration_tests": self.integration_tests,
            "integration_focus": json.dumps(focus, separators=(",", ":"), sort_keys=True),
        }


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE).stdout


def matches(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def grep(revision: str, pattern: str, paths: tuple[str, ...], fixed: bool = False) -> list[str]:
    flags = "-IF" if fixed else "-IE"
    result = subprocess.run(
        ["git", "grep", flags, "-e", pattern, revision, "--", *paths],
        stdout=subprocess.PIPE,
        check=False,
    )
    if result.returncode not in {0, 1}:
        raise subprocess.CalledProcessError(result.returncode, result.args)
    return result.stdout.decode(errors="replace").splitlines()


def references(text: str, scripts: set[str]) -> set[str]:
    found: set[str] = set()
    for match in SCRIPT_REFERENCE.finditer(text):
        raw, imports = match.groups()
        if raw:
            found.update({f"scripts/{raw}", f"scripts/{raw.split('.')[0]}.py"} & scripts)
        else:
            found.update(
                {f"scripts/{name.strip().split(' as ', 1)[0]}.py" for name in imports.split(",")}
                & scripts
            )
    return found


# A mention on a comment line (Go, TypeScript, SQL, shell, Python) runs nothing.
COMMENT = re.compile(r"\s*(?://|/\*|\*|--|#)")


def runtime_references(
    revision: str, paths: tuple[str, ...], scripts: set[str]
) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    prefix = f"{revision}:"
    for line in grep(revision, r"scripts[/.]|from scripts import", paths):
        path, _, contents = line.removeprefix(prefix).partition(":")
        if COMMENT.match(contents):
            continue
        found.setdefault(path, set()).update(references(contents, scripts))
    for line in grep(revision, r"from scripts import[[:space:]]*\(", paths):
        path = line.removeprefix(prefix).partition(":")[0]
        tree = ast.parse(git("show", f"{revision}:{path}"), filename=path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "scripts":
                found.setdefault(path, set()).update(
                    {f"scripts/{alias.name}.py" for alias in node.names} & scripts
                )
    return found


def runtime_consumers(revision: str) -> dict[str, set[str]]:
    """Each script the runtime reaches -> the runtime files (outside scripts/) reaching it.

    A runtime file reaches the scripts it names and, transitively, the scripts those
    name. Its own classification then decides what a change to the script can affect.
    """
    scripts = set(
        git("ls-tree", "-r", "--name-only", revision, "--", "scripts").decode().splitlines()
    )
    edges = runtime_references(revision, ("scripts",), scripts)
    consumers: dict[str, set[str]] = {}
    for root, named in runtime_references(revision, RUNTIME_ROOTS, scripts).items():
        reached, pending = set(named), list(named)
        while pending:
            added = edges.get(pending.pop(), set()) - reached
            pending.extend(added)
            reached.update(added)
        for script in reached:
            consumers.setdefault(script, set()).add(root)
    return consumers


def runtime_scripts(revision: str) -> set[str]:
    return set(runtime_consumers(revision))


UNIT_TEST_ROOTS = ("tests", "python/football/tests")
MODULE_REFERENCE = re.compile(
    r"""\b(scripts|tests)[/.]([A-Za-z0-9_]+)|from (scripts|tests) import ([A-Za-z0-9_, \t]+)"""
)
# Tests that inspect the whole repository (tracked files, boundaries) or build a
# script path from a variable can depend on any script, so every targeted run
# includes them.
REPOSITORY_WIDE = (
    r"ls-files|check_architecture_boundaries|ROOT\)?\.r?glob\(|os\.walk\("
    r"""|["']scripts["'] /|Path\(["']scripts["']\)|f["']scripts/\{"""
)


def unit_module(path: str) -> bool:
    """A top-level script or unit test module whose importers the graph can find."""
    parent, name = path.rsplit("/", 1) if "/" in path else ("", path)
    if parent == "scripts":
        return name.endswith(".py") and name != "__init__.py"
    return parent in UNIT_TEST_ROOTS and fnmatchcase(name, "test_*.py")


def parenthesized_imports(
    revision: str, roots: tuple[str, ...], modules: set[str]
) -> list[tuple[str, str]]:
    """(importer, module name) for each `from scripts import (...)` in a known module."""
    found = []
    prefix = f"{revision}:"
    for line in grep(revision, r"from (scripts|tests) import[[:space:]]*\(", roots):
        path = line.removeprefix(prefix).partition(":")[0]
        if path not in modules:
            continue
        for node in ast.walk(ast.parse(git("show", f"{revision}:{path}"), filename=path)):
            if isinstance(node, ast.ImportFrom) and node.module in {"scripts", "tests"}:
                found += [(path, f"{node.module}/{alias.name}") for alias in node.names]
    return found


@dataclass
class UnitTests:
    """Which unit test files import, run or name each script or test module."""

    modules: set[str]
    importers: dict[str, set[str]]
    wide: set[str]

    @classmethod
    def load(cls, revision: str) -> UnitTests:
        """Edges are textual: an import, a `scripts/x.py` path or a `scripts.x` name in
        any form counts, so a mention in a docstring only adds tests."""
        roots = ("scripts", *UNIT_TEST_ROOTS)
        listed = git("ls-tree", "-r", "--name-only", revision, "--", *roots).decode()
        modules = {path for path in listed.splitlines() if unit_module(path)}
        by_name = {path.removesuffix(".py"): path for path in modules if path.count("/") == 1}
        importers: dict[str, set[str]] = {}
        prefix = f"{revision}:"

        def edge(target: str, path: str) -> None:
            if target in by_name and by_name[target] != path:
                importers.setdefault(by_name[target], set()).add(path)

        for line in grep(revision, r"(scripts|tests)[/.]|from (scripts|tests) import", roots):
            path, _, contents = line.removeprefix(prefix).partition(":")
            if path not in modules:
                continue
            for match in MODULE_REFERENCE.finditer(contents):
                package, name, from_package, names = match.groups()
                if package:
                    edge(f"{package}/{name}", path)
                for imported in (names or "").split(","):
                    edge(f"{from_package}/{imported.strip().split(' as ', 1)[0]}", path)
        for path, target in parenthesized_imports(revision, roots, modules):
            edge(target, path)
        wide = {
            line.removeprefix(prefix).partition(":")[0]
            for line in grep(revision, REPOSITORY_WIDE, UNIT_TEST_ROOTS)
        }
        return cls(modules, importers, wide)

    def dependents(self, path: str) -> frozenset[str]:
        reached, pending = {path}, [path]
        while pending:
            added = self.importers.get(pending.pop(), set()) - reached
            reached.update(added)
            pending.extend(added)
        return frozenset(
            test
            for test in reached | self.wide
            if test in self.modules and test.rpartition("/")[2].startswith("test_")
        )


# Python owners whose unit tests the import graph can narrow on a pull request.
TARGETED = frozenset(
    {
        "python-unit",
        "numerical-regression",
        "research-or-local-tools",
        "release-preflight",
        "runtime-script",
        "operations-script",
        "release-operation",
        "release-operation-resume",
    }
)


@functools.cache
def unit_tests(revision: str) -> UnitTests:
    return UnitTests.load(revision)


@functools.cache
def source_graph(revision: str) -> IntegrationGraph:
    return IntegrationGraph.load(revision)


def source_unit_tests(path: str, head: str) -> frozenset[str] | None:
    """Unit tests a Python source change can affect: importers, textual references
    to the scripts and test modules that reach it, and repository-wide tests."""
    found = source_graph(head).affected_units(path)
    if found is None:
        return None
    graph = unit_tests(head)
    reached = source_graph(head).reach(path, go=False)
    extra = set().union(*(graph.dependents(p) for p in reached if p in graph.modules))
    return frozenset(found | extra | {t for t in graph.wide if t in graph.modules})


def target_tests(changes: list[tuple[Change, Scope]], head: str) -> list[tuple[Change, Scope]]:
    """Narrow each targetable owner's Python tests to the modules that depend on it."""
    result = []
    for change, scope in changes:
        subject = scope.test_proxy or change.path
        if change.status in {"A", "M"} and scope.tests is None and "python" in scope.jobs:
            if scope.reason in TARGETED and subject in unit_tests(head).modules:
                scope = replace(scope, tests=unit_tests(head).dependents(subject))
            elif (
                scope.reason in SOURCE_TARGETED
                and subject.startswith(PYTHON_SOURCE)
                and subject.endswith(".py")
            ):
                scope = replace(scope, tests=source_unit_tests(subject, head))
        result.append((change, scope))
    return result


PYTHON_SOURCE = "python/football/src/"
INTEGRATION_ROOT = "tests/integration/"
DOTTED = re.compile(
    r"\b(football(?:\.[A-Za-z_][A-Za-z0-9_]*)+|tests\.integration\.[A-Za-z_][A-Za-z0-9_]*)"
)
# The `football` console script (pyproject) runs football.cli.
CONSOLE = re.compile(
    r"""\b(?:uv run|-m)(?: --?\S+)* football\b(?!\.)|[\[(]\s*["']football["']\s*,"""
)
# Integration tests that start the Go API also run the Python modules it spawns.
GO_API_USERS = re.compile(r"football-api|go/api|go run")
# pytest loads these for every integration test: reaching them affects every test.
SHARED_HARNESS = ("tests/integration/conftest.py", "tests/integration/isolation_site/")
# Owners whose integration shards the import graph can narrow on a pull request.
INTEGRATION_TARGETED = frozenset(
    {
        "python-worker-consumers",
        "forecast-and-state-consumers",
        "integration-helper",
        "python-storage",
    }
)
# Owners whose integration shards narrow to the tests that start the Go API.
GO_API_TARGETED = frozenset({"go-api-consumers", "storage-operations"})
# Python source owners whose unit tests the import graph narrows on a pull request.
SOURCE_TARGETED = frozenset(
    {"python-worker-consumers", "forecast-and-state-consumers", "python-unit", "python-storage"}
)
GRAPH_ROOTS = (PYTHON_SOURCE, "tests/", "python/football/tests/", "scripts/")


def unit_test(path: str) -> bool:
    return unit_module(path) and path.rpartition("/")[2].startswith("test_")


def blobs(revision: str, paths: list[str]) -> dict[str, bytes]:
    """Read many files of one revision with a single `git cat-file --batch`."""
    request = "".join(f"{revision}:{path}\n" for path in paths).encode()
    output = subprocess.run(
        ["git", "cat-file", "--batch"], input=request, capture_output=True, check=True
    ).stdout
    found, offset = {}, 0
    for path in paths:
        end = output.index(b"\n", offset)
        header = output[offset:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise ValueError(f"Unreadable dependency input: {path}")
        start = end + 1
        found[path] = output[start : start + int(header[2])]
        offset = start + int(header[2]) + 1
    return found


def module_name(path: str) -> str:
    name = path.removeprefix(PYTHON_SOURCE).removesuffix(".py").replace("/", ".")
    return name.removesuffix(".__init__")


MODULE_FLAG = re.compile(r"(?:^|\s)-m\s+(football(?:\.[A-Za-z_][A-Za-z0-9_]*)+)")


def executable_dotted_names(path: str, data: bytes, tree: ast.AST | None = None) -> set[str]:
    """Dotted module names referenced by executable string literals (no docstrings or comments)."""
    parsed = tree if tree is not None else ast.parse(data, filename=path)
    docstrings: set[int] = set()
    for node in ast.walk(parsed):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            docstrings.add(id(node.body[0].value))
    in_tests_or_scripts = path.startswith(("tests/", "python/football/tests/", "scripts/"))
    found: set[str] = set()
    for node in ast.walk(parsed):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            stripped = node.value.strip()
            if DOTTED.fullmatch(stripped):
                found.add(stripped)
            elif in_tests_or_scripts:
                found.update(MODULE_FLAG.findall(node.value))
    return found


def imported_names(path: str, data: bytes, tree: ast.AST | None = None) -> set[str]:
    """Absolute module names a file imports, with relative imports resolved."""
    own = module_name(path)
    package = own if path.endswith("/__init__.py") else own.rpartition(".")[0]
    names: set[str] = set()
    parsed = tree if tree is not None else ast.parse(data, filename=path)
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                anchor = ".".join(parts[: len(parts) - node.level + 1])
                base = f"{anchor}.{base}" if base else anchor
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


@dataclass
class IntegrationGraph:
    """Which integration test files can execute each Python source module.

    Edges are imports (absolute and relative), dotted module names anywhere in the
    text (`python -m football.x`, string imports), the `football` console script,
    package ancestors, and the Go API: a module the Go API spawns reaches every
    integration test that starts the Go API.
    """

    importers: dict[str, set[str]]
    go_entries: set[str]
    go_users: set[str]

    @classmethod
    def load(cls, revision: str) -> IntegrationGraph:
        listed = (
            git(
                "ls-tree",
                "-r",
                "--name-only",
                revision,
                "--",
                "python/football/src",
                "tests",
                "python/football/tests",
                "scripts",
                "go",
            )
            .decode()
            .splitlines()
        )
        sources = [path for path in listed if path.endswith(".py") and path.startswith(GRAPH_ROOTS)]
        go_files = [p for p in listed if p.endswith(".go") and not p.endswith("_test.go")]
        by_name = {module_name(path): path for path in sources}
        importers: dict[str, set[str]] = {}

        def targets(name: str) -> set[str]:
            parts = name.split(".")
            return {
                by_name[prefix]
                for end in range(len(parts), 0, -1)
                if (prefix := ".".join(parts[:end])) in by_name
            }

        texts = blobs(revision, sources)
        go_users = set()
        for path, data in texts.items():
            text = data.decode("utf-8", "replace")
            tree = ast.parse(data, filename=path)
            names = executable_dotted_names(path, data, tree=tree)
            if CONSOLE.search(text):
                names.add("football.cli")
            if path.startswith(INTEGRATION_ROOT) and GO_API_USERS.search(text):
                go_users.add(path)
            names |= imported_names(path, data, tree=tree)
            for name in names:
                for target in targets(name) - {path}:
                    importers.setdefault(target, set()).add(path)
        go_text = b"\n".join(blobs(revision, go_files).values()).decode("utf-8", "replace")
        go_entries = set().union(*(targets(name) for name in DOTTED.findall(go_text)))
        return cls(importers, go_entries, go_users)

    def reach(self, path: str, go: bool = True) -> set[str]:
        reached, pending = {path}, [path]
        while pending:
            current = pending.pop()
            added = set(self.importers.get(current, ()))
            if go and current in self.go_entries:
                added |= self.go_users
            added -= reached
            reached |= added
            pending.extend(added)
        return reached

    def affected(self, path: str) -> frozenset[str] | None:
        """Integration test files that can run `path`; None when every test can."""
        reached = self.reach(path)
        if any(p.startswith(SHARED_HARNESS) for p in reached):
            return None
        return frozenset(p for p in reached if fnmatchcase(p, "tests/integration/test_*.py"))

    def affected_units(self, path: str) -> frozenset[str] | None:
        """Unit test files that import or name `path`, directly or through other
        modules; None when a shared unit-test fixture module reaches it."""
        reached = self.reach(path, go=False)
        if any(p.endswith("/conftest.py") and not p.startswith(INTEGRATION_ROOT) for p in reached):
            return None
        return frozenset(p for p in reached if unit_test(p))


def target_integration(
    changes: list[tuple[Change, Scope]], head: str
) -> list[tuple[Change, Scope]]:
    """Narrow each targetable owner's integration shards to the tests that reach it."""
    result = []
    for change, scope in changes:
        if scope.integration_tests is None and change.status in {"A", "M"}:
            if change.path.endswith(".py") and (
                scope.reason in INTEGRATION_TARGETED or scope.reason.startswith("integration-test-")
            ):
                scope = replace(scope, integration_tests=source_graph(head).affected(change.path))
            elif scope.reason in GO_API_TARGETED:
                scope = replace(scope, integration_tests=frozenset(source_graph(head).go_users))
        result.append((change, scope))
    return result


def documentation(path: str, revisions: tuple[str, str]) -> Scope | None:
    if matches(path, PROSE):
        return Scope("prose")
    if not path.startswith("docs/") or not path.endswith(".json"):
        return None
    excludes = tuple(f":(exclude,glob)**/{pattern}" for pattern in PROSE)
    paths = (*excludes, f":(exclude,top,literal){path}")
    if any(grep(rev, Path(path).name, paths, fixed=True) for rev in revisions):
        return input_scope(path, revisions, "referenced-docs-input")
    return Scope("unreferenced-docs-input")


def makefile(base: str) -> Scope:
    tool = ROOT / ".github/scripts/classify_makefile.py"
    try:
        jobs = set(subprocess.check_output(["python3", tool, base], text=True).split())
    except (OSError, subprocess.CalledProcessError):
        return Scope.full("uncertain-makefile")
    # Developer-tooling targets name the scripts they run; those scripts are
    # classified as changed (their tests), not the whole repository.
    scripts = tuple(
        sorted(job.removeprefix("script:") for job in jobs if job.startswith("script:"))
    )
    jobs -= {f"script:{path}" for path in scripts}
    if not (jobs or scripts) or not jobs <= JOBS | {"go_checks", "numerical"}:
        return Scope.full("makefile-shared")
    selected = frozenset(jobs & JOBS)
    if "storage" in selected:
        selected |= STORAGE
    return Scope(
        "makefile-targets",
        selected,
        "go_checks" in jobs,
        "numerical" in jobs,
        tests=None if selected else frozenset(),
        consumers=scripts,
    )


def delivery_ignore(base: str, head: str) -> bool:
    diff = git(
        "diff", "--no-ext-diff", "--no-textconv", "--unified=0", base, head, "--", ".gitignore"
    )
    rules = [line for line in diff.splitlines() if line.startswith((b"+", b"-"))][2:]
    return bool(rules) and all(
        re.fullmatch(rb"[+-]CURRENT_TASK(?:_[A-Z0-9]+)*\.md", line) for line in rules
    )


def script_scope(path: str, runtime: dict[str, set[str]]) -> Scope:
    if path in RELEASE_DECISIONS:
        return Scope("release-preflight", frozenset({"python", "storage-recovery"}))
    if path in runtime:
        # Its runtime consumers are classified as changed; its importers' unit tests run.
        consumers = tuple(sorted(runtime[path]))
        return Scope("runtime-script", frozenset({"python"}), consumers=consumers)
    if path in DELIVERY:
        return Scope("delivery-policy", frozenset({"policy"}))
    if path in CI_POLICY:
        return Scope("ci-policy", frozenset({"policy"}))
    if path in LOCAL or any(fnmatchcase(path, f"scripts/{prefix}_*.py") for prefix in RESEARCH):
        return Scope("research-or-local-tools", frozenset({"python"}))
    if path.endswith(".py") and path != "scripts/__init__.py":
        # No runtime file reaches it: an operations, release or CI tool. Its unit tests
        # and the recovery shard (real release, backup and restore tests) in full run.
        return Scope(
            "operations-script",
            frozenset({"python", "storage-recovery"}),
            full_shards=frozenset({"storage-recovery"}),
        )
    return Scope.full("ci-or-operations")


def go_scope(path: str) -> Scope:
    if matches(
        path,
        (
            "go/api/internal/storage/*",
            "go/api/cmd/storage/*",
            "go/api/internal/testdb/*",
            "go/api/internal/app/admin_backup*",
            "go/api/internal/app/admin_storage*",
            "go/api/internal/app/admin_release*",
            "go/api/internal/app/migration_*",
            "go/api/go.mod",
            "go/api/go.sum",
        ),
    ):
        # Go storage, backup and release code: the Go database suites, the recovery
        # shard in full and the integration tests that start the Go API.
        return Scope(
            "storage-operations",
            frozenset({"go", "go-serving", "storage", "storage-recovery"}),
            go_checks=True,
            go_database=True,
            full_shards=frozenset({"storage-recovery"}),
        )
    if matches(
        path,
        (
            "go/api/internal/app/http_limits*.go",
            "go/api/internal/app/fixture_serving_database_test.go",
        ),
    ):
        return Scope("go-http-limits", frozenset({"go", "go-serving"}), go_checks=True)
    if path == ".golangci.yml":
        return Scope("go-tooling", frozenset({"go"}), go_checks=True)
    if path.endswith("_test.go"):
        # Go tests run in test-go; database-backed ones in the core shard's Go suites.
        return Scope(
            "go-db-tests",
            frozenset({"go", "storage"}),
            go_checks=True,
            integration_tests=frozenset(),
            go_database=True,
        )
    # Integration tests that start the Go API, the serving checks and the web clients.
    return Scope(
        "go-api-consumers",
        frozenset({"go", "go-serving", "storage", "frontend", "live", "browser"}),
        go_checks=True,
        go_database=True,
    )


def python_scope(path: str) -> Scope:
    root = "python/football/src/football/"
    if matches(path, NUMERICAL):
        return Scope("numerical-regression", frozenset({"python"}), numerical=True)
    if path.startswith(root + "storage/"):
        # Integration and unit tests narrow by the import graph; the recovery shard
        # (backup and restore) and the Go database suites always run.
        return Scope(
            "python-storage",
            STORAGE | {"python", "go", "live"},
            go_database=True,
            full_shards=frozenset({"storage-recovery"}),
        )
    if path.startswith(tuple(root + name for name in ("forecasting/", "datasets/", "temporal/"))):
        return Scope("forecast-and-state-consumers", PYTHON_RUNTIME, numerical=True)
    if not path.startswith("python/football/src/") or path.startswith(
        (root + "normalization/", root + "reports/")
    ):
        return Scope("python-unit", frozenset({"python"}))
    return Scope("python-worker-consumers", PYTHON_RUNTIME)


def web_scope(path: str) -> Scope:
    # A standalone browser spec still needs browsers, regardless of its suffix.
    if not path.startswith("web/e2e/") and matches(path, WEB_STATIC):
        return Scope("web-test-tooling", frozenset({"frontend"}))
    if matches(path, WEB_LIVE):
        return Scope("web-live-contracts", frozenset({"frontend", "live", "browser"}))
    return Scope("web-ui-and-accessibility", frozenset({"frontend", "browser"}))


GO_DB_TEST_PATTERN = re.compile(
    r"func Test(?:Database|StorageDatabase|StorageAdmin|ReadCacheRedis)"
    r"|TEST_DATABASE_URL|\btestdb\."
)


def _go_test_is_unit_only(path: str, revisions: tuple[str, str]) -> bool:
    if path.endswith("_database_test.go"):
        return False
    for rev in reversed(revisions):
        if not rev:
            continue
        probe = subprocess.run(
            ["git", "cat-file", "-e", f"{rev}:{path}"],
            capture_output=True,
            check=False,
        )
        if probe.returncode == 0:
            data = blobs(rev, [path])[path].decode("utf-8", "replace")
            return not bool(GO_DB_TEST_PATTERN.search(data))
    return False


def owned_path(path: str, revisions: tuple[str, str], runtime: dict[str, set[str]]) -> Scope:
    if path.startswith("scripts/"):
        return script_scope(path, runtime)
    if path == "schemas/contracts/pr-self-review.schema.json" and any(
        grep(rev, Path(path).name, RUNTIME_ROOTS, fixed=True) for rev in revisions
    ):
        return Scope.full("shared-contract")
    if path in DELIVERY or (path == ".gitignore" and delivery_ignore(*revisions)):
        return Scope("delivery-policy", frozenset({"policy"}))
    if path in CI_POLICY:
        return Scope("ci-policy", frozenset({"policy"}))
    if scope := infrastructure_scope(path, revisions):
        return scope
    if doc := documentation(path, revisions):
        return doc
    for patterns, classify in OWNERS:
        if matches(path, patterns):
            scope = classify(path)
            if scope.reason == "go-db-tests" and _go_test_is_unit_only(path, revisions):
                return Scope("go-unit-tests", frozenset({"go"}), go_checks=True)
            return scope
    return input_scope(path, revisions, "unclassified-path")


def infrastructure_scope(path: str, revisions: tuple[str, str]) -> Scope | None:
    """Workflows, system-wide files, the integration harness and data inputs."""
    if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path):
        # Hosted workflow definitions: actionlint and the CI policy tests check them.
        return Scope("ci-workflow", frozenset({"policy"}))
    python_module = path.startswith(PYTHON_SOURCE) and path.endswith(".py")
    for patterns, reason in INPUT_PATHS:
        if matches(path, patterns) and not python_module:
            return input_scope(path, revisions, reason)
    for patterns, reason in FULL_PATHS:
        if matches(path, patterns):
            return Scope.full(reason)
    if path.startswith(INTEGRATION_ROOT):
        return integration_support(path, revisions)
    return None


# Genuinely system-wide inputs: every job, every test.
FULL_PATHS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("infrastructure/migrations/*",), "migrations"),
    (
        (
            ".github/*.yml",
            ".github/actions/*",
            ".github/scripts/*",
            "compose*.yaml",
            "infrastructure/*",
        ),
        "ci-or-operations",
    ),
    (("pyproject.toml", "uv.lock", ".python-version"), "python-runtime"),
    (
        ("tests/test_release_rehearsal.py", "tests/test_release_backup_store.py"),
        "release-rehearsal",
    ),
)
# Data and contract inputs: whatever reads them is classified as changed.
INPUT_PATHS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        (
            "docs/project-status.json",
            "docs/evidence/owner-decision-*.json",
            "docs/evidence/v4-issue-02-*.json",
            "docs/evaluation/*.json",
            "docs/contracts/*.json",
            "schemas/*",
            "*.schema.json",
        ),
        "shared-contract",
    ),
    (("config/*", "data/*"), "shared-input"),
    # A template no service loads: the environment contract check and its tests read it.
    ((".env.example",), "environment-template"),
    # Release registries (exemptions, adoptions, resumes): read by the release tooling.
    (("infrastructure/release/*.json", "infrastructure/release/*/*.json"), "release-input"),
    (("python/football/src/football/contracts/*",), "shared-input"),
)
# More readers than this is a system-wide input: every job runs.
MAX_CONSUMERS = 60
REFERENCE_EXCLUDES = (
    *(f":(exclude,glob)**/{pattern}" for pattern in PROSE),
    ":(exclude)docs/evidence",
    ":(exclude)docs/governance",
    ":(exclude)docs/references",
    ":(exclude)infrastructure/migrations",
)


def referencing(revision: str, pattern: str, fixed: bool = True, lines: bool = False) -> list[str]:
    """Files (or `file:line` matches) outside prose and dated records naming `pattern`."""
    prefix = f"{revision}:"
    flags = ("-IF" if fixed else "-IE") + ("" if lines else "l")
    result = subprocess.run(
        ["git", "grep", flags, "-e", pattern, revision, "--", ".", *REFERENCE_EXCLUDES],
        stdout=subprocess.PIPE,
        check=False,
    )
    if result.returncode not in {0, 1}:
        raise subprocess.CalledProcessError(result.returncode, result.args)
    return [line.removeprefix(prefix) for line in result.stdout.decode().splitlines()]


def input_consumers(path: str, revisions: tuple[str, str]) -> set[str]:
    """Files that read an input: they name the file, or name its directory without
    naming one of its other entries (a directory scan, glob or computed name)."""
    name, directory = Path(path).name, str(Path(path).parent)
    found: set[str] = set()
    for revision in revisions:
        found |= set(referencing(revision, name))
        if directory == ".":
            continue
        listing = subprocess.run(
            ["git", "ls-tree", "--name-only", f"{revision}:{directory}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        ).stdout.decode()
        others = set(listing.split()) - {name}
        last = re.escape(Path(directory).name)
        # The bare name counts only where a path is built: `/ "config"`, Join("config").
        built = rf"(/|[Jj]oin\(|resolve\(|path\.|Path\()[^\n]*[\"']{last}[\"']"
        pattern = f"{re.escape(directory)}/|{built}"
        for match in referencing(revision, pattern, fixed=False, lines=True):
            file, _, text = match.partition(":")
            after = re.findall(rf"{re.escape(directory)}/([A-Za-z0-9_.-]+)", text)
            quoted = set(re.findall(r"[\"']([A-Za-z0-9_.-]+)[\"']", text))
            if not (set(after) & others or quoted & others):
                found.add(file)
    return found - {path}


def input_scope(path: str, revisions: tuple[str, str], reason: str) -> Scope:
    """A data or contract input affects exactly what reads it."""
    consumers = input_consumers(path, revisions)
    if len(consumers) > MAX_CONSUMERS:
        return Scope.full(f"{reason}-wide")
    # Repository-wide unit tests (tracked-file scans, boundary checks) read every input.
    units = unit_tests(revisions[1])
    wide = frozenset(test for test in units.wide if unit_test(test))
    return Scope(reason, frozenset({"python"}), tests=wide, consumers=tuple(sorted(consumers)))


def integration_support(path: str, revisions: tuple[str, str]) -> Scope:
    """Integration harness: shared modules widen every shard; helpers and data narrow."""
    if path.startswith(SHARED_HARNESS) or path == INTEGRATION_ROOT + "__init__.py":
        return Scope("integration-harness", SHARD_JOBS | {"go"}, go_database=True)
    if path.endswith(".py"):
        return Scope("integration-helper", SHARD_JOBS | {"go"})
    return input_scope(path, revisions, "integration-fixture")


def rust_scope(_path: str) -> Scope:
    return Scope("rust-workspace", frozenset({"rust"}))


OWNERS = (
    (("python/football/src/*", "python/football/tests/*", "tests/test_*.py"), python_scope),
    (("go/api/*", ".golangci.yml"), go_scope),
    (("rust/*", "Cargo.toml", "Cargo.lock", "rust-toolchain.toml"), rust_scope),
    (("web/*",), web_scope),
)


def release_declaration(path: str, head: str) -> Scope:
    """Only a validated NONE declaration has no runtime consumers."""
    try:
        value = json.loads(git("show", f"{head}:{path}"))
    except (ValueError, subprocess.CalledProcessError):
        return Scope.full("release-operation")
    if value == {"version": 1, "classification": "NONE", "operations": []}:
        return Scope("release-declaration-none")
    # Release-safety (always run) validates every declaration against the tree; the
    # release tooling's unit tests cover how the agent registers and runs it.
    return Scope(
        "release-operation",
        frozenset({"python", "policy"}),
        test_proxy="scripts/release_operations.py",
    )


INTEGRATION_MANIFEST = "scripts/storage-integration-tests.txt"
# Manifest group → the plan job whose integration shard runs it.
GROUP_JOBS = {
    "critical": "storage",
    "feature": "storage",
    "storage": "storage",
    "identity": "storage-identity",
    "recovery": "storage-recovery",
    "live": "live",
}
DECLARATION = re.compile(rb"-- matchforge-release: (\{.*\})")


def manifest_rows(revision: str) -> list[list[str]] | None:
    try:
        text = git("show", f"{revision}:{INTEGRATION_MANIFEST}").decode()
    except (subprocess.CalledProcessError, UnicodeDecodeError):
        return None
    return [line.split() for line in text.splitlines() if line.strip()]


def integration_test_scope(path: str, revisions: tuple[str, str], added: bool = False) -> Scope:
    """An integration test owned by one group runs that group's shard only."""
    owners = []
    for revision in revisions:
        rows = manifest_rows(revision) or []
        owners.append([row[0] for row in rows if len(row) == 2 and row[1] == path])
    head = owners[1]
    if len(head) == 1 and head[0] in GROUP_JOBS and owners[0] == ([] if added else head):
        group = head[0]
        return Scope(f"integration-test-{group}", frozenset({"policy", GROUP_JOBS[group]}))
    return Scope.full("integration-harness")


def manifest_scope(revisions: tuple[str, str]) -> Scope:
    """Shard registrations only: the shards that gain or lose a test run, plus policy."""
    before, after = (manifest_rows(revision) for revision in revisions)
    if before is None or after is None:
        return Scope.full("integration-harness")
    old, new = {tuple(row) for row in before}, {tuple(row) for row in after}
    changed = old ^ new
    if len(old) != len(before) or len(new) != len(after) or not changed:
        return Scope.full("integration-harness")
    if not all(
        len(row) == 2
        and row[0] in GROUP_JOBS
        and fnmatchcase(row[1], "tests/integration/test_*.py")
        for row in changed
    ):
        return Scope.full("integration-harness")
    jobs = {GROUP_JOBS[row[0]] for row in changed}
    added = frozenset(row[1] for row in new - old)
    return Scope("integration-registration", frozenset({"policy", *jobs}), integration_tests=added)


def migration_declaration(path: str, revisions: tuple[str, str]) -> Scope:
    """A change to the release declaration line alone leaves the executed SQL as it was.

    The release agent's own rules (release-safety, always run) recheck the declared
    effect against the SQL, and the policy job runs their tests. Anything else in a
    migration, including other comments or goose annotations, runs full CI.
    """
    text = git("diff", "--no-ext-diff", "--no-textconv", "--unified=0", *revisions, "--", path)
    raw = text.splitlines()
    start = next((index for index, line in enumerate(raw) if line.startswith(b"@@")), len(raw))
    hunks = [line for line in raw[start:] if line.startswith(b"@@")]
    lines = [line for line in raw[start:] if line.startswith((b"+", b"-"))]
    removed = [line[1:] for line in lines if line.startswith(b"-")]
    added = [line[1:] for line in lines if line.startswith(b"+")]
    if hunks != [b"@@ -1 +1 @@"] or len(removed) != 1 or len(added) != 1:
        return Scope.full("migrations")
    for line in (*removed, *added):
        match = DECLARATION.fullmatch(line)
        try:
            if match is None or not isinstance(json.loads(match.group(1)), dict):
                return Scope.full("migrations")
        except ValueError:
            return Scope.full("migrations")
    return Scope("migration-declaration", frozenset({"policy"}))


SQL_OBJECT = re.compile(
    r"""\b(?:TABLE|VIEW|FUNCTION|PROCEDURE|TRIGGER|SEQUENCE|TYPE|POLICY|ROLE|SCHEMA"""
    r"""|REFERENCES|TO|FROM|EXISTS)\s+(?:ONLY\s+)?"""
    r"""((?:"?[A-Za-z_][A-Za-z0-9_]*"?\.)?"?[A-Za-z_][A-Za-z0-9_]*"?)""",
    re.IGNORECASE,
)
# Triggers, rules, policies and unique indexes change how writes to their table behave.
SQL_ON = re.compile(
    r"""\b(?:TRIGGER|RULE|POLICY|UNIQUE\s+INDEX)\b.*?\bON\s+(?:ONLY\s+)?"""
    r"""((?:"?[A-Za-z_][A-Za-z0-9_]*"?\.)?"?[A-Za-z_][A-Za-z0-9_]*"?)""",
    re.IGNORECASE | re.DOTALL,
)
SQL_INDEX = re.compile(
    r"""\bINDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+(?:NOT\s+)?EXISTS\s+)?([A-Za-z_."]+)""", re.I
)
DOLLAR = re.compile(r"\$([A-Za-z_]*)\$.*?\$\1\$", re.DOTALL)
DML = re.compile(r"\s*(?:INSERT|UPDATE|DELETE|SELECT|WITH|VALUES|TRUNCATE)\b", re.IGNORECASE)
SQL_WORDS = frozenset(
    {
        *("all", "current_user", "each", "exists", "false", "function", "if", "new"),
        *("not", "null", "old", "only", "public", "role", "schema", "select"),
        *("session_user", "statement", "table", "trigger", "true", "default"),
        *("cascade", "restrict", "temporary", "temp", "nothing"),
    }
)
# Integration tests that inspect the whole catalog (grants, roles, triggers) run for
# every new migration, whichever objects it names.
SCHEMA_WIDE = (
    r"information_schema|pg_catalog|pg_class|pg_proc|pg_trigger|pg_roles"
    r"|has_table_privilege|has_function_privilege|role_table_grants"
)
MIGRATION_ROOTS = ("tests", "python/football/src", "python/football/tests", "scripts", "go/api")
MAX_MIGRATION_CONSUMERS = 150


def migration_names(sql: str) -> set[str]:
    """Objects a migration's schema statements create, alter, drop or grant.

    Data statements (INSERT, UPDATE, DELETE) change no fresh test database, so their
    tables do not count. Function bodies count only through the function's name; a
    DO block's body is read whole, since it can run any statement.
    """
    up = re.split(r"--\s*\+goose\s+Down", sql, maxsplit=1, flags=re.IGNORECASE)[0]
    text = re.sub(r"--[^\n]*", "", up)
    blocks = [
        match.group(0)
        for match in DOLLAR.finditer(text)
        if re.search(r"\bDO\s*$", text[: match.start()], re.IGNORECASE)
    ]
    names = set()
    for statement in [*DOLLAR.sub(" ", text).split(";"), *blocks]:
        if DML.match(statement):
            continue
        for pattern in (SQL_OBJECT, SQL_ON, SQL_INDEX):
            for match in pattern.finditer(statement):
                name = match.group(1).rsplit(".", 1)[-1].strip('"').lower()
                if len(name) >= 4 and name not in SQL_WORDS:
                    names.add(name)
    return names


def migration_scope(path: str, head: str) -> Scope:
    """A new migration affects what names the objects it creates, alters or grants.

    Every selected shard applies all migrations (twice) to a fresh database, the
    core shard runs the Go database suites, and release-safety checks the SQL.
    Tests that read the objects by name, Python and Go code that does (and the tests
    reaching that code), schema-wide catalog tests and the unit tests that read
    migration files run as well.
    """

    def files(lines: list[str]) -> set[str]:
        return {line.removeprefix(f"{head}:").partition(":")[0] for line in lines}

    # Unit tests run no database: only those that read migration files are affected.
    tests = {
        test
        for test in files(grep(head, "infrastructure/migrations", UNIT_TEST_ROOTS, fixed=True))
        if unit_test(test)
    }
    wide = Scope(
        "migrations-wide",
        STORAGE | {"go", "python"},
        tests=frozenset(tests),
        go_database=True,
    )
    names = migration_names(git("show", f"{head}:{path}").decode("utf-8", "replace"))
    if not names:
        # A data-only migration: its own tests (by version), catalog tests, Go suites.
        version = Path(path).stem.partition("_")[0]
        names = {version} if len(version) >= 8 else set()
    found = subprocess.run(
        ["git", "grep", "-lIwF", "-e", path, *(f"-e{name}" for name in sorted(names)), head, "--"]
        + list(MIGRATION_ROOTS),
        stdout=subprocess.PIPE,
        check=False,
    )
    if found.returncode not in {0, 1}:
        raise subprocess.CalledProcessError(found.returncode, found.args)
    consumers = {line.partition(":")[2] for line in found.stdout.decode().splitlines()}
    if len(consumers) > MAX_MIGRATION_CONSUMERS:
        return wide
    graph = source_graph(head)
    integration = {
        test
        for test in files(grep(head, SCHEMA_WIDE, ("tests/integration",)))
        if fnmatchcase(test, "tests/integration/test_*.py")
    }
    jobs = {"go", "storage", "python"}
    for consumer in consumers:
        if consumer.startswith("go/"):
            integration |= graph.go_users
            jobs.add("go-serving")
        elif consumer.endswith(".py"):
            affected = graph.affected(consumer)
            if affected is None:
                return wide
            integration |= affected
    return Scope(
        "migrations",
        frozenset(jobs),
        integration_tests=frozenset(integration),
        tests=frozenset(tests),
        go_database=True,
    )


DATA_SUFFIXES = frozenset({".json", ".yaml", ".yml", ".txt", ".csv", ".toml"})
SYSTEM_FILES = ("compose*.yaml", ".env.example", "pyproject.toml", ".github/*", "uv.lock")


def makefile_consumer(source: str, head: str) -> Scope:
    """The Makefile reads an input or runs a script: what its reading targets check."""
    name, directory = Path(source).name, f"{Path(source).parent}/"
    target, readers = "", set()
    for line in git("show", f"{head}:Makefile").decode().splitlines():
        if match := re.match(r"([A-Za-z0-9_.%/ -]+?)\s*:(?![=:])", line):
            target = match.group(1)
        if name in line or (directory != "./" and directory in line):
            readers.add(target)
    if any(word in target for target in readers for word in ("integration", "postgres")):
        return Scope("makefile-integration-input", SHARD_JOBS | {"go"}, go_database=True)
    # Checks the Python and policy jobs run (project-status-check, docs-check, lint).
    return Scope("makefile-check-input", frozenset({"python", "policy"}), tests=frozenset())


def consumer_scope(
    path: str, revisions: tuple[str, str], runtime: dict[str, set[str]], source: str = ""
) -> Scope:
    """How a file that reads a changed input or runs a changed script is affected."""
    if path == "Makefile" and source:
        return makefile_consumer(source, revisions[1])
    if path.startswith("infrastructure/release/operation-resumes/"):
        # Pinned script hashes; the resume tooling's tests decide what a change means.
        return Scope(
            "release-operation-resume",
            frozenset({"python"}),
            test_proxy="scripts/release_operation_resume.py",
        )
    if fnmatchcase(path, "infrastructure/migrations/*.sql"):
        return Scope("migration-text")  # SQL executes no script and reads no file
    # A test that reads the input runs; its own change classification does not apply.
    if unit_test(path):
        return Scope("consumer-test", frozenset({"python"}), tests=frozenset({path}))
    if fnmatchcase(path, "tests/integration/test_*.py"):
        return Scope("consumer-test", integration_tests=frozenset({path}))
    if path.endswith("_test.go"):
        return Scope(
            "consumer-test",
            frozenset({"go", "storage"}),
            go_checks=True,
            integration_tests=frozenset(),
            go_database=True,
        )
    # A data file that reads another (a manifest naming an input) passes it on.
    if Path(path).suffix in DATA_SUFFIXES and not matches(path, SYSTEM_FILES):
        return input_scope(path, revisions, "input-consumer")
    return path_scope(Change(path, "M"), revisions, runtime)


def expand(
    changes: list[tuple[Change, Scope]],
    revisions: tuple[str, str],
    runtime: dict[str, set[str]],
) -> list[tuple[Change, Scope]]:
    """Add every consumer of a changed input or runtime script, transitively."""
    seen = {change.path for change, _ in changes}
    result, pending = [], list(changes)
    while pending:
        change, scope = pending.pop(0)
        result.append((change, scope))
        for path in sorted(scope.consumers):
            if path not in seen:
                seen.add(path)
                consumer = Change(path, "M", via=change.via or change.path)
                pending.append((consumer, consumer_scope(path, revisions, runtime, change.path)))
    return result


def path_scope(change: Change, revisions: tuple[str, str], runtime: dict[str, set[str]]) -> Scope:
    path = change.path
    if path == "Makefile" and change.status in {"A", "M"}:
        return makefile(revisions[0])
    if change.status in {"A", "M"} and fnmatchcase(path, "tests/integration/test_*.py"):
        return integration_test_scope(path, revisions, added=change.status == "A")
    if change.status == "M" and path == INTEGRATION_MANIFEST:
        return manifest_scope(revisions)
    if change.status == "M" and fnmatchcase(path, "infrastructure/migrations/*.sql"):
        return migration_declaration(path, revisions)
    if change.status == "A" and fnmatchcase(path, "infrastructure/migrations/*.sql"):
        return migration_scope(path, revisions[1])
    if change.status == "A" and fnmatchcase(path, "infrastructure/release/operations/*.json"):
        return release_declaration(path, revisions[1])
    scope = owned_path(path, revisions, runtime)
    if change.status in {"A", "M"} or scope.reason in {"prose", "unreferenced-docs-input"}:
        return scope
    return Scope.full("removed-or-type-changed-input")


def diff(base: str, head: str) -> list[Change]:
    raw = git(
        "diff",
        "--raw",
        "-z",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        base,
        head,
        "--",
    ).split(b"\0")
    changes = []
    if len(raw) % 2 != 1 or raw[-1]:
        raise ValueError("Invalid Git diff output")
    for index in range(0, len(raw) - 1, 2):
        header, name = raw[index : index + 2]
        old_mode, mode, _old_hash, _hash, status = header.decode().removeprefix(":").split()
        if not {old_mode, mode} <= {"100644", "100755", "000000"}:
            status = "T"
        changes.append(Change(os.fsdecode(name), status))
    return changes


def single_main_merge(base: str, head: str) -> bool:
    parents = [
        line[7:].decode()
        for line in git("cat-file", "commit", head).split(b"\n\n", 1)[0].splitlines()
        if line.startswith(b"parent ")
    ]
    return len(parents) == 2 and parents[0] == base


def select(base: str, mode: str, head: str) -> Selection:
    if not SHA.fullmatch(head) or head != git("rev-parse", "HEAD").decode().strip():
        raise ValueError("CI checkout does not match the workflow SHA")
    if mode == "scheduled":
        return Selection("", head, mode, extra=Scope("scheduled", FULL | {"rehearsal"}, True, True))
    if (
        not SHA.fullmatch(base)
        or subprocess.run(
            ["git", "cat-file", "-e", f"{base}^{{commit}}"],
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        != 0
    ):
        return Selection("", head, mode, extra=Scope.full("comparison-unavailable"))

    subprocess.run(["git", "diff", "--check", base, head], stdout=sys.stderr, check=True)
    result = Selection(base, head, mode)
    revisions = base, head
    try:
        changes = diff(*revisions)
        runtime: dict[str, set[str]] = {}
        for revision in revisions:
            for script, users in runtime_consumers(revision).items():
                runtime.setdefault(script, set()).update(users)
        scoped = [(change, path_scope(change, revisions, runtime)) for change in changes]
        result.changes = expand(scoped, revisions, runtime)
        if mode == "pr":
            result.changes = target_integration(target_tests(result.changes, head), head)
            result.shards = {
                row[1]: GROUP_JOBS[row[0]]
                for row in manifest_rows(head) or []
                if len(row) == 2 and row[0] in GROUP_JOBS
            }
    except (OSError, ValueError, SyntaxError, subprocess.CalledProcessError):
        result.extra = Scope.full("dependency-analysis-unavailable")

    # Fresh tests on the actual merge SHA. A group of merges, protected release
    # paths, or an uncertain event boundary still gets comprehensive CI.
    if mode == "main" and (not single_main_merge(base, head) or result.jobs & {"storage-recovery"}):
        result.extra = Scope.full("main-high-risk")
    return result


def summary(selection: Selection) -> str:
    out = selection.outputs()
    base = selection.base or "unavailable"
    lines = [
        f"### CI plan ({out['reason']})",
        "",
        f"Policy {VERSION}, {selection.mode}, commit `{selection.head}`, base `{base}`.",
        "",
        "| Changed path | Direct ownership / downstream consumers | Jobs |",
        "| --- | --- | --- |",
    ]
    for change, scope in selection.changes:
        path = json.dumps(change.path, ensure_ascii=True).replace("|", r"\|").replace("`", "&#96;")
        jobs = ", ".join(sorted(scope.jobs)) or "baseline"
        lines.append(f"| {change.status} `{path}` | {scope.reason} | {jobs} |")
    estimate = "15–19 minutes" if selection.jobs >= FULL else "1–5 minutes for ordinary changes"
    lines += [
        "",
        f"Selected jobs: {', '.join(sorted(selection.jobs)) or 'baseline only'}.",
        f"Omitted jobs: {', '.join(sorted(JOBS - selection.jobs)) or 'none'}.",
        "Omitted jobs have no affected owner. Core storage includes Go serving.",
        f"Python unit tests: {selection.python_tests}.",
        f"Integration tests: {selection.integration_tests}.",
        f"Integration focus by shard: {selection.outputs()['integration_focus']}.",
        f"Full-scope reasons: {'; '.join(selection.wide_reasons) or 'none'}.",
        f"Advisory budget: {estimate}. See CI timings for observed duration.",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="?", default="")
    parser.add_argument("mode", nargs="?", choices=("pr", "main", "scheduled"), default="pr")
    parser.add_argument(
        "--explain", action="store_true", help="emit the plan and path owners as JSON"
    )
    args = parser.parse_args()
    head = os.environ.get("GITHUB_SHA") or git("rev-parse", "HEAD").decode().strip()
    selection = select(args.base, args.mode, head)
    if args.explain:
        print(
            json.dumps(
                {
                    **selection.outputs(),
                    "plan": sorted(selection.jobs),
                    "wide_reasons": selection.wide_reasons,
                    "paths": [
                        {
                            "status": change.status,
                            "path": change.path,
                            "via": change.via,
                            "owner": scope.reason,
                            "jobs": sorted(scope.jobs),
                        }
                        for change, scope in selection.changes
                    ],
                }
            )
        )
        return
    if filename := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(filename, "a", encoding="utf-8") as stream:
            stream.write(summary(selection))
    for key, value in selection.outputs().items():
        print(f"{key}={value}")


if __name__ == "__main__":
    main()
