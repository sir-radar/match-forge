"""Report GitHub Actions CI timings without downloading logs or test artifacts."""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import NamedTuple, NotRequired, TypedDict, cast


class Run(TypedDict):
    id: int
    run_attempt: int
    run_started_at: str
    conclusion: str
    html_url: str
    event: str
    head_sha: str
    head_branch: str


class Step(TypedDict):
    name: str
    conclusion: str
    started_at: str | None
    completed_at: str | None


class Job(Step):
    id: NotRequired[int]
    html_url: NotRequired[str]
    run_attempt: int
    created_at: str | None
    steps: list[Step]


class Timings(NamedTuple):
    seconds: float
    budget: tuple[int, int] | None = None


# Advisory median and p95 thresholds in seconds. See docs/ci.md.
WORKFLOW_BUDGET = (900, 1140)
SELECTIVE_PR_BUDGET = (180, 300)
STEP_BUDGETS = {
    "Check format, lint, architecture and project status": (90, 150),
    "Run Python unit tests and enforce coverage": (420, 540),
    "Run Rust, Go and frontend unit tests": (40, 90),
    "Build Python, Rust, Go and frontend": (60, 100),
    "Install Playwright system packages": (90, 180),
    "Install Playwright browsers": (25, 60),
    "Run isolated database integration and live browser checks": (600, 720),
    "Run isolated database integration shard": (360, 480),
    "Run standalone browser and accessibility checks": (95, 130),
}


def github(path: str) -> dict[str, object]:
    result = subprocess.run(
        ["gh", "api", path], check=True, stdout=subprocess.PIPE, text=True, timeout=30
    )
    return cast(dict[str, object], json.loads(result.stdout))


