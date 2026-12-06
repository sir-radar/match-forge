"""Select CI jobs from the exact Git trees compared by the workflow."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path

VERSION = "4"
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
PYTHON_RUNTIME = STORAGE | {"python", "go", "frontend", "browser", "live"}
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
    # Integration test files this change can affect; None means every selected shard.
    integration_tests: frozenset[str] | None = None

    @classmethod
    def full(cls, reason: str) -> Scope:
        return cls(reason, FULL, go_checks=True, numerical=True)


@dataclass(frozen=True)
class Change:
    path: str
    status: str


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
    def jobs(self) -> set[str]:
        jobs = self.component_jobs
        focus = self.integration_tests
        if focus not in {"all", "none"} or (focus == "none" and jobs & SHARD_JOBS):
            # Focused verification: keep only the shards that run an affected test.
            needed = {self.shards[test] for test in focus.split() if test in self.shards}
            jobs -= SHARD_JOBS - needed
        return jobs

    @property
    def component_jobs(self) -> set[str]:
        jobs = set(self.extra.jobs).union(*(scope.jobs for _, scope in self.changes))
        if jobs & INTEGRATION:
            jobs.add("go")
        if "live" in jobs:
            jobs.update(("frontend", "browser"))
        if "browser" in jobs:
            jobs.add("frontend")
        if "storage" in jobs:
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
        scopes = [self.extra, *(scope for _, scope in self.changes)]
        selected = [scope for scope in scopes if "python" in scope.jobs]
        if self.mode != "pr" or not selected or any(s.tests is None for s in selected):
            return "all"
        tests = sorted(set().union(*(scope.tests or () for scope in selected)))
        if any(not re.fullmatch(r"[A-Za-z0-9_./-]+\.py", test) for test in tests):
            return "all"
        return " ".join(tests) or "none"

    @property
    def integration_tests(self) -> str:
        """`all`, `none`, or the space-separated integration test files the shards run.

        Only a pull request narrows the shards; main and scheduled runs keep every
        test. Any change selecting a shard without a known affected-test set (Go,
        migrations, shared contracts, harness, storage, scripts, release paths) runs
        every selected shard in full.
        """
        jobs = self.component_jobs
        if not jobs & SHARD_JOBS:
            return "none"
        scopes = [self.extra, *(scope for _, scope in self.changes)]
        selected = [scope for scope in scopes if scope.jobs & SHARD_JOBS]
        if (
            self.mode != "pr"
            or not selected
            or not self.shards
            or any(s.integration_tests is None for s in selected)
        ):
            return "all"
        tests = sorted(set().union(*(scope.integration_tests or () for scope in selected)))
        if any(not re.fullmatch(r"tests/integration/test_[A-Za-z0-9_]+\.py", t) for t in tests):
            return "all"
        return " ".join(test for test in tests if test in self.shards) or "none"

    def outputs(self) -> dict[str, str]:
        scopes = [self.extra, *(scope for _, scope in self.changes)]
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
            "reason": self.reason,
            "python_tests": self.python_tests,
            "integration_tests": self.integration_tests,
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


def runtime_references(
    revision: str, paths: tuple[str, ...], scripts: set[str]
) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    prefix = f"{revision}:"
    for line in grep(revision, r"scripts[/.]|from scripts import", paths):
        path, _, contents = line.removeprefix(prefix).partition(":")
        found.setdefault(path, set()).update(references(contents, scripts))
    for line in grep(revision, r"from scripts import[[:space:]]*\(", paths):
        path = line.removeprefix(prefix).partition(":")[0]
        tree = ast.parse(git("show", f"{revision}:{path}"), filename=path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "scripts":
                found[path].update({f"scripts/{alias.name}.py" for alias in node.names} & scripts)
    return found


def runtime_scripts(revision: str) -> set[str]:
    scripts = set(
        git("ls-tree", "-r", "--name-only", revision, "--", "scripts").decode().splitlines()
    )
    edges = runtime_references(revision, ("scripts",), scripts)
    reached = set().union(*runtime_references(revision, RUNTIME_ROOTS, scripts).values())
    pending = list(reached)
    while pending:
        added = edges.get(pending.pop(), set()) - reached
        pending.extend(added)
        reached.update(added)
    return reached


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
    {"python-unit", "numerical-regression", "research-or-local-tools", "release-preflight"}
)


def target_tests(changes: list[tuple[Change, Scope]], head: str) -> list[tuple[Change, Scope]]:
    """Narrow each targetable owner's Python tests to the modules that depend on it."""
    if not any(scope.reason in TARGETED and unit_module(change.path) for change, scope in changes):
        return changes
    graph = UnitTests.load(head)
    return [
        (
            change,
            replace(scope, tests=graph.dependents(change.path))
            if scope.reason in TARGETED
            and change.status in {"A", "M"}
            and change.path in graph.modules
            else scope,
        )
        for change, scope in changes
    ]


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
INTEGRATION_TARGETED = frozenset({"python-worker-consumers", "forecast-and-state-consumers"})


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


