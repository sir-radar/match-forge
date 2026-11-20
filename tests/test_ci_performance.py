"""Verify timing attribution against a split CI graph and an explicit release record."""

from scripts.ci_performance import Job, critical_path, elapsed, release_timings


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
