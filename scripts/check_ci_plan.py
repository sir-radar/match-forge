"""Verify the CI job plan against the observed job results."""

from __future__ import annotations

import json
import os
from typing import TypedDict


class Job(TypedDict):
    result: str
    outputs: dict[str, str]


FULL = frozenset({"python", "go", "rust", "frontend", "live", "storage"})
JOBS = FULL | {"go-serving", "rehearsal"}


def verify(needs: dict[str, Job], event: str) -> bool:
    classifier = needs.get("changes")
    if not classifier or classifier["result"] != "success":
        print("Classification failed or did not run.")
        return False

    outputs = classifier["outputs"]
    plan = json.loads(outputs["plan"])
    if not isinstance(plan, list) or any(not isinstance(job, str) for job in plan):
        raise ValueError("Invalid CI plan")
    selected = set(plan)
    if not selected <= JOBS or len(selected) != len(plan):
        raise ValueError("Unknown or duplicate CI jobs")
    verify_selection(outputs, selected, event)

    reason = outputs["reason"]
    lines = [
        f"CI scope: {reason}",
        f"Go language checks: {outputs['go_checks']}",
        f"Full numerical tests: {outputs['numerical']}",
        "",
        "| Job | Planned | Result |",
        "| --- | --- | --- |",
    ]
    valid = set(needs) == JOBS | {"changes"}
    for name in sorted(JOBS):
        expected = "success" if name in selected else "skipped"
        result = needs[name]["result"] if name in needs else "missing"
        valid = valid and result == expected
        lines.append(f"| {name} | {expected} | {result} |")
    summary = "\n".join(lines) + "\n"
    print(summary)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary_path, "a", encoding="utf-8") as stream:
            stream.write(summary)
    return valid


def verify_selection(outputs: dict[str, str], selected: set[str], event: str) -> None:
    reason = outputs["reason"]
    if event not in {"pull_request", "push", "schedule"}:
        raise ValueError("Unknown CI event")
    if event == "pull_request" and "rehearsal" in selected:
        raise ValueError("The retention rehearsal is scheduled only")
    require_full = event != "pull_request" or reason not in {
        "documentation-only",
        "component-selection",
    }
    required = FULL | {"rehearsal"} if event == "schedule" else FULL
    if require_full and selected != required:
        raise ValueError("Full CI plan is missing required jobs")
    verify_options(outputs, selected, require_full)


def verify_options(outputs: dict[str, str], selected: set[str], require_full: bool) -> None:
    for option, job in (("go_checks", "go"), ("numerical", "python")):
        value = outputs[option]
        if value not in {"true", "false"} or (value == "true" and job not in selected):
            raise ValueError(f"Invalid CI option: {option}")
        if require_full and value != "true":
            raise ValueError(f"Full CI must enable {option}")


if __name__ == "__main__":
    raise SystemExit(0 if verify(json.loads(os.environ["CI_NEEDS"]), os.environ["CI_EVENT"]) else 1)
