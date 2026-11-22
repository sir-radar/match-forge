"""Issue #411: source Issue -> PR -> merge into main -> closure lifecycle."""

from __future__ import annotations

from typing import Any

import pytest

from scripts import issue_closure
from scripts.issue_closure import Link, apply, check, links, merged_pulls, plan
from scripts.pr_follow_ups import Registry

OTHER = "someone/elsewhere"
SHA = "a" * 40
OBLIGATION_BODY = f"<!-- matchforge-follow-up:v1 {'b' * 64} -->\nSeverity **HIGH**"


def issue(number: int, **fields: Any) -> dict[str, Any]:
    return {
        "number": number,
        "title": f"Issue {number}",
        "state": "open",
        "state_reason": None,
        "body": "",
        "user": {"login": "sir-radar", "type": "User"},
    } | fields


def pull(
    number: int, body: str = "", closes: tuple[int, ...] = (), *, merged: str = "2026-11-20"
) -> dict[str, Any]:
    nodes = [
        {"number": n, "repository": {"nameWithOwner": "sir-radar/match-forge"}} for n in closes
    ]
    return {
        "number": number,
        "body": body,
        "mergedAt": merged,
        "mergeCommit": {"oid": SHA},
        "closingIssuesReferences": {"nodes": nodes},
    }


class FakeGitHub:
    """Enough of ``scripts.pr_github.GitHub`` to record every call."""

    def __init__(self, issues: dict[int, dict[str, Any]], pages: tuple[dict[str, Any], ...] = ()):
        self.issues = issues
        self.comments: dict[int, list[dict[str, Any]]] = {}
        self.graphql = list(pages)
        self.calls: list[tuple[str, str]] = []
        self.fail_patch = False

    def get(self, path: str) -> Any:
        self.calls.append(("GET", path))
        number = int(path.rsplit("/", 1)[1])
        if number not in self.issues:
            raise RuntimeError("GitHub GET returned 404")
        return self.issues[number]

    def pages(self, path: str, **query: str) -> Any:
        self.calls.append(("PAGES", path))
        if path == "/issues":
            return [row for row in self.issues.values() if row["state"] == query["state"]]
        return list(self.comments.get(int(path.split("/")[2]), []))

    def write(self, method: str, path: str, body: Any) -> Any:
        self.calls.append((method, path))
        number = int(path.split("/")[2])
        if method == "POST":
            note = {"body": body["body"], "user": {"login": "sir-radar", "type": "User"}}
            self.comments.setdefault(number, []).append(note)
            return note
        if self.fail_patch:
            raise RuntimeError("GitHub PATCH returned 502")
        self.issues[number].update(state=body["state"], state_reason=body["state_reason"])
        return self.issues[number]

    def request(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path))
        return self.graphql.pop(0)

    def writes(self) -> list[tuple[str, str]]:
        return [call for call in self.calls if call[0] in {"POST", "PATCH"}]


# --- Parsing: only GitHub closing keywords close, as on GitHub itself.


@pytest.mark.parametrize(
    "body",
    [
        "Closes #7",
        "fixes #7",
        "Resolved: #7",
        "FIX #7",
        "Closes sir-radar/match-forge#7",
        "Closes https://github.com/sir-radar/match-forge/issues/7",
    ],
)
def test_closing_keywords(body: str) -> None:
    assert links(body) == [Link("sir-radar/match-forge", 7, True)]


@pytest.mark.parametrize("body", ["Refs #7", "Tracks #7", "Part of #7", "(#7)", "see #7"])
def test_references_do_not_close(body: str) -> None:
    assert links(body) == [Link("sir-radar/match-forge", 7, False)]


def test_one_pr_closes_several_issues_but_not_a_bare_list() -> None:
    found = links("Closes #1, closes #2 and #3. Tracks #390 and #391.")
    assert [(link.number, link.closing) for link in found] == [
        (1, True),
        (2, True),
        (3, False),
        (390, False),
        (391, False),
    ]