def imported_names(path: str, data: bytes) -> set[str]:
    """Absolute module names a file imports, with relative imports resolved."""
    own = module_name(path)
    package = own if path.endswith("/__init__.py") else own.rpartition(".")[0]
    names: set[str] = set()
    for node in ast.walk(ast.parse(data, filename=path)):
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
                "tests/integration",
                "go",
            )
            .decode()
            .splitlines()
        )
        sources = [
            path
            for path in listed
            if path.endswith(".py") and path.startswith((PYTHON_SOURCE, INTEGRATION_ROOT))
        ]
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
            names = set(DOTTED.findall(text))
            if CONSOLE.search(text):
                names.add("football.cli")
            if path.startswith(INTEGRATION_ROOT) and GO_API_USERS.search(text):
                go_users.add(path)
            names |= imported_names(path, data)
            for name in names:
                for target in targets(name) - {path}:
                    importers.setdefault(target, set()).add(path)
        go_text = b"\n".join(blobs(revision, go_files).values()).decode("utf-8", "replace")
        go_entries = set().union(*(targets(name) for name in DOTTED.findall(go_text)))
        return cls(importers, go_entries, go_users)

    def affected(self, path: str) -> frozenset[str] | None:
        """Integration test files that can run `path`; None when every test can."""
        reached, pending = {path}, [path]
        while pending:
            current = pending.pop()
            added = set(self.importers.get(current, ()))
            if current in self.go_entries:
                added |= self.go_users
            added -= reached
            reached |= added
            pending.extend(added)
        if any(p.startswith(SHARED_HARNESS) for p in reached):
            return None
        return frozenset(p for p in reached if fnmatchcase(p, "tests/integration/test_*.py"))


def target_integration(
    changes: list[tuple[Change, Scope]], head: str
) -> list[tuple[Change, Scope]]:
    """Narrow each targetable owner's integration shards to the tests that reach it."""
    graph: IntegrationGraph | None = None
    result = []
    for change, scope in changes:
        if (
            change.status in {"A", "M"}
            and change.path.endswith(".py")
            and (
                scope.reason in INTEGRATION_TARGETED or scope.reason.startswith("integration-test-")
            )
        ):
            graph = graph or IntegrationGraph.load(head)
            scope = replace(scope, integration_tests=graph.affected(change.path))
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
        return Scope.full("referenced-docs-input")
    return Scope("unreferenced-docs-input")


def makefile(base: str) -> Scope:
    tool = ROOT / ".github/scripts/classify_makefile.py"
    try:
        jobs = set(subprocess.check_output(["python3", tool, base], text=True).split())
    except (OSError, subprocess.CalledProcessError):
        return Scope.full("uncertain-makefile")
    if not jobs or not jobs <= JOBS | {"go_checks", "numerical"}:
        return Scope.full("makefile-shared")
    selected = frozenset(jobs & JOBS)
    if "storage" in selected:
        selected |= STORAGE
    return Scope("makefile-targets", selected, "go_checks" in jobs, "numerical" in jobs)


def delivery_ignore(base: str, head: str) -> bool:
    diff = git(
        "diff", "--no-ext-diff", "--no-textconv", "--unified=0", base, head, "--", ".gitignore"
    )
    rules = [line for line in diff.splitlines() if line.startswith((b"+", b"-"))][2:]
    return bool(rules) and all(
        re.fullmatch(rb"[+-]CURRENT_TASK(?:_[A-Z0-9]+)*\.md", line) for line in rules
    )


