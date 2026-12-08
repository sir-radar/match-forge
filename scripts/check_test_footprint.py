"""Report a branch's test footprint: test files and cases added and removed, new skips.

AGENTS.md, Test governance. Delivery refuses a PR description without a
``## Test Footprint`` section when the branch adds a test file, removes a test case
or file, or adds an unconditional skip. There is no cap on test count.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

SECTION = re.compile(r"^## Test Footprint[ \t]*\n(?P<body>.*?)(?=^## |\Z)", re.M | re.S)


@dataclass(frozen=True)
class Language:
    name: str
    file: re.Pattern[str]
    case: re.Pattern[str]
    skip: re.Pattern[str]


LANGUAGES = (
    Language(
        "python",
        re.compile(r"^(?:tests|python/[^/]+/tests)/(?:.*/)?test_[^/]*\.py$"),
        re.compile(r"^\s*(?:async\s+)?def\s+test_\w*\s*\(", re.M),
        re.compile(r"^\s*@(?:pytest\.mark\.skip\b(?!if)|unittest\.skip\(|pytest\.mark\.xfail\b)"),
    ),
    Language(
        "go",
        re.compile(r"_test\.go$"),
        re.compile(r"^func\s+(?:Test|Fuzz)\w*\s*\(", re.M),
        re.compile(r"^\s*t\.Skip(?:Now|f)?\("),
    ),
    Language(
        "web",
        re.compile(r"\.(?:test|spec)\.tsx?$"),
        re.compile(r"^\s*(?:it|test)(?:\.each\([^)]*\))?\(", re.M),
        re.compile(r"^\s*(?:(?:it|test|describe)\.(?:skip|only|todo)|x(?:it|describe))\("),
    ),
    Language(
        "rust",
        re.compile(r"\.rs$"),
        re.compile(r"#\[(?:tokio::)?test\]", re.M),
        re.compile(r"^\s*#\[ignore\b"),
    ),
)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def blob(revision: str, path: str) -> str:
    process = subprocess.run(
        ["git", "show", f"{revision}:{path}"], capture_output=True, text=True, check=False
    )
    return process.stdout if process.returncode == 0 else ""


def language(path: str) -> Language | None:
    if PurePosixPath(path).parts[:1] in {("node_modules",), (".local",)}:
        return None
    return next((item for item in LANGUAGES if item.file.search(path)), None)


def footprint(base: str, head: str) -> dict[str, Any]:
    """Compare the merge base of ``base`` and ``head`` with ``head``."""
    merge_base = git("merge-base", base, head).strip()
    changes = git("diff", "--name-status", "--no-renames", merge_base, head).splitlines()
    totals = {
        item.name: {"files_added": 0, "files_removed": 0, "cases_added": 0, "cases_removed": 0}
        for item in LANGUAGES
    }
    added_files: list[str] = []
    removed_files: list[str] = []
    removed_cases: list[str] = []
    skips: list[str] = []
    for line in changes:
        status, path = line.split("\t", 1)
        kind = language(path)
        if kind is None:
            continue
        before = "" if status == "A" else blob(merge_base, path)
        after = "" if status == "D" else blob(head, path)
        old, new = len(kind.case.findall(before)), len(kind.case.findall(after))
        if kind.name == "rust" and not old and not new:
            continue  # a Rust source file without tests
        counts = totals[kind.name]
        if status == "A":
            counts["files_added"] += 1
            added_files.append(path)
        elif status == "D":
            counts["files_removed"] += 1
            removed_files.append(path)
        counts["cases_added"] += max(new - old, 0)
        counts["cases_removed"] += max(old - new, 0)
        if new < old and status != "D":
            removed_cases.append(f"{path} ({old - new})")
        diff = git("diff", "-U0", merge_base, head, "--", path)
        added = [
            text[1:]
            for text in diff.splitlines()
            if text.startswith("+") and not text.startswith("+++")
        ]
        skips += [f"{path}: {text.strip()}" for text in added if kind.skip.search(text)]
    explain = bool(added_files or removed_files or removed_cases or skips)
    return {
        "base": merge_base,
        "head": git("rev-parse", head).strip(),
        "languages": totals,
        "files_added": added_files,
        "files_removed": removed_files,
        "cases_removed_in": removed_cases,
        "skips_added": skips,
        "explanation_required": explain,
    }


def check_description(body: str, report: dict[str, Any]) -> list[str]:
    """Return what the PR description lacks for this footprint."""
    if not report["explanation_required"]:
        return []
    match = SECTION.search(body)
    if match is None or len(match.group("body").strip()) < 40:
        return [
            "The branch adds a test file, removes tests or adds a skip: explain it in a "
            "'## Test Footprint' section (docs/testing.md#test-footprint)."
        ]
    return []


def summary(report: dict[str, Any]) -> str:
    lines = []
    for name, counts in report["languages"].items():
        if any(counts.values()):
            lines.append(
                f"{name}: files +{counts['files_added']}/-{counts['files_removed']}, "
                f"cases +{counts['cases_added']}/-{counts['cases_removed']}"
            )
    for key, label in (
        ("files_added", "New test file"),
        ("files_removed", "Removed test file"),
        ("cases_removed_in", "Cases removed in"),
        ("skips_added", "New skip"),
    ):
        lines += [f"{label}: {item}" for item in report[key]]
    if not lines:
        lines.append("No test footprint change.")
    if report["explanation_required"]:
        lines.append("Explain these in the PR's '## Test Footprint' section.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--body-file", help="fail if this PR description lacks the section")
    args = parser.parse_args(argv)
    report = footprint(args.base, args.head)
    print(json.dumps(report, indent=2) if args.json else summary(report))
    if args.body_file:
        with open(args.body_file, encoding="utf-8") as handle:
            problems = check_description(handle.read(), report)
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
