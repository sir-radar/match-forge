"""Issue #411: source Issues close when the merged PR that completes them lands.

GitHub closes an Issue natively when a PR whose body says ``Closes #N`` (or
``Fixes``/``Resolves``) merges into the default branch. ``Refs #N`` and
``Tracks #N`` never close anything; they keep partial, epic and evidence-gated
Issues open on purpose.

``check`` diagnoses a PR body before or after the PR is opened. ``reconcile``
is a bounded, rerunnable sweep of merged PRs: it closes an open source Issue
only when GitHub itself links it as closed by a PR merged into ``main`` and the
native close did not happen, and it reports every other open Issue that a
merged PR mentions for review. It never reopens anything and never touches
App-owned obligation Issues, which ``scripts.pr_follow_ups.Registry`` owns.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Protocol

from scripts.pr_assessment import REPOSITORY
from scripts.pr_follow_ups import FOLLOW_UP

DEFAULT_BRANCH = "main"
MARKER = "<!-- matchforge-issue-closure:v1 pr={pull} -->"
KEYWORD = r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)"
REFERENCE = re.compile(
    rf"(?P<keyword>\b{KEYWORD}\s*:?\s+)?"
    r"(?:https://github\.com/(?P<url_repo>[\w.-]+/[\w.-]+)/(?:issues|pull)/(?P<url_number>\d+)"
    r"|(?<![\w/#])(?P<repo>[\w.-]+/[\w.-]+)?#(?P<number>\d+))\b",
    re.IGNORECASE,
)
# A fenced or inline code span never closes or references anything.
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
PAGE = 50


@dataclass(frozen=True)
class Link:
    repository: str
    number: int
    closing: bool


def links(body: str | None) -> list[Link]:
    """Issue references in a PR body, in order, one per (repository, number).

    A reference is closing only when a GitHub closing keyword directly precedes
    it, so ``Closes #1 and #2`` closes #1 and merely mentions #2, as on GitHub.
    """
    text = COMMENT.sub(" ", CODE.sub(" ", body or ""))
    found: dict[tuple[str, int], Link] = {}
    for match in REFERENCE.finditer(text):
        repository = (match["url_repo"] or match["repo"] or REPOSITORY).lower()
        number = int(match["url_number"] or match["number"])
        key = (repository, number)
        closing = bool(match["keyword"]) or (key in found and found[key].closing)
        found[key] = Link(repository, number, closing)
    return list(found.values())


def local(link: Link) -> bool:
    return link.repository == REPOSITORY.lower()


def obligation(issue: dict[str, Any]) -> bool:
    """An App-owned obligation Issue (``pr_follow_ups.Registry``), not a source Issue."""
    return bool(FOLLOW_UP.match(issue.get("body") or "")) and issue["user"]["type"] == "Bot"


class Reader(Protocol):
    def get(self, path: str) -> Any: ...


def check(body: str | None, reader: Reader) -> tuple[list[str], list[str]]:
    """Errors that make the PR's Issue linkage wrong, and a note per linked Issue."""
    errors: list[str] = []
    notes: list[str] = []
    found = links(body)
    if not any(local(link) for link in found):
        errors.append(
            "No source Issue is linked. Write `Closes #N` for each Issue this PR completes, "
            "or `Refs #N` with the pending conditions when it does not."
        )
    for link in found:
        if not local(link):
            if link.closing:
                errors.append(
                    f"`{link.repository}#{link.number}` is in another repository; "
                    "only MatchForge Issues close from a MatchForge PR. Use `Refs`."
                )
            continue
        try:
            issue = reader.get(f"/issues/{link.number}")
        except Exception as error:  # noqa: BLE001 - reported as an actionable diagnosis
            errors.append(f"#{link.number} could not be read: {error}")
            continue
        if "pull_request" in issue:
            if link.closing:
                errors.append(f"#{link.number} is a pull request, not an Issue.")
            continue
        if link.closing and obligation(issue):
            errors.append(
                f"#{link.number} is an App-owned obligation; it closes only with its "
                "verified completion evidence. Use `Refs`."
            )
            continue
        if link.closing and issue["state"] == "closed":
            notes.append(f"#{link.number} is already closed.")
            continue
        effect = "closes on merge into main" if link.closing else "stays open after merge"
        notes.append(f"#{link.number} {effect}: {issue['title']}")
    return errors, notes


MERGED = """
query($owner: String!, $name: String!, $after: String, $size: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: MERGED, baseRefName: "main", first: $size, after: $after,
                 orderBy: {field: CREATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number body mergedAt
        mergeCommit { oid }
        closingIssuesReferences(first: 25) {
          nodes { number repository { nameWithOwner } }
        }
      }
    }
  }
}
"""