def script_scope(path: str, runtime: set[str]) -> Scope:
    if path in RELEASE_DECISIONS:
        return Scope("release-preflight", frozenset({"python", "storage-recovery"}))
    if path in runtime:
        return Scope.full("runtime-script")
    if path in DELIVERY:
        return Scope("delivery-policy", frozenset({"policy"}))
    if path in CI_POLICY:
        return Scope("ci-policy", frozenset({"policy"}))
    if path in LOCAL or any(fnmatchcase(path, f"scripts/{prefix}_*.py") for prefix in RESEARCH):
        return Scope("research-or-local-tools", frozenset({"python"}))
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
        return Scope.full("storage-operations")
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
        return Scope("go-db-tests", STORAGE | {"go"}, go_checks=True)
    return Scope(
        "go-api-consumers",
        STORAGE | {"go", "frontend", "live", "browser"},
        go_checks=True,
    )


def python_scope(path: str) -> Scope:
    root = "python/football/src/football/"
    if matches(path, NUMERICAL):
        return Scope("numerical-regression", frozenset({"python"}), numerical=True)
    if path.startswith(root + "storage/"):
        return Scope.full("storage-operations")
    if path.startswith(tuple(root + name for name in ("forecasting/", "datasets/", "temporal/"))):
        return Scope("forecast-and-state-consumers", PYTHON_RUNTIME, numerical=True)
    if not path.startswith("python/football/src/") or path.startswith(
        (root + "normalization/", root + "reports/")
    ):
        return Scope("python-unit", frozenset({"python"}))
    return Scope("python-worker-consumers", PYTHON_RUNTIME)


def web_scope(path: str) -> Scope:
    if matches(path, WEB_LIVE):
        return Scope("web-live-contracts", frozenset({"frontend", "live", "browser"}))
    # A standalone browser spec still needs browsers, regardless of its suffix.
    if not path.startswith("web/e2e/") and matches(path, WEB_STATIC):
        return Scope("web-test-tooling", frozenset({"frontend"}))
    return Scope("web-ui-and-accessibility", frozenset({"frontend", "browser"}))


def owned_path(path: str, revisions: tuple[str, str], runtime: set[str]) -> Scope:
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
    for patterns, reason in FULL_PATHS:
        if matches(path, patterns):
            return Scope.full(reason)
    if doc := documentation(path, revisions):
        return doc
    for patterns, classify in OWNERS:
        if matches(path, patterns):
            return classify(path)
    return Scope.full("unclassified-path")


FULL_PATHS = (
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
    (("infrastructure/migrations/*",), "migrations"),
    (("infrastructure/release/operations/*.json",), "release-operation"),
    ((".github/*", ".env.example", "compose*.yaml", "infrastructure/*"), "ci-or-operations"),
    (("python/football/src/football/contracts/*", "config/*", "data/*"), "shared-input"),
    (("pyproject.toml", "uv.lock", ".python-version"), "python-runtime"),
    (
        ("tests/test_release_rehearsal.py", "tests/test_release_backup_store.py"),
        "release-rehearsal",
    ),
    (("tests/integration/*",), "integration-harness"),
)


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
    return Scope.full("release-operation")


INTEGRATION_MANIFEST = "scripts/storage-integration-tests.txt"
# Manifest group → the plan job whose integration shard runs it.
GROUP_JOBS = {
    "critical": "storage",
    "feature": "storage",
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


def path_scope(change: Change, revisions: tuple[str, str], runtime: set[str]) -> Scope:
    path = change.path
    if path == "Makefile" and change.status in {"A", "M"}:
        return makefile(revisions[0])
    if change.status in {"A", "M"} and fnmatchcase(path, "tests/integration/test_*.py"):
        return integration_test_scope(path, revisions, added=change.status == "A")
    if change.status == "M" and path == INTEGRATION_MANIFEST:
        return manifest_scope(revisions)
    if change.status == "M" and fnmatchcase(path, "infrastructure/migrations/*.sql"):
        return migration_declaration(path, revisions)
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
        runtime = (
            runtime_scripts(base) | runtime_scripts(head)
            if any(change.path.startswith("scripts/") for change in changes)
            else set()
        )
        result.changes = [(change, path_scope(change, revisions, runtime)) for change in changes]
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
                    "paths": [
                        {
                            "status": change.status,
                            "path": change.path,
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
