"""Prepare, persist, and publish an agent's pre-opening PR assessment."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from scripts.check_test_footprint import check_description, footprint
from scripts.pr_assessment import (
    MAIN,
    MARKER,
    REPOSITORY,
    Blocked,
    clock,
    comment_body,
    read_assessment,
    require_complete,
    submitted_assessment,
)
from scripts.pr_policy import GitTree

LOCAL = Path(".local/pr-delivery")
SYNC = LOCAL / "sync.json"
PREPARED = LOCAL / "assessment.json"


def run(*args: str, input_text: str | None = None, timeout: int | None = None) -> str:
    result = subprocess.run(
        args, input=input_text, text=True, stdout=subprocess.PIPE, check=True, timeout=timeout
    )
    return result.stdout.strip()


def remote_git(*args: str) -> str:
    """Fetch or push through the agent tooling's bounded transport retry."""
    from scripts import agent_tasks

    try:
        return agent_tasks.git(*args)
    except agent_tasks.Unavailable as error:
        raise Blocked(f"GitHub is unreachable; retry later: {error}") from error


def anchor() -> tuple[str, str]:
    branch = run("git", "branch", "--show-current")
    if branch in {"", MAIN} or not Path(".git").is_file():
        raise Blocked("Use a dedicated task branch in its linked worktree.")
    if run("git", "status", "--porcelain"):
        raise Blocked("Commit the task and resolve conflicts before continuing.")
    return branch, run("git", "rev-parse", "HEAD")


def target_base(branch: str) -> tuple[str, bool]:
    """PR base and draft flag: main for the primary task, a draft into main for a
    standalone integration task, else its integration branch (docs/git-delivery.md,
    Concurrent agents). Reads the task's GitHub registration."""
    from scripts import agent_tasks

    try:
        agent = agent_tasks.Agent(agent_tasks.GitHubCLI(), Path.cwd())
        return agent.delivery_target(branch)
    except agent_tasks.Blocked as error:
        raise Blocked(str(error)) from error


def record_pull(branch: str, number: int) -> None:
    """Best effort: the registration names the task's PR for agent-merge."""
    from scripts import agent_tasks

    try:
        agent = agent_tasks.Agent(agent_tasks.GitHubCLI(), Path.cwd())
        agent.checkpoint("", branch=branch, pr=str(number))
    except agent_tasks.Blocked as error:
        print(f"Registration not updated ({error}); run make agent-checkpoint PR={number}.")