class Client(Protocol):
    def get(self, path: str) -> Any: ...
    def write(self, method: str, path: str, body: Any) -> Any: ...
    def request(self, method: str, path: str, body: Any = None) -> Any: ...
    def pages(self, path: str, **query: str) -> Any: ...


def merged_pulls(client: Client, limit: int) -> list[dict[str, Any]]:
    """The most recent ``limit`` PRs merged into main, in bounded GraphQL pages."""
    owner, name = REPOSITORY.split("/")
    pulls: list[dict[str, Any]] = []
    after = None
    while len(pulls) < limit:
        variables = {"owner": owner, "name": name, "after": after, "size": PAGE}
        result = client.request("POST", "/graphql", {"query": MERGED, "variables": variables})
        if result.get("errors"):
            raise RuntimeError(f"GitHub GraphQL error: {result['errors'][0].get('message')}")
        page = result["data"]["repository"]["pullRequests"]
        pulls.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    return pulls[:limit]


def plan(pulls: list[dict[str, Any]], open_issues: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """Classify every open Issue a merged PR links to. Pure: no GitHub calls."""
    closers: dict[int, dict[str, Any]] = {}
    mentions: dict[int, list[int]] = {}
    for pull in sorted(pulls, key=lambda row: row["mergedAt"]):
        if not pull.get("mergeCommit"):
            continue
        native = {
            node["number"]
            for node in pull["closingIssuesReferences"]["nodes"]
            if node["repository"]["nameWithOwner"].lower() == REPOSITORY.lower()
        }
        mentioned = {link.number for link in links(pull["body"]) if local(link)}
        for number in native | mentioned:
            if number not in open_issues:
                continue
            mentions.setdefault(number, []).append(pull["number"])
            if number in native:
                closers[number] = pull
    close, retained = [], []
    for number in sorted(mentions):
        issue = open_issues[number]
        entry = {"issue": number, "title": issue["title"], "prs": mentions[number]}
        closer = closers.get(number)
        if obligation(issue):
            reason = "App-owned obligation; closes only with verified completion evidence"
        elif closer is None:
            reason = "merged PRs only reference it (Refs/Tracks/mention); review scope"
        elif issue.get("state_reason") == "reopened":
            reason = "reopened after a close; owner decides"
        else:
            close.append(
                entry | {"pr": closer["number"], "merge_sha": closer["mergeCommit"]["oid"]}
            )
            continue
        retained.append(entry | {"reason": reason})
    return {"close": close, "retained": retained}


def apply(client: Client, closures: list[dict[str, Any]]) -> list[int]:
    """Close each planned Issue once, with one audit comment. Safe to rerun."""
    closed = []
    for entry in closures:
        number, pull = entry["issue"], entry["pr"]
        issue = client.get(f"/issues/{number}")
        if issue["state"] != "open" or issue.get("state_reason") == "reopened":
            continue
        marker = MARKER.format(pull=pull)
        comments = client.pages(f"/issues/{number}/comments")
        if not any((note.get("body") or "").startswith(marker) for note in comments):
            client.write(
                "POST",
                f"/issues/{number}/comments",
                {
                    "body": f"{marker}\nClosed by reconciliation (Issue #411): merged PR "
                    f"#{pull} links this Issue with a GitHub closing keyword and merged into "
                    f"`{DEFAULT_BRANCH}` as `{entry['merge_sha']}`, but GitHub's native close "
                    "did not happen. Reopen with a reason if scope remains."
                },
            )
        client.write("PATCH", f"/issues/{number}", {"state": "closed", "state_reason": "completed"})
        closed.append(number)
    return closed


def open_source_issues(client: Client) -> dict[int, dict[str, Any]]:
    return {
        issue["number"]: issue
        for issue in client.pages("/issues", state="open")
        if "pull_request" not in issue
    }


def github() -> Client:
    from scripts.pr_github import GitHub

    token = (
        os.environ.get("GH_TOKEN")
        or subprocess.run(
            ["gh", "auth", "token"], check=True, capture_output=True, text=True
        ).stdout.strip()
    )
    return GitHub(token)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="Diagnose a PR body's Issue links")
    source = check_parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--pr", type=int)
    source.add_argument("--body-file")
    sweep = commands.add_parser("reconcile", help="Close missed native closures; report the rest")
    sweep.add_argument("--limit", type=int, default=200, help="Most recent merged PRs to scan")
    sweep.add_argument("--apply", action="store_true", help="Close; default is a dry run")
    args = parser.parse_args(argv)
    client = github()
    if args.command == "check":
        if args.pr is not None:
            body = client.get(f"/pulls/{args.pr}")["body"]
        else:
            with open(args.body_file, encoding="utf-8") as handle:
                body = handle.read()
        errors, notes = check(body, client)
        for note in notes:
            print(note)
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1 if errors else 0
    report = plan(merged_pulls(client, args.limit), open_source_issues(client))
    if args.apply:
        report["closed"] = apply(client, report["close"])
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