def test_code_spans_still_close_and_cross_repository_links_are_kept() -> None:
    # GitHub linked #446 as closing from an inline code span in PR #467.
    body = "`Closes #1`\nCloses someone/elsewhere#4"
    assert links(body) == [Link("sir-radar/match-forge", 1, True), Link(OTHER, 4, True)]


def test_a_later_reference_does_not_downgrade_a_closing_one() -> None:
    assert links("Closes #5. Background in #5.") == [Link("sir-radar/match-forge", 5, True)]


# --- check: diagnose linkage at PR creation, never invent it.


def test_check_reports_effect_per_issue() -> None:
    github = FakeGitHub({1: issue(1), 2: issue(2)})
    errors, notes = check("Closes #1\nRefs #2", github)
    assert errors == []
    assert notes == [
        "#1 closes on merge into main: Issue 1",
        "#2 stays open after merge: Issue 2",
    ]


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("No link at all", "No source Issue is linked"),
        ("Closes someone/elsewhere#4", "another repository"),
        ("Closes #9", "pull request"),
        ("Closes #8", "App-owned obligation"),
        ("Closes #404", "could not be read"),
    ],
)
def test_check_rejects_wrong_linkage(body: str, fragment: str) -> None:
    github = FakeGitHub(
        {
            9: issue(9, pull_request={}),
            8: issue(8, body=OBLIGATION_BODY, user={"login": "app[bot]", "type": "Bot"}),
        }
    )
    errors, _ = check(body, github)
    assert any(fragment in error for error in errors), errors


@pytest.mark.parametrize("body", ["Closes #1", "Refs #1"])
def test_check_notes_an_already_closed_issue(body: str) -> None:
    errors, notes = check(body, FakeGitHub({1: issue(1, state="closed")}))
    assert errors == [] and notes == ["#1 is already closed."]


# --- plan + apply: merged-main provenance, exactly once, never reopen.


def lifecycle() -> tuple[FakeGitHub, list[dict[str, Any]]]:
    issues = {
        1: issue(1),  # delayed native close: GitHub links it, still open
        2: issue(2),  # partial: only Refs
        3: issue(3, body=OBLIGATION_BODY, user={"login": "app[bot]", "type": "Bot"}),
        4: issue(4, state_reason="reopened"),  # owner reopened after a close
        5: issue(5),  # two PRs: the first refs it, the second completes it
        6: issue(6, state="closed", state_reason="completed"),  # native close worked
    }
    pulls = [
        pull(10, "Closes #1\nRefs #2", closes=(1,)),
        pull(11, "Closes #3", closes=(3,)),
        pull(12, "Fixes #4", closes=(4,)),
        pull(13, "Refs #5", merged="2026-11-19"),
        pull(14, "Closes #5 and #6", closes=(5,)),
        {**pull(15, "Closes #2", closes=(2,)), "mergeCommit": None},  # closed without merge
    ]
    return FakeGitHub(issues), pulls


def test_plan_classifies_every_linked_open_issue() -> None:
    github, pulls = lifecycle()
    report = plan(pulls, issue_closure.open_source_issues(github))
    assert [(row["issue"], row["pr"]) for row in report["close"]] == [(1, 10), (5, 14)]
    reasons = {row["issue"]: row["reason"] for row in report["retained"]}
    assert set(reasons) == {2, 3, 4}
    assert "only reference" in reasons[2]
    assert "App-owned obligation" in reasons[3]
    assert "reopened" in reasons[4]
    five = next(row for row in report["close"] if row["issue"] == 5)
    assert five["prs"] == [13, 14] and five["merge_sha"] == SHA


