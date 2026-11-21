"""Verify the exact CI comparison and every planned job against this workflow's needs."""

from __future__ import annotations

import json
import os
from typing import TypedDict

from scripts.ci_selection import JOBS, select

EVENT_MODE = {
    "pull_request": "pr",
    "push": "main",
    "workflow_dispatch": "main",
    "schedule": "scheduled",
}


class Job(TypedDict):
    result: str
    outputs: dict[str, str]


def verify(needs: dict[str, Job], expected: dict[str, str]) -> bool:
    classifier = needs.get("changes")
    if not classifier or classifier["result"] != "success":
        print("Classification failed or did not run.")
        return False
    if classifier["outputs"] != expected:
        print("Classification disagrees with the independently checked event comparison.")
        return False

    selected = set(json.loads(expected["plan"]))
    lines = [
        f"CI scope: {expected['reason']}",
        f"Policy {expected['policy_version']}, {expected['mode']}, commit {expected['sha']}",
        f"Go language checks: {expected['go_checks']}",
        f"Full numerical tests: {expected['numerical']}",
        "",
        "| Job | Expected | Result |",
        "| --- | --- | --- |",
    ]
    valid = set(needs) == JOBS | {"changes"}
    for name in sorted(JOBS):
        outcome = "success" if name in selected else "skipped"
        result = needs[name]["result"] if name in needs else "missing"
        valid = valid and result == outcome
        lines.append(f"| {name} | {outcome} | {result} |")
    summary = "\n".join(lines) + "\n"
    print(summary)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary_path, "a", encoding="utf-8") as stream:
            stream.write(summary)
    return valid


def main() -> None:
    plan = select(
        os.environ.get("BASE_SHA", ""),
        EVENT_MODE[os.environ["CI_EVENT"]],
        os.environ["GITHUB_SHA"],
    )
    raise SystemExit(0 if verify(json.loads(os.environ["CI_NEEDS"]), plan.outputs()) else 1)


if __name__ == "__main__":
    main()
