"""Run bounded, offline advisory checks for a review packet."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts import release_operations, release_risk
from scripts.pr_main_sync import git
from scripts.pr_policy import GitTree

ROOT = Path(__file__).resolve().parents[1]
PYTEST = re.compile(r"(?:tests|python/football/tests)/[A-Za-z0-9_/]+\.py")
ADVISORY_TEST_LIMIT = 12
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
REVIEW_POLICY_TESTS = ("tests/test_pr_delivery.py", "tests/test_pr_ci_window.py")


def release_checks(tree: GitTree, base: str, head: str) -> None:
    tree.git("diff", "--check", base, head)
    problems = release_risk.check_migrations(tree.path, base, head)["problems"]
    if problems:
        raise ValueError(f"Migration release safety: {problems}")
    release_operations.check_pr(tree.git, base, head)


def test_nodes(work: Path, base: str, head: str, path: str) -> list[str]:
    """Prefer the test functions touched by the patch over the whole file."""
    patch = git(
        work, "diff", "--no-ext-diff", "--no-textconv", "--unified=0", base, head, "--", path
    ).stdout
    ranges = [
        (int(start), int(start) + max(1, int(count or 1)) - 1)
        for start, count in HUNK.findall(patch)
    ]
    source = ast.parse((work / path).read_bytes())
    tests = []
    for node in source.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test_") or node.end_lineno is None:
            continue
        start = min([node.lineno, *(item.lineno for item in node.decorator_list)])
        if any(start <= end and first <= node.end_lineno for first, end in ranges):
            tests.append(f"{path}::{node.name}")
    return tests or [path]


def commands(
    plan: list[str], changed: list[str], work: Path, base: str, head: str
) -> list[tuple[str, list[str]]]:
    checks = [("docs", [sys.executable, "scripts/check_docs.py"])]
    policy = (
        {path for path in REVIEW_POLICY_TESTS if (work / path).is_file()}
        if "policy" in plan
        else set()
    )
    direct = {
        path
        for path in changed
        if PYTEST.fullmatch(path)
        and not path.startswith("tests/integration/")
        and (work / path).is_file()
    } - policy
    if len(policy | direct) > ADVISORY_TEST_LIMIT:
        raise ValueError(
            "REVIEW_TEST_SCOPE_AMBIGUOUS: review and verify the selected tests manually"
        )
    tests = sorted(policy)
    for path in sorted(direct):
        tests.extend(test_nodes(work, base, head, path))
    if tests:
        checks.append(
            ("pytest", [sys.executable, "-m", "pytest", "-q", "-m", "not integration", *tests])
        )
    return checks


def sandbox_command(work: Path, scratch: Path, command: list[str]) -> list[str]:
    home = Path.home()
    # Read Python and locked dependencies, but deny the owner's home by default.
    readable = {
        scratch,
        Path(sys.prefix).resolve(),
        Path(sys.base_prefix).resolve(),
        home / ".local/share/uv/python",
    }

    def path(value: Path) -> str:
        return json.dumps(str(value))

    allow = " ".join(f"(subpath {path(item)})" for item in sorted(readable))
    profile = (
        "(version 1)(allow default)(deny network*)"
        "(deny mach-lookup)"
        '(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))'
        f"(deny file-read-data (subpath {path(home)}))"
        f"(allow file-read-data {allow})"
        "(deny file-write*)"
        f'(allow file-write* (literal "/dev/null") (subpath {path(work)}) '
        f"(subpath {path(scratch / 'tmp')}))"
    )
    return ["/usr/bin/sandbox-exec", "-p", profile, *command]


def offline_checks(
    tree: GitTree, base: str, head: str, changed: list[str], logs: Path
) -> tuple[list[str], list[dict[str, str]]]:
    with tempfile.TemporaryDirectory(prefix="matchforge-review-") as directory:
        scratch = Path(directory).resolve()
        work = scratch / "candidate"
        mirror = scratch / "mirror.git"
        git(scratch, "init", "--bare", "--template=", str(mirror))
        # Copy only objects reachable from the reviewed revisions. Some policy
        # tests inspect history, and the sandbox cannot read the primary Git store.
        objects = git(tree.path, "rev-list", "--objects", "--no-object-names", base, head).stdout
        git(tree.path, "pack-objects", str(mirror / "objects/pack/pack"), input_text=objects)
        git(mirror, "worktree", "add", "--detach", str(work), head)
        (scratch / "tmp").mkdir()
        environment = {
            "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(scratch / "tmp"),
            "TMPDIR": str(scratch / "tmp"),
            "LANG": "en_US.UTF-8",
            "CI": "true",
            "MATCHFORGE_REVIEW_SANDBOX": "1",
            "PYTHONPATH": f"{work}:{work / 'python/football/src'}",
            "PYTHONDONTWRITEBYTECODE": "1",
            "GITHUB_SHA": head,
        }
        selected = subprocess.check_output(
            [sys.executable, "-I", str(ROOT / "scripts/ci_selection.py"), base, "pr", "--explain"],
            cwd=work,
            env=environment,
            timeout=60,
        )
        plan = list(json.loads(selected)["plan"])
        results = []
        for name, command in commands(plan, changed, work, base, head):
            log = logs / f"{name}.log"
            display = shlex.join(["python", *command[1:]])
            with log.open("w") as output:
                output.write(f"$ {display}\n")
                output.flush()
                try:
                    result = subprocess.run(
                        sandbox_command(work, scratch, command),
                        cwd=work,
                        env=environment,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        timeout=180,
                        check=False,
                    )
                    outcome = "PASS" if result.returncode == 0 else "FAIL"
                    detail = f"Exit {result.returncode}"
                except subprocess.TimeoutExpired:
                    outcome, detail = "FAIL", "Timed out after 180 seconds"
            with log.open("rb") as output:
                digest = hashlib.file_digest(output, "sha256").hexdigest()
            results.append(
                {
                    "command": display
                    if len(display) <= 240
                    else f"Advisory {name} (see packet log)",
                    "outcome": outcome,
                    "result": f"{detail}. Log: {log.name}, SHA-256 {digest}.",
                }
            )
        return plan, results


def verify(
    tree: GitTree, base: str, head: str, changed: list[str], logs: Path
) -> tuple[list[str], list[dict[str, str]]]:
    label = "git diff --check and trusted release-safety validation"
    try:
        release_checks(tree, base, head)
    except (ValueError, subprocess.SubprocessError) as error:
        return [], [{"command": label, "result": str(error)[:1800], "outcome": "FAIL"}]
    results = [
        {"command": label, "result": "Passed for the exact integrated revision.", "outcome": "PASS"}
    ]
    plan, executed = offline_checks(tree, base, head, changed, logs)
    results.extend(executed)
    results.append(
        {
            "command": "Remaining CI jobs and integration suites",
            "result": (
                "Outside bounded offline review checks. "
                "Existing delivery CI policy decides merge eligibility."
            ),
            "outcome": "NOT_RUN",
        }
    )
    return plan, results