def test_apply_closes_once_with_one_audit_comment_and_is_rerunnable() -> None:
    github, pulls = lifecycle()
    report = plan(pulls, issue_closure.open_source_issues(github))
    assert apply(github, report["close"]) == [1, 5]
    assert github.issues[1]["state"] == "closed"
    assert github.issues[1]["state_reason"] == "completed"
    assert len(github.comments[1]) == 1 and "#10" in github.comments[1][0]["body"]
    assert all(github.issues[n]["state"] == "open" for n in (2, 3, 4))

    before = len(github.writes())
    assert apply(github, report["close"]) == []  # a restarted run with a stale plan
    rerun = plan(pulls, issue_closure.open_source_issues(github))
    assert rerun["close"] == [] and apply(github, rerun["close"]) == []
    assert len(github.writes()) == before


def test_retry_after_failed_close_does_not_duplicate_the_comment() -> None:
    github, pulls = lifecycle()
    closures = plan(pulls, issue_closure.open_source_issues(github))["close"][:1]
    github.fail_patch = True
    with pytest.raises(RuntimeError):
        apply(github, closures)
    github.fail_patch = False
    assert apply(github, closures) == [1]
    assert len(github.comments[1]) == 1


def test_apply_skips_an_issue_reopened_between_plan_and_apply() -> None:
    github, pulls = lifecycle()
    closures = plan(pulls, issue_closure.open_source_issues(github))["close"]
    github.issues[1]["state_reason"] = "reopened"
    assert apply(github, closures) == [5]
    assert github.issues[1]["state"] == "open"


def test_cross_repository_closing_reference_is_ignored() -> None:
    other = pull(20, "Closes someone/elsewhere#1")
    other["closingIssuesReferences"]["nodes"] = [
        {"number": 1, "repository": {"nameWithOwner": OTHER}}
    ]
    assert plan([other], {1: issue(1)}) == {"close": [], "retained": []}


def test_changed_body_follows_githubs_current_links() -> None:
    # GitHub recomputes closingIssuesReferences from the current body; a merged
    # PR whose Closes was edited to Refs is a reference, not a closure.
    edited = pull(21, "Refs #1")
    assert plan([edited], {1: issue(1)})["close"] == []


def test_merged_pulls_scans_main_only_in_bounded_pages() -> None:
    page = {"pageInfo": {"hasNextPage": True, "endCursor": "c1"}, "nodes": [pull(1), pull(2)]}
    last = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [pull(3)]}
    github = FakeGitHub(
        {}, tuple({"data": {"repository": {"pullRequests": p}}} for p in (page, last))
    )
    assert [row["number"] for row in merged_pulls(github, 3)] == [1, 2, 3]
    assert 'baseRefName: "main"' in issue_closure.MERGED
    assert "states: MERGED" in issue_closure.MERGED
    assert github.calls == [("POST", "/graphql"), ("POST", "/graphql")]


def test_merged_pulls_stops_at_the_limit() -> None:
    page = {"pageInfo": {"hasNextPage": True, "endCursor": "c1"}, "nodes": [pull(1), pull(2)]}
    github = FakeGitHub({}, ({"data": {"repository": {"pullRequests": page}}},))
    assert len(merged_pulls(github, 2)) == 2 and len(github.calls) == 1


# --- The follow-up Registry never sees, closes or reopens a source Issue.


def test_registry_ignores_source_issues() -> None:
    bot = "matchforge[bot]"
    source = issue(1, state="closed", state_reason="completed", body="Closes nothing")
    forged = issue(2, body=OBLIGATION_BODY)  # marker, but written by a person
    owned = issue(3, body=OBLIGATION_BODY, user={"login": bot, "type": "Bot"})

    class Read:
        def pages(self, path: str, **query: str) -> list[dict[str, Any]]:
            return [source, forged, owned] if path == "/issues" else []

    class Write:
        def write(self, *args: Any) -> Any:
            raise AssertionError(f"unexpected write {args}")

    registry = Registry(Read(), Write(), bot, approvals=None)  # type: ignore[arg-type]
    assert [row["number"] for row in registry.issues().values()] == [3]
