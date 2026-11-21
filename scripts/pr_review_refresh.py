"""Inspect a stale MatchForge assessment and refresh it after human review."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts import pr_delivery, pr_review_checks
from scripts.pr_assessment import (
    MAIN,
    OWNER_ID,
    REPOSITORY,
    Blocked,
    read_assessment,
    require_complete,
    submitted_assessment,
)
from scripts.pr_freshness import eligible
from scripts.pr_policy import GitTree
from scripts.pr_service_state import exclusive, write_state

REPO_API = f"repos/{REPOSITORY}"
REPO_URL = f"https://github.com/{REPOSITORY}"
FETCH_URL = f"{REPO_URL}.git"


def current(number: int) -> tuple[dict[str, Any], str]:
    pull = pr_delivery.github(f"{REPO_API}/pulls/{number}")
    base = pr_delivery.github(f"{REPO_API}/git/ref/heads/{MAIN}")["object"]["sha"]
    if not eligible(pull) or pull["draft"]:
        raise Blocked("PR_NOT_READY: use an open, unpaused, same-repository PR ready against main.")
    return pull, base


def previous(pull: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    return submitted_assessment(pull, pr_delivery.assessment_comments(pull["number"]))


def inventory(raw: bytes) -> dict[str, list[str]]:
    rows = raw.decode("utf-8", "surrogateescape").split("\0")[:-1]
    return {
        path: metadata.removeprefix(":").split()
        for metadata, path in zip(rows[::2], rows[1::2], strict=True)
    }


def diff_url(base: str, head: str) -> str:
    return f"{REPO_URL}/compare/{base}...{head}"


def inspect(
    tree: GitTree, pull: dict[str, Any], base: str, prior: dict[str, Any], note: dict[str, Any]
) -> dict[str, Any]:
    head = pull["head"]["sha"]
    branch_base = tree.merge_base(head, base)
    risk = tree.risk(branch_base, head)
    old = inventory(tree.changes(prior["base_sha"], prior["head_sha"]))
    new = inventory(tree.changes(branch_base, head))
    try:
        tree.reviewed(prior, head, base)
        require_complete(prior)
        if prior["risk"] != risk:
            raise Blocked("RISK_MISMATCH: current risk differs from the prior assessment")
    except Blocked as error:
        state = "REVIEW_REFRESH_REQUIRED"
        reason = str(error).removeprefix("REVIEW_REFRESH_REQUIRED: ")
    else:
        state, reason = "UNCHANGED_REVIEW_VALID", "Exact reviewed changes and Git provenance match."
    conflicts = tree.conflict_paths(base, head) if branch_base != base else ()
    if conflicts:
        state = "CONFLICT_NEEDS_REPAIR"
        reason = f"Resolve {', '.join(map(repr, conflicts))}, test and push the repaired branch."
    return {
        "state": state,
        "reason": reason,
        "pr": pull["number"],
        "head": head,
        "base": base,
        "branch_base": branch_base,
        "risk": risk,
        "title": pull["title"],
        "body": pull["body"],
        "diff": diff_url(branch_base, head),
        "prior_diff": diff_url(prior["base_sha"], prior["head_sha"]),
        "prior_comment": f"{REPO_URL}/pull/{pull['number']}#issuecomment-{note['id']}",
        "prior_assessment": prior,
        "comment_id": note["id"],
        "changed_since_review": {
            path: {"old": old.get(path), "current": new.get(path)}
            for path in sorted(old.keys() | new.keys())
            if old.get(path) != new.get(path)
        },
        "current_files": new,
    }


def print_packet(packet: dict[str, Any]) -> None:
    print(f"{packet['state']}: {packet['reason']}")
    print(f"Head {packet['head']} · main {packet['base']} · risk {packet['risk']}")
    print(f"Current diff: {packet['diff']}\nPrior diff: {packet['prior_diff']}")
    changes = packet["changed_since_review"]
    for path, change in list(changes.items())[:30]:

        def modes(metadata: list[str] | None) -> str:
            return " → ".join(metadata[:2]) if metadata else "absent"

        print(f"  {path!r}: reviewed {modes(change['old'])}; current {modes(change['current'])}")
    if len(changes) > 30:
        print(f"  {len(changes) - 30} more paths in the review packet.")


def required_input(prompt: str) -> str:
    result = input(prompt).strip()
    if not result:
        raise Blocked("REVIEW_NOTES_REQUIRED: enter substantive review notes.")
    return result


def human_assessment(packet: dict[str, Any], actor: dict[str, Any]) -> dict[str, Any]:
    if not sys.stdin.isatty():
        raise Blocked("READY_FOR_OWNER_REVIEW: rerun from the owner's interactive terminal.")
    if actor["id"] != OWNER_ID:
        raise Blocked("OWNER_REVIEW_REQUIRED: use the owner-authored PR and owner GitHub login.")
    prior = packet["prior_assessment"]
    print("Review both anchored diffs, task requirements, risk and current check logs.")
    print("High-risk paths require substantive security/operational review and separate approval.")
    code = required_input("Code, requirements and risk review notes: ")
    reports = required_input("Test, report and untested-scope review notes: ")
    summary = required_input("Assessment summary: ")
    follow_ups = list(prior["follow_ups"])
    print(f"Retaining {len(follow_ups)} prior follow-up(s) and their existing Issue gates.")
    additional = input("New follow-ups as schema-compatible JSON array (Enter for none): ").strip()
    if additional:
        try:
            entries = json.loads(additional)
        except json.JSONDecodeError as error:
            raise Blocked("SELF_REVIEW_INVALID: enter a JSON follow-up array.") from error
        if not isinstance(entries, list):
            raise Blocked("SELF_REVIEW_INVALID: enter a JSON follow-up array.")
        follow_ups.extend(entries)
    if input("Any blockers, open decisions or unreviewed content? [yes/no]: ").strip() != "no":
        raise Blocked(
            "SELF_REVIEW_BLOCKED: resolve blockers and finish the review before publishing."
        )
    expected = f"reviewed {packet['head']} {packet['base']}"
    if input(f"Confirm by typing '{expected}': ").strip() != expected:
        raise Blocked("OWNER_REVIEW_REQUIRED: exact-scope confirmation was not supplied.")
    record = prior | {
        "head_sha": packet["head"],
        "base_sha": packet["base"],
        "risk": packet["risk"],
        "agent": {"name": f"{actor['login']} (human review)", "github_login": actor["login"]},
        "reviewed_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "status": "COMPLETE_WITH_FOLLOWUPS" if follow_ups else "COMPLETE_NO_FOLLOWUPS",
        "code_review": code,
        "report_review": reports,
        "summary": summary,
        "blocking_issues": [],
        "follow_ups": follow_ups,
        "verification": packet["verification"],
    }
    return read_assessment(json.dumps(record))


def refresh(number: int, root: Path, *, status: bool = False) -> None:
    pull, base = current(number)
    prior, note = previous(pull)
    tree = GitTree(Path.cwd())
    # Fetch the GitHub refs from the canonical repository, without moving local branches.
    pr_delivery.run(
        "git",
        "fetch",
        "--no-tags",
        "--no-write-fetch-head",
        "--no-recurse-submodules",
        FETCH_URL,
        f"refs/heads/{MAIN}",
        f"refs/pull/{number}/head",
        timeout=90,
    )
    try:
        for sha in (prior["base_sha"], prior["head_sha"]):
            try:
                tree.git("cat-file", "-e", f"{sha}^{{commit}}")
            except subprocess.CalledProcessError:
                pr_delivery.run(
                    "git",
                    "fetch",
                    "--no-tags",
                    "--no-write-fetch-head",
                    "--no-recurse-submodules",
                    FETCH_URL,
                    sha,
                    timeout=90,
                )
        packet = inspect(tree, pull, base, prior, note)
    except subprocess.CalledProcessError as error:
        raise Blocked(
            "REVIEW_REFRESH_REQUIRED: exact Git objects unavailable. "
            "Restore reviewed commits and retry."
        ) from error
    print_packet(packet)
    require_current(packet, pull)
    if packet["state"] == "UNCHANGED_REVIEW_VALID":
        next_step(packet)
        return
    if status:
        raise Blocked("REVIEW_REFRESH_REQUIRED: run make pr-review-refresh to prepare the packet.")
    location = root / str(number) / f"{packet['head']}-{base}-{note['id']}"
    location.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_state(location / "packet.json", packet)
    print(f"Review packet: {location / 'packet.json'}")
    actor = pr_delivery.check_author(prior)
    if actor["id"] != pull["user"]["id"] or actor["id"] != OWNER_ID:
        raise Blocked("OWNER_REVIEW_REQUIRED: authenticate GitHub CLI as the owner and PR author.")
    plan, verification = pr_review_checks.verify(
        tree, base, packet["head"], list(packet["current_files"]), location
    )
    failed = any(item["outcome"] == "FAIL" for item in verification)
    packet.update(
        plan=plan,
        verification=verification,
        state="TEST_FAILURE" if failed else "READY_FOR_OWNER_REVIEW",
    )
    write_state(location / "packet.json", packet)
    for item in verification:
        print(f"{item['outcome']} {item['command']}: {item['result']}")
    if failed:
        raise Blocked("TEST_FAILURE: inspect packet logs, fix failures, and rerun.")
    assessment = human_assessment(packet, actor)
    require_complete(assessment)
    write_state(location / "assessment.json", assessment)
    publish_review(number, pull, packet, assessment, actor)
    next_step(packet)


def require_current(packet: dict[str, Any], pull: dict[str, Any]) -> None:
    if packet["state"] == "CONFLICT_NEEDS_REPAIR":
        raise Blocked("CONFLICT_NEEDS_REPAIR: follow the conflict instructions above.")
    if packet["branch_base"] != packet["base"]:
        raise Blocked("BRANCH_BEHIND: wait for the controller to synchronize main and retry.")
    if pull["mergeable"] is not True:
        raise Blocked(
            "GITHUB_PENDING: GitHub has not confirmed mergeability. Inspect the PR and retry."
        )


def publish_review(
    number: int,
    original: dict[str, Any],
    packet: dict[str, Any],
    assessment: dict[str, Any],
    actor: dict[str, Any],
) -> None:
    def check_live() -> None:
        live, base = current(number)
        if (live["head"]["sha"], base, live["mergeable"]) != (packet["head"], packet["base"], True):
            raise Blocked("STALE_DECISION: head, main or mergeability changed. Rerun the review.")
        if any(live[key] != original[key] for key in ("title", "body", "user", "labels")):
            raise Blocked("STALE_DECISION: PR requirements or authority changed. Rerun the review.")
        if live["head"]["ref"] != original["head"]["ref"]:
            raise Blocked("STALE_DECISION: PR branch changed. Rerun the review.")

    pr_delivery.publish(
        original,
        assessment,
        actor,
        opening=False,
        prior_review=(packet["comment_id"], packet["prior_assessment"]),
        check_live=check_live,
    )
    check_live()


def next_step(packet: dict[str, Any]) -> None:
    if packet["risk"] == "HIGH":
        print(
            f"READY_FOR_OWNER_APPROVAL: make owner-approve PR={packet['pr']} "
            "or use Admin Approvals."
        )
    else:
        print("Review evidence is ready. The controller still checks all required merge gates.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("number", type=int)
    args = parser.parse_args()
    if args.number < 1:
        parser.error("PR must be a positive number")
    os.umask(0o077)
    try:
        args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        with exclusive(args.state / f"{args.number}.lock") as acquired:
            if not acquired:
                raise Blocked("REVIEW_BUSY: another local refresh owns this PR.")
            refresh(args.number, args.state.resolve(), status=args.status)
    except (EOFError, OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Review refresh stopped. {error}")


if __name__ == "__main__":
    main()
