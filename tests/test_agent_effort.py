"""Dynamic reasoning effort: classification, escalation, de-escalation and fallbacks.

The policy is config/agent-effort-policy.json; the engine is scripts/agent_effort.py.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import agent_effort as ae

ROOT = Path(__file__).resolve().parents[1]
POLICY = ae.load_policy()


@pytest.fixture(autouse=True)
def isolated_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MATCHFORGE_EFFORT_LOG_DIR", str(tmp_path))
    return tmp_path


def events(log: Path) -> list[dict[str, Any]]:
    return ae.read_events(log / "events.jsonl")


def hook(payload: dict[str, Any]) -> dict[str, Any] | None:
    base = {"session_id": "s1", "cwd": str(ROOT), "effort": "medium"}
    return ae.handle_hook(POLICY, {**base, **payload})


def delegate(subagent: str, prompt: str, **extra: Any) -> dict[str, Any] | None:
    tool_input = {"subagent_type": subagent, "description": "task", "prompt": prompt, **extra}
    return hook(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Agent",
            "tool_use_id": "t1",
            "tool_input": tool_input,
        }
    )


def bash_failure(error: str, command: str = "make test") -> dict[str, Any] | None:
    return hook(
        {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "error": error,
        }
    )


@pytest.mark.parametrize(
    ("task", "level"),
    [
        ("Check the PR status and CI checks for the open PR", "low"),
        ("Monitor the deployment and read /readyz and the release ledger", "low"),
        ("Implement the new fixture loader and add a test for it", "medium"),
        ("Something unclear", "medium"),
        ("Debug the failing test in the parser and find the root cause", "high"),
        ("Review this PR diff for correctness", "high"),
        ("Reconcile ambiguous team identity across merge roots", "xhigh"),
        ("Decide the architecture for conflicting provider data", "xhigh"),
        ("Systemic failure: possible data corruption after the restore", "max"),
    ],
)
def test_classification_levels(task: str, level: str) -> None:
    assert ae.classify(POLICY, task)["level"] == level


def test_risk_floor_raises_on_paths_not_words() -> None:
    found = ae.classify(POLICY, "Implement a small change in scripts/identity/candidates.py")
    assert found["level"] == "xhigh"
    assert any("risk floor identity" in reason for reason in found["reasons"])


def test_monitoring_cap_does_not_hide_risk() -> None:
    found = ae.classify(
        POLICY, "Check the CI status, then investigate the data corruption it shows"
    )
    assert found["level"] == "max"


def test_routine_pr_check_delegates_at_low() -> None:
    out = delegate("mf-ops-monitor", "Check PR status for #700")
    assert out is not None
    assert out["hookSpecificOutput"]["updatedInput"]["effort"] == "low"
    assert out["hookSpecificOutput"]["updatedInput"]["prompt"] == "Check PR status for #700"


def test_standard_coding_uses_medium() -> None:
    out = delegate("general-purpose", "Implement the serializer and write tests")
    assert out is not None
    assert out["hookSpecificOutput"]["updatedInput"]["effort"] == "medium"


def test_identity_reconciliation_is_raised_over_low_request(isolated_log: Path) -> None:
    out = delegate(
        "general-purpose", "Merge these teams; see scripts/identity/merge_lineage.py", effort="low"
    )
    assert out is not None
    assert out["hookSpecificOutput"]["updatedInput"]["effort"] == "xhigh"
    record = events(isolated_log)[-1]
    assert (record["requested"], record["applied"]) == ("low", "xhigh")


def test_higher_request_is_respected() -> None:
    assert delegate("general-purpose", "Implement the loader", effort="xhigh") is None


def test_new_unregistered_agent_inherits_policy() -> None:
    out = delegate("some-future-agent", "Debug the regression in the release agent")
    assert out is not None
    assert out["hookSpecificOutput"]["updatedInput"]["effort"] == "high"


def test_repeated_validation_failure_escalates_then_applies_to_next_delegation(
    isolated_log: Path,
) -> None:
    assert bash_failure("FAILED tests/test_x.py::test_y - AssertionError: 3 != 4") is None
    out = bash_failure("FAILED tests/test_x.py::test_y - AssertionError: 5 != 4")
    assert out is not None and "escalated by 1" in out["hookSpecificOutput"]["additionalContext"]
    delegated = delegate("mf-implementer", "Fix the serializer")
    assert delegated is not None
    assert delegated["hookSpecificOutput"]["updatedInput"]["effort"] == "high"
    assert [
        e["escalated"] for e in events(isolated_log) if e["event"] == "substantive_failure"
    ] == [False, True]


def test_escalation_does_not_inflate_monitoring() -> None:
    bash_failure("AssertionError: boom")
    bash_failure("AssertionError: boom")
    out = delegate("mf-ops-monitor", "Check CI status for the PR")
    assert out is not None and out["hookSpecificOutput"]["updatedInput"]["effort"] == "low"


def test_role_is_not_raised_by_ordinary_keywords() -> None:
    out = delegate("mf-implementer", "Write tests for the review module")
    assert out is not None and out["hookSpecificOutput"]["updatedInput"]["effort"] == "medium"


def test_github_connectivity_failure_retries_without_escalation(isolated_log: Path) -> None:
    for _ in range(5):
        out = bash_failure("error connecting to api.github.com", command="gh pr view 700")
        assert (
            out is not None and "Do not escalate" in out["hookSpecificOutput"]["additionalContext"]
        )
    assert (
        delegate("mf-ops-monitor", "Check PR status")["hookSpecificOutput"][  # type: ignore[index]
            "updatedInput"
        ]["effort"]
        == "low"
    )
    assert all(not e["escalated"] for e in events(isolated_log) if e["event"] == "infra_failure")


def test_completed_investigation_deescalates(isolated_log: Path) -> None:
    bash_failure("AssertionError: boom")
    bash_failure("AssertionError: boom")
    transcript = isolated_log / "agent-a1.jsonl"
    transcript.write_text(
        '{"type":"assistant","timestamp":"2026-12-01T10:00:00Z","message":{"usage":'
        '{"input_tokens":10,"output_tokens":120}}}\n'
        '{"type":"assistant","timestamp":"2026-12-01T10:00:02Z","message":{"usage":'
        '{"input_tokens":5,"output_tokens":30}}}\n',
        encoding="utf-8",
    )
    transcript.with_suffix(".meta.json").write_text('{"effort":"high"}', encoding="utf-8")
    hook(
        {
            "hook_event_name": "SubagentStop",
            "agent_type": "mf-debugger",
            "agent_id": "a1",
            "effort": {"level": "high"},
            "agent_transcript_path": str(transcript),
        }
    )
    out = delegate("mf-implementer", "Apply the decided fix")
    assert out is not None and out["hookSpecificOutput"]["updatedInput"]["effort"] == "medium"
    done = [e for e in events(isolated_log) if e["event"] == "delegate_done"][0]
    assert (done["output_tokens"], done["duration_ms"], done["runtime_effort"]) == (
        150,
        2000,
        "high",
    )
    assert done["deescalated_from_bump"] == 1


def test_task_notifications_are_not_task_boundaries() -> None:
    bash_failure("AssertionError: boom")
    hook(
        {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "<task-notification>done</task-notification>",
        }
    )
    assert bash_failure("AssertionError: boom") is not None  # second identical failure escalates


def test_new_prompt_is_a_task_boundary() -> None:
    bash_failure("AssertionError: boom")
    bash_failure("AssertionError: boom")
    hook({"hook_event_name": "UserPromptSubmit", "prompt": "check the PR status"})
    assert ae.load_state(POLICY, ROOT, "s1")["bump"] == 0


@pytest.mark.parametrize(
    ("runtime", "model", "level", "expected"),
    [
        ("claude-code", "claude-opus-5-5", "max", "max"),
        ("claude-code", "claude-opus-4-6", "xhigh", "high"),
        ("claude-code", "claude-sonnet-4-6", "xhigh", "high"),
        ("claude-code", "claude-haiku-4-5", "high", None),
        ("claude-code", "claude-haiku-5-5", "xhigh", "xhigh"),
        ("claude-code", "inherit", "xhigh", "xhigh"),
        ("claude-code", None, "low", "low"),
        ("codex", "gpt-5.6-terra", "max", "xhigh"),
        ("codex", "gpt-unknown", "max", "high"),
    ],
)
def test_unsupported_levels_fall_back(
    runtime: str, model: str | None, level: str, expected: str | None
) -> None:
    assert ae.resolve(POLICY, runtime, model, level)[0] == expected


def test_effort_removed_for_model_without_effort() -> None:
    out = delegate("general-purpose", "Implement it", model="claude-haiku-4-5", effort="low")
    assert out is not None and "effort" not in out["hookSpecificOutput"]["updatedInput"]


def test_hook_never_blocks_on_bad_input() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/agent_effort.py", "hook"],
        input="not json",
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    assert result.returncode == 0 and result.stdout == ""


def test_codex_launch_sets_reasoning_effort() -> None:
    command, decision = ae.codex_command(
        POLICY, "Review this PR for correctness", "gpt-5.6-terra", None, True, []
    )
    assert command[:5] == ["codex", "exec", "-m", "gpt-5.6-terra", "-c"]
    assert command[5] == "model_reasoning_effort=high" and decision["applied"] == "high"


def test_retry_only_retries_infrastructure_failures() -> None:
    waits: list[float] = []
    flaky = [sys.executable, "-c", "import sys; sys.exit('503 Service Unavailable')"]
    assert ae.retry(POLICY, flaky, 3, 1, 2, sleep=waits.append) == 1
    assert waits == [1, 2]
    waits.clear()
    logic = [sys.executable, "-c", "import sys; sys.exit('AssertionError')"]
    assert ae.retry(POLICY, logic, 3, 1, 2, sleep=waits.append) == 1
    assert waits == []


def frontmatter(path: Path) -> dict[str, str]:
    block = path.read_text(encoding="utf-8").split("---")[1]
    return dict(re.findall(r"^(\w+):\s*(.+)$", block, re.MULTILINE))


def test_every_project_agent_is_registered_with_its_effort() -> None:
    files = {p.stem: frontmatter(p) for p in (ROOT / ".claude" / "agents").glob("*.md")}
    assert set(files) == set(POLICY["agents"])
    for name, meta in files.items():
        assert meta["effort"] == POLICY["agents"][name]["level"], name


def test_effort_skills_cover_every_level() -> None:
    for level in POLICY["levels"]:
        meta = frontmatter(ROOT / ".claude" / "skills" / f"effort-{level}" / "SKILL.md")
        assert meta["effort"] == level and meta["name"] == f"effort-{level}"


def test_hooks_are_registered_project_wide() -> None:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    hooks = settings["hooks"]
    assert any("Agent" in entry["matcher"] for entry in hooks["PreToolUse"])
    assert "PostToolUseFailure" in hooks and "UserPromptSubmit" in hooks
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in json.dumps(settings)  # it would override everything


def test_summary_reports_switching_and_tokens(isolated_log: Path) -> None:
    delegate("general-purpose", "see scripts/identity/x.py", effort="low")
    bash_failure("rate limit exceeded", command="gh api")
    summary = ae.summarise(events(isolated_log))
    assert summary["effort_changed_by_policy"] == 1
    assert summary["infra_failures_not_escalated"] == 1


def test_transcript_verification_reads_api_effort(tmp_path: Path) -> None:
    transcript = tmp_path / "agent.jsonl"
    transcript.write_text(
        '{"type":"api-request-blob","message":{"output_config":{"effort":"low"}}}\n'
        '{"type":"assistant","message":{"usage":{"output_tokens":7}}}\n',
        encoding="utf-8",
    )
    assert ae.transcript_efforts(transcript) == {
        "requests_by_effort": {"low": 1},
        "output_tokens": 7,
    }
