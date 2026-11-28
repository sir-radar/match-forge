"""Issue #463: retired PR approval and review steps never come back as instructions.

The current policy (Issues #446 and #448, owner directive of 28 November 2026)
is: agents open and merge their validated PRs, and the release agent deploys after its
technical checks. These tests fail if any maintained file, Make target or
generated next step asks for an owner approval or a review refresh again, or if
the release agent starts depending on the retired approval code.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest

from scripts import delivery_policy
from scripts.pr_review_refresh import next_step

ROOT = Path(__file__).resolve().parents[1]

# An instruction to take a retired step. Bare names inside a retirement
# statement are allowed; see `retirement`.
RETIRED = re.compile(
    r"make (owner-approve|owner-reject|owner-merge|pr-review-refresh|pr-review-status)(?![-\w])"
    r"|Admin → Approvals|READY_FOR_OWNER_APPROVAL"
)
RETIREMENT = re.compile(r"\bretired\b|\bNever ask\b", re.IGNORECASE)

# Records of what was true on a date (CLAUDE.md, "Do not edit these") and
# tests, which quote retired strings on purpose.
HISTORY = (
    re.compile(r"docs/(evidence|references|governance/decision-events)/"),
    re.compile(r"docs/[^/]*_REPORT\.md$|docs/MVP-[^/]*\.md$|docs/V4_[^/]*\.md$"),
    re.compile(r"(^|/)tests?/|\.test\.tsx?$|(^|/)e2e/"),
)
TEXT = re.compile(r"\.(md|py|sh|ts|tsx|js|go|json|ya?ml|toml|txt)$|(^|/)Makefile$")


def maintained_files() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.splitlines()
    return [
        path
        for path in listed
        if TEXT.search(path) and not any(rule.search(path) for rule in HISTORY)
    ]


def offending_paragraphs(text: str) -> list[str]:
    """Paragraphs that name a retired step without saying it is retired."""
    return [
        paragraph.strip()
        for paragraph in re.split(r"\n\s*\n", text)
        if RETIRED.search(paragraph) and not RETIREMENT.search(paragraph)
    ]


def test_no_maintained_file_instructs_a_retired_approval_or_review_step() -> None:
    found = {}
    for path in maintained_files():
        file = ROOT / path
        if not file.is_file():
            continue
        offences = offending_paragraphs(file.read_text(encoding="utf-8", errors="ignore"))
        if offences:
            found[path] = offences[0][:200]
    assert found == {}


@pytest.mark.parametrize(
    "text",
    [
        "Conflicts resolved, then run make pr-review-refresh PR=405.",
        "Approve the new scope with `make owner-approve PR=424`.",
        "Approve this exact review in Admin → Approvals.",
        "READY_FOR_OWNER_APPROVAL: run the approval command.",
    ],
)
def test_the_scan_catches_a_returning_instruction(text: str) -> None:
    assert offending_paragraphs(text)


def test_the_scan_allows_a_retirement_statement() -> None:
    assert not offending_paragraphs("`make owner-approve` is retired and only prints the policy.")


def test_the_scan_covers_agent_guidance_and_delivery_code() -> None:
    files = set(maintained_files())
    for required in (
        "AGENTS.md",
        "CLAUDE.md",
        "Makefile",
        "docs/git-delivery.md",
        "docs/ci.md",
        "docs/pr-template.md",
        "scripts/pr_controller.py",
        "scripts/pr_authority.py",
        "scripts/pr_freshness.py",
        "scripts/pr_owner_merge.py",
        "scripts/pr_review_refresh.py",
        "web/app/admin/approvals/page.tsx",
    ):
        assert required in files


def test_agent_guidance_states_the_current_policy() -> None:
    agents = (ROOT / "AGENTS.md").read_text()
    section = agents.split("### Pull request delivery", 1)[1].split("\n## ", 1)[0]
    for fact in (
        "#446",
        "#448",
        "gh pr merge --merge",
        "--admin",
        "release agent",
        "make migration-safety-check",
        "Never ask the owner",
    ):
        assert fact in section


@pytest.mark.parametrize(
    "target",
    ["owner-approve", "owner-reject", "owner-merge", "pr-review-refresh", "pr-review-status"],
)
def test_retired_make_targets_print_the_policy_and_never_block(target: str) -> None:
    result = subprocess.run(
        ["make", "--no-print-directory", "-s", target, "PR=424"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == delivery_policy.RETIRED_COMMAND.format(command=f"make {target}")
    assert "gh pr merge --merge" in result.stdout


def test_make_help_names_no_retired_step() -> None:
    result = subprocess.run(
        ["make", "--no-print-directory", "-s", "help"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert not RETIRED.search(result.stdout)
    assert "gh pr merge --merge" in result.stdout


@pytest.mark.parametrize("risk", ["HIGH", "LOW"])
def test_a_refreshed_review_never_asks_for_owner_approval(
    risk: str, capsys: pytest.CaptureFixture[str]
) -> None:
    next_step({"risk": risk, "pr": 405})
    output = capsys.readouterr().out
    assert not RETIRED.search(output)
    assert "owner-approve" not in output


def test_policy_messages_never_name_a_retired_step() -> None:
    for message in (
        delivery_policy.MERGE_ON_GITHUB,
        delivery_policy.CONFLICT_REPAIR,
        delivery_policy.RETIRED_COMMAND.format(command="x"),
    ):
        assert not RETIRED.search(message)
        assert "owner-approve" not in message and "pr-review-refresh" not in message


RETIRED_MODULES = {
    "scripts.pr_authority",
    "scripts.pr_controller",
    "scripts.pr_owner_auth",
    "scripts.pr_owner_cli",
    "scripts.pr_owner_merge",
    "scripts.pr_review_refresh",
    "scripts.pr_service",
    "scripts.pr_approval_view",
    "scripts.pr_passkey",
}


@pytest.mark.parametrize(
    "path",
    ["scripts/release_agent.py", "scripts/run_release_agent.sh", "scripts/operating_services.py"],
)
def test_release_and_service_paths_do_not_depend_on_owner_approval(path: str) -> None:
    source = (ROOT / path).read_text()
    assert "OWNER_APPROVAL" not in source
    assert "owner-approve" not in source and "pr-review-refresh" not in source
    if path.endswith(".py"):
        imported = {
            node.module
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ImportFrom) and node.module
        } | {
            alias.name
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        assert not imported & RETIRED_MODULES
