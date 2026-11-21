"""Diagnose a GitHub Actions job that was refused before a runner started."""

from collections.abc import Callable
from typing import Any


def actions_budget_refusal(
    jobs: list[dict[str, Any]], annotations: Callable[[int], list[dict[str, Any]]]
) -> bool:
    """Require the GitHub startup annotation; an ordinary test failure cannot qualify."""
    if any(job.get("steps") and job.get("conclusion") in {"failure", "timed_out"} for job in jobs):
        return False
    for job in jobs:
        job_id = job.get("id")
        if (
            not isinstance(job_id, int)
            or job.get("steps") != []
            or job.get("conclusion") not in {"failure", "startup_failure"}
        ):
            continue
        for note in annotations(job_id):
            if note.get("annotation_level") == "failure" and str(
                note.get("message", "")
            ).startswith(
                "The job was not started because recent account payments have failed "
                "or your spending limit needs to be increased."
            ):
                return True
    return False