def elapsed(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    first = datetime.fromisoformat(start.replace("Z", "+00:00"))
    last = datetime.fromisoformat(end.replace("Z", "+00:00"))
    seconds = (last - first).total_seconds()
    return seconds if seconds >= 0 else None


def scope(jobs: list[Job]) -> str:
    for job in jobs:
        for step in job["steps"]:
            prefix = "Verify required jobs ("
            if step["name"].startswith(prefix) and step["name"].endswith(")"):
                return step["name"][len(prefix) : -1]
    legacy_build_names = {"Build, integration and browser checks", "Build and static checks"}
    if any(job["name"] in legacy_build_names and job["conclusion"] != "skipped" for job in jobs):
        return "legacy-full"
    return "legacy-other"


BASE = "Classify changes"
GO = "Go checks and integration build"
WEB = "Frontend checks and build"
GATES = {"Deterministic checks", "Scheduled verification"}
DEPENDENCIES = {
    "Standalone browser and accessibility checks": {BASE, WEB},
    "Integration (live)": {BASE, GO, WEB},
    "Scheduled PITR and retention rehearsal": {BASE},
}


def predecessors(name: str, jobs: dict[str, Job]) -> list[Job]:
    prefix = name.split(" / ", 1)[0]
    if name in GATES:
        names = jobs.keys() - GATES
    elif prefix.startswith("Integration ("):
        names = DEPENDENCIES.get(prefix, {BASE, GO})
    else:
        names = DEPENDENCIES.get(prefix, {BASE}) - {name}
    return [jobs[key] for key in names if key in jobs]


def critical_path(jobs: list[Job]) -> list[Job]:
    """Trace the last completed dependency in the component CI graph."""
    available = {job["name"]: job for job in jobs if job["completed_at"] and job["started_at"]}
    if BASE not in available:
        return []
    last = max(available.values(), key=lambda job: job["completed_at"] or "")
    chain = [last]
    while upstream := predecessors(last["name"], available):
        last = max(upstream, key=lambda job: job["completed_at"] or "")
        chain.append(last)
    return chain[::-1]


def record_critical(
    run: Run,
    jobs: list[Job],
    metrics: dict[str, list[Timings]],
    kind: str,
) -> None:
    chain = critical_path(jobs)
    if not chain:
        return
    execution = queue = dispatch = 0.0
    previous = run["run_started_at"]
    for job in chain:
        dispatch += elapsed(previous, job["created_at"]) or 0
        queue += elapsed(job["created_at"], job["started_at"]) or 0
        execution += elapsed(job["started_at"], job["completed_at"]) or 0
        previous = job["completed_at"] or previous
    for name, seconds in (
        ("execution", execution),
        ("dispatch", dispatch),
        ("runner queue", queue),
    ):
        metrics[f"{kind}: critical path {name}"].append(Timings(seconds))


def record_run(run: Run, jobs: list[Job], metrics: dict[str, list[Timings]], event: str) -> None:
    current = [job for job in jobs if job["run_attempt"] == run["run_attempt"]]
    if run["conclusion"] != "success":
        return
    for job in current:
        for step in job["steps"]:
            seconds = elapsed(step["started_at"], step["completed_at"])
            if step["conclusion"] == "success" and seconds is not None:
                label = f"Step: {job['name']} / {step['name']}"
                budget = STEP_BUDGETS.get(step["name"])
                # The old Install Playwright browsers step also installed apt packages.
                if job["name"] == "Deterministic checks":
                    budget = None
                metrics[label].append(Timings(seconds, budget))
        seconds = elapsed(job["started_at"], job["completed_at"])
        if job["conclusion"] == "success" and seconds is not None:
            metrics[f"Job: {job['name']}"].append(Timings(seconds))
    if run["run_attempt"] == 1:
        record_workflow(run, current, metrics, event)


def record_workflow(
    run: Run, jobs: list[Job], metrics: dict[str, list[Timings]], event: str
) -> None:
    kind = scope(jobs)
    executed = [job for job in jobs if job["conclusion"] != "skipped"]
    if not executed:
        return
    budget = workflow_budget(kind, event)
    finished = [job["completed_at"] for job in executed if job["completed_at"]]
    wall = elapsed(run["run_started_at"], max(finished, default=None))
    if wall is not None:
        metrics[f"{kind}: workflow wall time"].append(Timings(wall, budget))
    queue = [elapsed(job["created_at"], job["started_at"]) for job in executed]
    known = [seconds for seconds in queue if seconds is not None]
    execution = [elapsed(job["started_at"], job["completed_at"]) for job in executed]
    metrics[f"{kind}: total job execution (runner-seconds)"].append(
        Timings(sum(seconds for seconds in execution if seconds is not None))
    )
    if known:
        metrics[f"{kind}: longest job queue"].append(Timings(max(known), (10, 60)))
    record_critical(run, executed, metrics, kind)


def workflow_budget(kind: str, event: str) -> tuple[int, int] | None:
    if kind in {"legacy-other", "documentation-only"}:
        return None
    if kind in {"component-selection", "ci-policy", "delivery-policy"} and event == "pull_request":
        return SELECTIVE_PR_BUDGET
    return WORKFLOW_BUDGET


def cache_results(job: Job) -> list[str]:
    results = []
    steps = {step["name"]: step["conclusion"] for step in job["steps"]}
    for name, outcome in steps.items():
        if name.startswith("Cache (") and outcome == "success":
            results.append(name)
    for tool in ("Go tools", "Goose", "Go linter"):
        if steps.get(f"Restore pinned {tool}") == "success":
            installed = steps.get(f"Install pinned {tool}")
            if installed in {"skipped", "success"}:
                results.append(f"Cache ({tool}): {'hit' if installed == 'skipped' else 'miss'}")
    return results


def report_metrics(metrics: dict[str, list[Timings]]) -> None:
    print("\n| Metric | Samples | Median (s) | p95 (s) | Budget median / p95 (s) |")
    print("| --- | ---: | ---: | ---: | ---: |")
    warnings = []
    for name, samples in sorted(metrics.items()):
        values = sorted(value.seconds for value in samples)
        count = len(values)
        median = statistics.median(values)
        p95 = values[math.ceil(0.95 * count) - 1] if count >= 10 else None
        p95_text = f"{p95:g}" if p95 is not None else "—"
        budget = samples[0].budget
        budget_text = f"{budget[0]} / {budget[1]}" if budget else "—"
        print(f"| {name} | {count} | {median:g} | {p95_text} | {budget_text} |")
        if budget and count >= 5 and (median > budget[0] or (p95 is not None and p95 > budget[1])):
            warnings.append(name)
    for name in warnings:
        print(f"\n- **Over budget:** {name}")


def fetch_jobs(base: str, run_id: int, *, all_attempts: bool = False) -> list[Job]:
    status = "all" if all_attempts else "latest"
    response = github(f"{base}/runs/{run_id}/jobs?filter={status}&per_page=100")
    jobs = cast(list[Job], response["jobs"])
    if len(jobs) != response["total_count"]:
        raise ValueError(f"Run {run_id} has more than 100 job attempts")
    return jobs


def compare(repository: str, baseline: list[int], candidate: list[int]) -> None:
    base = f"repos/{repository}/actions"
    print("\n| Sample | Run | Event / scope | Result | Wall (s) | Runner-min | Final dependency |")
    print("| --- | --- | --- | --- | ---: | ---: | --- |")
    for name, ids in (("Baseline", baseline), ("Candidate", candidate)):
        for run_id in ids:
            run = cast(Run, github(f"{base}/runs/{run_id}"))
            jobs = [j for j in fetch_jobs(base, run_id) if j["conclusion"] != "skipped"]
            chain = critical_path(jobs)
            wall = elapsed(
                run["run_started_at"],
                max((j["completed_at"] for j in jobs if j["completed_at"]), default=None),
            )
            minutes = sum(elapsed(j["started_at"], j["completed_at"]) or 0 for j in jobs) / 60
            final = chain[-2]["name"] if len(chain) >= 2 else "unknown"
            print(
                f"| {name} | [{run_id}]({run['html_url']}) | {run['event']} / {scope(jobs)} | "
                f"{run['conclusion']} | {wall if wall is not None else '—'} | "
                f"{minutes:.2f} | {final} |"
            )


def release_timings(state: dict[str, object]) -> dict[str, list[Timings]]:
    metrics: dict[str, list[Timings]] = defaultdict(list)
    for record in cast(list[dict[str, object]], state["releases"]):
        pull = cast(dict[str, str] | None, record.get("pull_request"))
        deployed = record.get("service_deployed_at")
        if (
            pull
            and isinstance(deployed, str)
            and (seconds := elapsed(pull.get("merged_at"), deployed)) is not None
        ):
            metrics["PR merge to verified healthy deployment"].append(Timings(seconds))
    return metrics


def runner_seconds(job: Job) -> float:
    # GitHub can supply timestamps for a refused or skipped job that never ran.
    if job["conclusion"] == "skipped" or not job["steps"]:
        return 0
    return elapsed(job["started_at"], job["completed_at"]) or 0


def billable_job_minutes(timing: dict[str, object]) -> dict[int, float]:
    """Use GitHub's reported milliseconds, before any billing multipliers or rounding."""
    billable = cast(dict[str, dict[str, list[dict[str, int]]]], timing["billable"])
    return {
        run["job_id"]: run["duration_ms"] / 60_000
        for platform in billable.values()
        for run in platform.get("job_runs", [])
    }


def failure_signatures(jobs: list[Job]) -> list[tuple[str, str, str]]:
    """Only use GitHub's job/step names. Logs and artifact contents can contain credentials."""
    return [
        (
            job["name"],
            next(
                (step["name"] for step in job["steps"] if step["conclusion"] == "failure"),
                "startup without steps" if not job["steps"] else "no failed step reported",
            ),
            job.get("html_url", ""),
        )
        for job in jobs
        if job["conclusion"] in {"failure", "timed_out", "startup_failure", "action_required"}
        and job["name"] not in GATES
        and not job["name"].endswith("Deterministic checks")
    ]


def budget_status(used: float, included: float) -> str:
    if not (math.isfinite(used) and math.isfinite(included) and used >= 0 and included > 0):
        raise ValueError("Usage and included minutes must be finite and the allowance positive")
    percent = 100 * used / included
    if percent >= 100:
        return f"CI_BUDGET_BLOCKED ({percent:.1f}% of included minutes)"
    warning = max((value for value in (70, 85, 95) if percent >= value), default=0)
    return f"{percent:.1f}% of included minutes" + (
        f" (crossed {warning}% warning)" if warning else ""
    )


def report_reliability(
    runs: list[Run], histories: dict[int, list[Job]], billable: dict[int, float]
) -> None:
    revisions = Counter((run["head_branch"], run["head_sha"]) for run in runs)
    signatures: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    first_links: dict[tuple[str, str], str] = {}
    by_job: dict[str, list[Job]] = defaultdict(list)
    rerun_success: list[int] = []
    cancelled: Counter[str] = Counter()
    for run in runs:
        jobs = histories[run["id"]]
        for job in jobs:
            by_job[job["name"]].append(job)
        if run["conclusion"] == "success" and any(
            job["run_attempt"] < run["run_attempt"]
            for job in jobs
            if job["conclusion"] in {"failure", "timed_out", "startup_failure"}
        ):
            rerun_success.append(run["id"])
        if run["conclusion"] == "cancelled":
            superseded = any(
                later["head_branch"] == run["head_branch"]
                and later["head_sha"] != run["head_sha"]
                and later["run_started_at"] >= run["run_started_at"]
                for later in runs
            )
            cancelled["successor observed" if superseded else "cause unverified"] += 1
        latest_first = sorted(jobs, key=lambda job: job["run_attempt"], reverse=True)
        for job_name, step, link in failure_signatures(latest_first):
            key = (job_name, step)
            signatures[key][run["head_sha"]] += 1
            first_links.setdefault(key, link)

    print(f"- Workflow attempts: {sum(run['run_attempt'] for run in runs)}")
    print(
        f"- Additional runs on an unchanged branch/head: {sum(n - 1 for n in revisions.values())}"
    )
    print(f"- Success after a prior failed attempt: {rerun_success}")
    print(f"- Cancelled workflows: {dict(cancelled)}")
    print("\n| Job | Measured runner-min | GitHub billable min | Excluded / skipped |")
    print("| --- | ---: | ---: | ---: |")
    for name, jobs in sorted(by_job.items()):
        minutes = sum(map(runner_seconds, jobs)) / 60
        amounts = [billable[job.get("id", 0)] for job in jobs if job.get("id", 0) in billable]
        value = (
            f"{sum(amounts):.2f}" if amounts and (sum(amounts) or not minutes) else "unavailable"
        )
        print(f"| {name} | {minutes:.2f} | {value} | {sum(not runner_seconds(j) for j in jobs)} |")
    print("\n| Failure signature | Occurrences | Distinct heads | History | Latest job |")
    print("| --- | ---: | ---: | --- | --- |")
    ranked = sorted(signatures.items(), key=lambda item: (-item[1].total(), item[0]))
    for (job_name, step), counts in ranked[:10]:
        history = "repeated" if counts.total() > 1 else "first observed in sample"
        link = first_links[job_name, step]
        print(
            f"| {job_name} / {step} | {counts.total()} | {len(counts)} | "
            f"{history} | [{link}]({link}) |"
        )
    print(
        "\nAn unchanged-head success after a failure requires triage before calling a test flaky."
    )


def report(repository: str, event: str, limit: int) -> None:
    branch = "&branch=main" if event == "push" else ""
    base = f"repos/{repository}/actions"
    response = github(
        f"{base}/workflows/ci.yml/runs?event={event}{branch}&status=completed&per_page={limit}"
    )
    runs = cast(list[Run], response["workflow_runs"])
    metrics: dict[str, list[Timings]] = defaultdict(list)
    outcomes = Counter(run["conclusion"] for run in runs)
    job_outcomes: Counter[str] = Counter()
    caches: Counter[str] = Counter()
    scopes: Counter[str] = Counter()
    selection: Counter[tuple[str, str, str]] = Counter()
    all_attempt_seconds = 0.0
    previous_attempt_seconds = 0.0
    histories: dict[int, list[Job]] = {}
    billable: dict[int, float] = {}
    timing_available = True
    for run in runs:
        jobs = histories[run["id"]] = fetch_jobs(base, run["id"], all_attempts=True)
        if timing_available:
            try:
                billable.update(billable_job_minutes(github(f"{base}/runs/{run['id']}/timing")))
            except (subprocess.SubprocessError, KeyError, ValueError):
                timing_available = False
        job_outcomes.update(job["conclusion"] for job in jobs)
        previous_attempt_seconds += sum(
            runner_seconds(job) for job in jobs if job["run_attempt"] < run["run_attempt"]
        )
        all_attempt_seconds += sum(runner_seconds(job) for job in jobs)
        caches.update(result for job in jobs for result in cache_results(job))
        latest = [job for job in jobs if job["run_attempt"] == run["run_attempt"]]
        reason = scope(latest)
        scopes[reason] += 1
        selection.update((reason, job["name"], job["conclusion"]) for job in latest)
        record_run(run, jobs, metrics, event)

    print(f"\n### {event}: latest {len(runs)} completed runs")
    print(f"\n- Latest workflow outcomes: {dict(outcomes)}")
    print(f"- Job outcomes across all attempts: {dict(job_outcomes)}")
    print(f"- Runs with reruns: {sum(run['run_attempt'] > 1 for run in runs)}")
    print(f"- Runner-seconds spent on prior attempts: {previous_attempt_seconds:g}")
    print(f"- Runner-seconds across all attempts: {all_attempt_seconds:g}")
    print(f"- Verification scope: {dict(scopes)}")
    print(f"- Cache outcomes: {dict(sorted(caches.items()))}")
    report_metrics(metrics)
    report_reliability(runs, histories, billable)
    print("\n| Scope | Job | Observed result | Runs |")
    print("| --- | --- | --- | ---: |")
    for (reason, job, conclusion), count in sorted(selection.items()):
        print(f"| {reason} | {job} | {conclusion} | {count} |")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--limit", default=20, type=int, choices=range(1, 51), metavar="1-50")
    parser.add_argument("--event", choices=("pull_request", "push", "schedule"))
    parser.add_argument("--baseline-run", action="append", type=int, default=[])
    parser.add_argument("--candidate-run", action="append", type=int, default=[])
    parser.add_argument("--release-state", type=Path)
    parser.add_argument("--account-minutes-used", type=float)
    parser.add_argument("--account-minutes-included", type=float)
    args = parser.parse_args()
    if not args.repo:
        parser.error("--repo or GITHUB_REPOSITORY is required")
    print("## MatchForge CI performance")
    if args.account_minutes_used is not None and args.account_minutes_included is not None:
        status = budget_status(args.account_minutes_used, args.account_minutes_included)
        print(f"\nAccount Actions usage: {status}")
    elif args.account_minutes_used is not None or args.account_minutes_included is not None:
        parser.error("supply both account-minute options from GitHub Billing")
    else:
        print("\nAccount Actions usage requires an owner billing snapshot.")
    if args.baseline_run or args.candidate_run:
        compare(args.repo, args.baseline_run, args.candidate_run)
    else:
        for event in (args.event,) if args.event else ("pull_request", "push", "schedule"):
            report(args.repo, event, args.limit)
    if args.release_state:
        report_metrics(release_timings(json.loads(args.release_state.read_text(encoding="utf-8"))))


if __name__ == "__main__":
    main()
