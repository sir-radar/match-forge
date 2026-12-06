"""Select CI checks for a Makefile change by the targets it changes.

Usage: classify_makefile.py BASE_SHA

Prints space-separated CI jobs, plus ``go_checks`` when Go language checks
are needed, and ``script:<path>`` for each script a changed developer-tooling
target runs (CI classifies those scripts as changed instead of the Makefile). Prints ``full`` when the change cannot be attributed to targets
with a known, isolated effect: global variables, directives, unknown or
aggregate targets, operational targets, an added or removed Makefile, or a
parse it cannot trust. Uses the standard library only.
"""

from __future__ import annotations

import re
import subprocess
import sys

PYTHON = ("python",)
RUST = ("rust",)
GO = ("go", "go_checks")
FRONTEND = ("frontend",)
# Go binaries feed the storage, serving and live integration stacks; the live
# job also needs the frontend build.
GO_BINARIES = ("go", "go_checks", "storage", "frontend", "live")
NUMERICAL = ("python", "numerical")
PASSTHROUGH = {
    "check",
    "format-check",
    "lint",
    "test",
    "test-native",
    "build",
    "pretraining-check",
    "integration",
}

# Every target not listed here runs full CI. That includes aggregates
# (check, lint, test, build), the integration harness, migrations, the
# toolchain, local stack control and every target that writes to a database
# or is invoked by deployment or scheduled refresh.
TARGETS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(
        (
            "format-check-python",
            "lint-python",
            "build-python",
            "project-status-check",
            "docs-check",
            "architecture-check",
            "pretraining-snapshot-check",
            "identity-check",
            "entity-crosswalk-review",
            "canonical-history-audit",
            "h2h-context-evaluate",
            "full-coverage-v2-reevaluate",
            "full-coverage-v2-replacement-evaluate",
            "v2-final-readiness",
            "v2-final-evaluate",
            "prototype-bootstrap",
            "prototype-up",
            "prototype-down",
            "prototype-test",
            "prototype-run",
            "prototype-gate-a",
            "prototype-clean",
            "codex-luna",
            "codex-terra",
            "codex-sol",
            "dev-python",
        ),
        PYTHON,
    ),
    **dict.fromkeys(
        ("format-check-rust", "lint-rust", "test-rust", "build-rust", "dev-rust"), RUST
    ),
    **dict.fromkeys(("format-check-go", "lint-go", "test-go", "dev-go"), GO),
    "build-go": GO_BINARIES,
    **dict.fromkeys(
        ("test-coverage", "model-fit", "model-forecast", "model-evaluate", "probability-benchmark"),
        NUMERICAL,
    ),
    **dict.fromkeys(("web-install", "web-lint", "web-test", "web-build"), FRONTEND),
    "web-e2e": ("frontend", "browser"),
}

# Developer and agent tooling: no CI job, deployment or scheduled refresh runs
# these targets, so a change to one affects only the scripts its recipe runs.
TOOLING = frozenset(
    {
        "local-ci",
        "migration-new",
        "migration-reorder",
        "migration-safety-check",
        "agent-status",
        "agent-start",
        "agent-scope",
        "agent-checkpoint",
        "agent-done",
        "agent-base",
        "agent-merge",
        "agent-ready",
    }
)
SCRIPT = re.compile(r"python -m scripts\.([a-z_][a-z0-9_]*)|\b(scripts/[A-Za-z0-9_/.-]+\.(?:py|sh))\b")

RULE = re.compile(r"^([A-Za-z0-9_.%/-]+(?:[ \t]+[A-Za-z0-9_.%/-]+)*)[ \t]*::?(?!=)(.*)$")
GLOBAL = "<global>"
PHONY = ".PHONY"


def revision(sha: str) -> str | None:
    result = subprocess.run(
        ["git", "show", f"{sha}:Makefile"], capture_output=True, text=True, check=False
    )
    return result.stdout if result.returncode == 0 else None


def logical_lines(text: str) -> list[str]:
    lines: list[str] = []
    pending = ""
    for line in text.splitlines():
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        lines.append(pending + line)
        pending = ""
    if pending:
        lines.append(pending)
    return lines


def sections(text: str) -> tuple[dict[str, list[str]], set[str]]:
    """Group a Makefile into rule owners, global statements and phony names."""
    owners: dict[str, list[str]] = {}
    phony: set[str] = set()
    current: list[str] = [GLOBAL]
    for line in logical_lines(text):
        if line.startswith("\t"):
            for name in current:
                owners.setdefault(name, []).append(line)
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = RULE.match(line)
        if match and not re.match(r"^\s*(export|override|define|ifeq|ifneq|ifdef|ifndef)\b", line):
            names = match.group(1).split()
            if names == [PHONY]:
                phony.update(match.group(2).split())
                current = [GLOBAL]
                continue
            current = names
            for name in names:
                owners.setdefault(name, []).append(line)
            continue
        current = [GLOBAL]
        owners.setdefault(GLOBAL, []).append(line)
    return owners, phony


def consumers(rules: dict[str, list[str]], targets: set[str]) -> set[str]:
    """Follow static prerequisites to other known owners in either revision."""
    expanded = set(targets)
    while True:
        before = len(expanded)
        for name, lines in rules.items():
            for line in lines:
                match = RULE.match(line)
                if match and expanded.intersection(match.group(2).split("#", 1)[0].split()):
                    expanded.add(name)
        if before == len(expanded):
            return expanded - (PASSTHROUGH - targets)


def scripts(lines: list[str]) -> set[str]:
    return {
        f"script:scripts/{module}.py" if module else f"script:{path}"
        for line in lines
        for module, path in SCRIPT.findall(line)
    }


def classify(base_text: str, head_text: str) -> set[str]:
    base, base_phony = sections(base_text)
    head, head_phony = sections(head_text)
    changed = {name for name in base.keys() | head.keys() if base.get(name) != head.get(name)}
    changed |= base_phony ^ head_phony
    selected: set[str] = set()
    for name in consumers(base, changed) | consumers(head, changed):
        if name in TOOLING:
            selected |= scripts(base.get(name, []) + head.get(name, []))
            continue
        jobs = TARGETS.get(name)
        if jobs is None:
            return {"full"}
        selected.update(jobs)
    # A change with no attributable target (for example, reordered rules)
    # still runs the Python checks rather than nothing.
    return selected or set(PYTHON)


def main() -> int:
    if len(sys.argv) != 2:
        print("full")
        return 0
    base_text = revision(sys.argv[1])
    head_text = revision("HEAD")
    if base_text is None or head_text is None:
        print("full")
        return 0
    print(" ".join(sorted(classify(base_text, head_text))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
