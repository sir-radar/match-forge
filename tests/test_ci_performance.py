"""Verify timing attribution against a split CI graph and an explicit release record."""

import pytest

from scripts.ci_performance import (
    Job,
    Run,
    billable_job_minutes,
    budget_status,
    critical_path,
    elapsed,
    release_timings,
    report_reliability,
    runner_seconds,
)


def job(name: str, start: int, end: int) -> Job:
    return {
        "name": name,
        "started_at": f"2026-11-20T10:00:{start:02d}Z",
        "completed_at": f"2026-11-20T10:00:{end:02d}Z",
        "created_at": None,
        "conclusion": "success",
        "run_attempt": 1,
        "steps": [],
    }


def test_critical_path_uses_latest_dependency_instead_of_summing_parallel_jobs() -> None:
    jobs = [
        job("Classify changes", 0, 5),
        job("Go checks and integration build", 7, 13),
        job("Frontend checks and build", 8, 20),
        job("Integration (live) / Disposable database tests", 24, 47),
        job("Integration (identity and history) / Disposable database tests", 15, 30),
        job("Standalone browser and accessibility checks", 23, 41),
        job("Deterministic checks", 49, 54),
    ]
    assert [row["name"] for row in critical_path(jobs)] == [
        "Classify changes",
        "Frontend checks and build",
        "Integration (live) / Disposable database tests",
        "Deterministic checks",
    ]


def test_release_timing_uses_only_a_verified_deployment_timestamp() -> None:
    merged = "2026-11-20T10:00:00Z"
    records = [
        {"pull_request": {"merged_at": merged}, "service_deployed_at": "2026-11-20T10:05:00Z"},
        {"pull_request": {"merged_at": merged}, "finished_at": "2026-11-20T10:05:00Z"},
        {"pull_request": None, "service_deployed_at": "2026-11-20T10:05:00Z"},
    ]
    metrics = release_timings({"releases": records})
    assert [timing.seconds for timing in metrics["PR merge to verified healthy deployment"]] == [
        300
    ]
    assert elapsed("2026-11-20T10:00:01Z", merged) is None


@pytest.mark.parametrize(
    ("used", "expected"),
    [
        (69, "69.0%"),
        (70, "70% warning"),
        (85, "85% warning"),
        (95, "95% warning"),
        (100, "CI_BUDGET_BLOCKED"),
    ],
)
def test_budget_status_uses_owner_allowance(used: int, expected: str) -> None:
    assert expected in budget_status(used, 100)


def test_cost_and_failure_history_keep_attempts_and_startup_refusals_distinct(
    capsys: pytest.CaptureFixture[str],
) -> None:
    first: Run = {
        "id": 1,
        "event": "pull_request",
        "conclusion": "success",
        "run_attempt": 2,
        "run_started_at": "2026-11-20T10:00:00Z",
        "html_url": "https://github.com/r/r/actions/runs/1",
        "head_branch": "ft/topic",
        "head_sha": "a" * 40,
    }
    later = first.copy()
    later.update(id=2, conclusion="cancelled", run_attempt=1)
    failed = job("Python", 0, 30)
    failed.update(
        conclusion="failure", id=11, steps=[{**job("Pytest", 0, 30), "conclusion": "failure"}]
    )
    startup = job("Classify changes", 0, 4)
    startup.update(conclusion="failure", id=12)
    passed = job("Python", 0, 20)
    passed.update(run_attempt=2, id=13, steps=[job("Pytest", 0, 20)])
    billable = billable_job_minutes(
        {
            "billable": {
                "UBUNTU": {
                    "job_runs": [
                        {"job_id": 11, "duration_ms": 30_000},
                        {"job_id": 13, "duration_ms": 20_000},
                    ],
                }
            }
        }
    )
    assert runner_seconds(startup) == 0
    assert billable == {11: 0.5, 13: 1 / 3}
    report_reliability([first, later], {1: [failed, passed], 2: [startup]}, billable)
    text = capsys.readouterr().out
    for evidence in (
        "Workflow attempts: 3",
        "unchanged branch/head: 1",
        "prior failed attempt: [1]",
        "cause unverified",
        "Python / Pytest",
        "0.83",
    ):
        assert evidence in text