def save(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = path.with_suffix(".tmp")
    with staging.open("w") as file:
        file.write(json.dumps(record, indent=2) + "\n")
    staging.replace(path)


def load(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise Blocked(f"Missing {path}. Resume from the preceding delivery step.")
    return dict(json.loads(path.read_text()))


def sync() -> None:
    branch, head = anchor()
    if SYNC.exists():
        state = load(SYNC)
        if state["branch"] != branch:
            raise Blocked("The saved synchronization belongs to a different task branch.")
    else:
        base_ref, draft = target_base(branch)
        remote_git("fetch", "origin", base_ref)
        state = {
            "branch": branch,
            "base_ref": base_ref,
            "draft": draft,
            "base_sha": run("git", "rev-parse", "FETCH_HEAD"),
            "start": head,
        }
        save(SYNC, state)
    base = state["base_sha"]
    if GitTree(Path.cwd()).merge_base(head, base) != base:
        run("git", "merge", "--no-edit", base)
    print(f"Base {base}; review final head {run('git', 'rev-parse', 'HEAD')}.")


def validate_local(path: Path) -> dict[str, Any]:
    branch, head = anchor()
    review = read_assessment(path.read_text())
    require_complete(review)
    if (review["branch"], review["head_sha"]) != (branch, head):
        raise Blocked("The assessment must match the exact local branch and head.")
    base = review["base_sha"]
    tree = GitTree(Path.cwd())
    if tree.merge_base(head, base) != base or tree.risk(base, head) != review["risk"]:
        raise Blocked("Confirm the reviewed base and computed risk before publishing.")
    return review


def prepare(path: Path) -> None:
    review = validate_local(path)
    expected = load(SYNC)
    if (review["branch"], review["base_sha"]) != (expected["branch"], expected["base_sha"]):
        raise Blocked("The final assessment must reference the successfully fetched main.")
    save(PREPARED, review)
    print(f"Prepared review for {review['head_sha']} in {PREPARED}.")


def github(*args: str, input_text: str | None = None) -> Any:
    # Reads retry a dropped connection; mutations run once and report failure.
    attempts = 1 if "--method" in args else 4
    for attempt in range(attempts):
        try:
            response = run("gh", "api", *args, input_text=input_text, timeout=40)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if attempt + 1 == attempts:
                raise
            time.sleep(2 * (attempt + 1))
            continue
        return json.loads(response) if response else None
    raise AssertionError("unreachable")


def check_author(review: dict[str, Any]) -> dict[str, Any]:
    actor = dict(github("user"))
    if actor["login"].lower() != review["agent"]["github_login"].lower():
        raise Blocked("Authenticate GitHub CLI as the assessed PR author.")
    return actor


def assessment_comments(number: int) -> list[dict[str, Any]]:
    path = f"repos/{REPOSITORY}/issues/{number}/comments?per_page=100"
    return [note for page in github("--paginate", "--slurp", path) for note in page]


def publish(
    pull: dict[str, Any],
    review: dict[str, Any],
    actor: dict[str, Any],
    *,
    opening: bool,
    prior_review: tuple[int, dict[str, Any]] | None = None,
    check_live: Callable[[], None] | None = None,
) -> None:
    synced = load(SYNC) if SYNC.exists() else {}
    base_ref, draft = synced.get("base_ref", MAIN), bool(synced.get("draft"))
    if (pull["state"], pull["draft"], pull["base"]["ref"]) != ("open", draft, base_ref):
        kind = "draft" if draft else "ready"
        raise Blocked(f"Publication requires an open, {kind} PR against {base_ref}.")
    if (pull["head"]["ref"], pull["head"]["sha"], pull["user"]["id"]) != (
        review["branch"],
        review["head_sha"],
        actor["id"],
    ):
        raise Blocked("STALE_DECISION: the PR author, branch or head changed. Re-review.")
    if opening and clock(review["reviewed_at"]) > clock(pull["created_at"]):
        raise Blocked("The saved assessment was completed after this PR was opened.")
    path = f"repos/{REPOSITORY}/issues/{pull['number']}/comments"
    body = comment_body(review)
    notes = assessment_comments(pull["number"])
    latest = max(
        (
            note
            for note in notes
            if note["user"]["id"] == actor["id"] and note["body"].startswith(MARKER)
        ),
        key=lambda note: note["id"],
        default=None,
    )
    if latest is None or latest["body"] != body:
        if prior_review is not None:
            assessment, source = submitted_assessment(pull, notes)
            if (source["id"], assessment) != prior_review:
                raise Blocked("STALE_DECISION: the prior assessment changed. Rerun the review.")
        if check_live:
            check_live()
        latest = github(
            "--method", "POST", path, "--input", "-", input_text=json.dumps({"body": body})
        )
    print(latest["html_url"])


def deliver(title: str, body_file: Path) -> None:
    review = validate_local(PREPARED)
    actor = check_author(review)
    if not body_file.is_file() or not body_file.read_text().strip():
        raise Blocked("Provide a complete PR description before pushing.")
    # AGENTS.md, Test governance: new test files, removed tests and skips are explained.
    problems = check_description(
        body_file.read_text(), footprint(review["base_sha"], review["head_sha"])
    )
    if problems:
        raise Blocked(" ".join(problems))
    branch = review["branch"]
    synced = load(SYNC)
    base_ref, draft = synced.get("base_ref", MAIN), bool(synced.get("draft"))
    query = urlencode(
        {"head": f"{REPOSITORY.split('/')[0]}:{branch}", "base": base_ref, "state": "open"}
    )
    path = f"repos/{REPOSITORY}/pulls?{query}"
    pulls = github(path)
    if not pulls:
        remote_git("push", "-u", "origin", f"HEAD:refs/heads/{branch}")
        print(
            run(
                "gh",
                "pr",
                "create",
                "--repo",
                REPOSITORY,
                "--base",
                base_ref,
                "--head",
                branch,
                "--title",
                title,
                "--body-file",
                str(body_file),
                *(["--draft"] if draft else []),
            )
        )
        pulls = github(path)
    if len(pulls) != 1:
        raise Blocked("Could not identify exactly one open PR. Reconcile the branch on GitHub.")
    if draft:
        record_pull(branch, int(pulls[0]["number"]))
    publish(pulls[0], review, actor, opening=True)


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("sync")
    prepared = commands.add_parser("prepare")
    prepared.add_argument("assessment", type=Path)
    delivery = commands.add_parser("deliver")
    delivery.add_argument("--title", required=True)
    delivery.add_argument("--body-file", type=Path, required=True)
    revised = commands.add_parser("publish")
    revised.add_argument("number", type=int)
    revised.add_argument("assessment", type=Path)
    args = parser.parse_args()
    try:
        match args.action:
            case "sync":
                sync()
            case "prepare":
                prepare(args.assessment)
            case "deliver":
                deliver(args.title, args.body_file)
            case "publish":
                review = validate_local(args.assessment)
                actor = check_author(review)
                pull = github(f"repos/{REPOSITORY}/pulls/{args.number}")
                publish(pull, review, actor, opening=False)
    except (Blocked, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"Delivery paused. Preserve this worktree and saved evidence. {error}")


if __name__ == "__main__":
    main()
