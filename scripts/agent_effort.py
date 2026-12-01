"""Dynamic reasoning-effort routing for MatchForge agents.

One engine reads the single policy in ``config/agent-effort-policy.json`` and applies
it to every agent runtime the repository uses:

- Claude Code: ``hook`` runs from ``.claude/settings.json``. Before each delegated
  subagent (Agent tool) it sets the invocation's ``effort`` from the caller's request,
  the subagent's role, risk floors and the session's failure history. After tool
  failures it separates infrastructure failures (retry with backoff, never escalate)
  from substantive ones (escalate after repeats), and a new prompt or a successful
  delegation resets the escalation (de-escalation at task boundaries).
- Codex: ``codex`` classifies a task and launches ``codex`` with
  ``-c model_reasoning_effort=<level>``.
- ``retry`` reruns a command with backoff only when its failure is infrastructural.
- ``report`` summarises the event log; ``verify`` reads Claude Code transcripts and
  reports the effort actually sent to the API, so switching is shown, not assumed.

Standard library only and Python 3.10 compatible: hooks run under the system
``python3`` before project dependencies are installed, and must start fast.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "config" / "agent-effort-policy.json"
AGENT_TOOLS = ("Agent", "Task")
PATH_TOKEN = re.compile(r"[\w./-]+\.(?:py|rs|go|sql|json|ts|tsx|md|toml|yaml|yml)|[\w-]+/[\w./-]+")
VOLATILE = re.compile(r"0x[0-9a-f]+|\b\d+(\.\d+)?\b|/[\w./-]+|'[^']*'|\"[^\"]*\"")

Json = dict[str, Any]


def load_policy(path: Path = POLICY_PATH) -> Json:
    policy: Json = json.loads(path.read_text(encoding="utf-8"))
    return policy


def rank(policy: Json, level: str) -> int:
    levels: list[str] = policy["levels"]
    return levels.index(level)


def higher(policy: Json, *levels: str | None) -> str:
    present = [level for level in levels if level]
    return (
        max(present, key=lambda level: rank(policy, level)) if present else policy["default_level"]
    )


def step(policy: Json, level: str, by: int) -> str:
    levels: list[str] = policy["levels"]
    ceiling = rank(policy, policy["escalation"]["ceiling"])
    return levels[max(0, min(rank(policy, level) + by, ceiling))]


# --- classification -------------------------------------------------------------------


def classify(policy: Json, text: str) -> Json:
    """Classify a task description by risk domain, not by the first keyword found.

    Every class's signals are counted; the highest-risk class with evidence wins, risk
    floors from referenced paths can only raise it, and the monitoring cap applies only
    when no class above routine operations has any evidence.
    """
    lowered = text.lower()
    classes: Json = policy["classes"]
    matched = {
        name: [signal for signal in spec["signals"] if signal in lowered]
        for name, spec in classes.items()
    }
    evidence = {name: hits for name, hits in matched.items() if hits}
    reasons: list[str] = []
    if evidence:
        name = max(
            evidence, key=lambda cls: (rank(policy, classes[cls]["level"]), len(evidence[cls]))
        )
        reasons.append(f"{name}: {', '.join(evidence[name][:3])}")
    else:
        name = next(
            cls for cls, spec in classes.items() if spec["level"] == policy["default_level"]
        )
        reasons.append("no evidence; default")
    level: str = classes[name]["level"]
    for floor in policy["risk_floors"]:
        paths = [
            token for token in PATH_TOKEN.findall(text) if any(p in token for p in floor["paths"])
        ]
        if paths and rank(policy, floor["level"]) > rank(policy, level):
            level = floor["level"]
            reasons.append(f"risk floor {floor['name']}: {paths[0]}")
    floored = classes[name].get("floor") or any(r.startswith("risk floor") for r in reasons)
    return {
        "class": name,
        "level": level,
        "reasons": reasons,
        "floor": level if floored else None,
        "capped": bool(classes[name].get("cap")) and len(evidence) == 1,
    }


def resolve(
    policy: Json, runtime: str, model: str | None, level: str
) -> tuple[str | None, str | None]:
    """Map a requested level to one the model supports. Returns (level, fallback note).

    ``None`` means the model takes no effort parameter, so none is sent.
    """
    spec: Json = policy["runtimes"][runtime]
    supported: list[str] | None = None
    if model and model.lower() not in ("inherit", "opus", "sonnet", "haiku", "fable"):
        lowered = model.lower()
        for key, levels in spec["models"].items():
            if key in lowered:
                supported = levels
                break
    if supported is None:
        known = model and model.lower().startswith(("claude-", "gpt-"))
        supported = [] if known and runtime == "claude-code" else spec["unknown_model"]
    if not supported:
        return None, f"{model} does not accept an effort level; omitted"
    if level in supported:
        return level, None
    below = [s for s in supported if rank(policy, s) <= rank(policy, level)]
    chosen = below[-1] if below else supported[0]
    return chosen, f"{level} unsupported by {model or 'unknown model'}; using {chosen}"


# --- failures -------------------------------------------------------------------------


def is_infrastructure_failure(policy: Json, text: str) -> bool:
    lowered = text.lower()
    return any(pattern in lowered for pattern in policy["infrastructure_failure_patterns"])


def failure_signature(tool: str, command: str, error: str) -> str:
    head = " ".join(command.split()[:3])
    lines = [line for line in error.strip().splitlines() if line.strip()]
    tail = VOLATILE.sub("#", lines[-1].lower())[:160] if lines else ""
    return hashlib.sha256(f"{tool}|{head}|{tail}".encode()).hexdigest()[:16]


# --- state and log --------------------------------------------------------------------


def main_checkout(start: Path) -> Path:
    """The primary checkout, so events from every worktree land in one log."""
    git = start / ".git"
    if git.is_file():
        match = re.match(r"gitdir:\s*(.+)", git.read_text(encoding="utf-8").strip())
        if match:
            common = Path(match.group(1)).resolve()
            while common.name != ".git" and common != common.parent:
                common = common.parent
            if common.name == ".git":
                return common.parent
    return start


def log_dir(policy: Json, cwd: Path) -> Path:
    override = os.environ.get("MATCHFORGE_EFFORT_LOG_DIR")
    return Path(override) if override else main_checkout(cwd) / policy["log"]["dir"]


def write_event(policy: Json, cwd: Path, event: Json) -> None:
    directory = log_dir(policy, cwd)
    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)  # noqa: UP017 - hooks run on the system Python 3.10
    event = {"ts": now.isoformat(timespec="seconds"), **event}
    with (directory / policy["log"]["file"]).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, sort_keys=True) + "\n")


def state_path(policy: Json, cwd: Path, session: str) -> Path:
    safe = re.sub(r"[^\w-]", "_", session or "unknown")[:80]
    return log_dir(policy, cwd) / "state" / f"{safe}.json"


def load_state(policy: Json, cwd: Path, session: str) -> Json:
    path = state_path(policy, cwd, session)
    try:
        state: Json = json.loads(path.read_text(encoding="utf-8"))
        return state
    except (OSError, ValueError):
        return {"bump": 0, "failures": {}, "total": 0}


def save_state(policy: Json, cwd: Path, session: str, state: Json) -> None:
    path = state_path(policy, cwd, session)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")


def transcript_model(transcript: str | None) -> str | None:
    """The model of the latest assistant turn, read from the transcript's tail."""
    if not transcript:
        return None
    try:
        with open(transcript, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 262144))
            tail = handle.read().decode("utf-8", "replace")
    except OSError:
        return None
    models = re.findall(r'"model":"(claude-[\w.-]+)"', tail)
    return models[-1] if models else None


# --- Claude Code hooks ----------------------------------------------------------------


def decide_agent_effort(
    policy: Json, tool_input: Json, state: Json, parent_model: str | None
) -> Json:
    subagent = str(tool_input.get("subagent_type") or "general-purpose")
    requested = tool_input.get("effort")
    model = tool_input.get("model")
    text = f"{tool_input.get('description', '')}\n{tool_input.get('prompt', '')}"
    found = classify(policy, text)
    role = policy["agents"].get(subagent, {}).get("level") or policy["builtin_agents"].get(subagent)
    floor = found["floor"]
    if requested in policy["levels"]:
        base, source = higher(policy, requested, floor), "requested"
    elif role:  # the caller chose a role; only risk floors override that judgment
        base, source = higher(policy, role, floor), "role"
    else:
        base, source = found["level"], "classified"
    # Escalation targets the stuck work, not status checks run alongside it.
    monitoring = base == policy["levels"][0] and not floor
    bump = 0 if monitoring else int(state.get("bump", 0))
    target = step(policy, base, bump) if bump else base
    if subagent == "fork":
        model_for_resolve = parent_model
    else:
        model_for_resolve = str(model) if model else parent_model
    applied, fallback = resolve(policy, "claude-code", model_for_resolve, target)
    return {
        "subagent": subagent,
        "requested": requested,
        "classification": found,
        "base": base,
        "source": source,
        "bump": bump,
        "target": target,
        "applied": applied,
        "fallback": fallback,
        "model": model_for_resolve,
    }


def effort_level(value: Any) -> str | None:
    """The hook payload's `effort` is `{"level": ...}`; older builds sent a string."""
    if isinstance(value, dict):
        value = value.get("level")
    return str(value) if value else None


def agent_usage(transcript: Path) -> Json:
    """Tokens, wall time and runtime effort of a finished subagent, from its own files."""
    usage: Json = {"output_tokens": 0, "input_tokens": 0, "requests": 0}
    stamps: list[str] = []
    try:
        lines = transcript.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return usage
    for line in lines:
        stamp = re.search(r'"timestamp":"([^"]+)"', line)
        if stamp:
            stamps.append(stamp.group(1))
        if '"type":"assistant"' in line and '"usage":' in line:
            usage["requests"] += 1
            for key in ("output_tokens", "input_tokens", "cache_creation_input_tokens"):
                found = re.search(rf'"{key}":(\d+)', line)
                if found:
                    bucket = "input_tokens" if key != "output_tokens" else key
                    usage[bucket] += int(found.group(1))
    if len(stamps) >= 2:
        try:
            start, end = (
                datetime.fromisoformat(s.replace("Z", "+00:00")) for s in (stamps[0], stamps[-1])
            )
            usage["duration_ms"] = round((end - start).total_seconds() * 1000)
        except ValueError:
            pass
    meta = transcript.with_suffix(".meta.json")
    try:
        usage["runtime_effort"] = json.loads(meta.read_text(encoding="utf-8")).get("effort")
    except (OSError, ValueError):
        usage["runtime_effort"] = None
    return usage


def hook_output(event: str, **fields: Any) -> Json:
    return {"hookSpecificOutput": {"hookEventName": event, **fields}}


class Hook:
    """One hook invocation: the payload plus the session's escalation state."""

    def __init__(self, policy: Json, payload: Json) -> None:
        self.policy = policy
        self.payload = payload
        self.event = str(payload.get("hook_event_name", ""))
        self.cwd = Path(str(payload.get("cwd") or ROOT))
        self.session = str(payload.get("session_id", "unknown"))
        self.agent = str(payload.get("agent_type") or "main")
        self.tool = str(payload.get("tool_name", ""))
        self.tool_input: Json = payload.get("tool_input") or {}
        self.state = load_state(policy, self.cwd, self.session)

    def log(self, event: str, **fields: Any) -> None:
        record = {"event": event, "session": self.session, "agent": self.agent, **fields}
        write_event(self.policy, self.cwd, record)

    def save(self) -> None:
        save_state(self.policy, self.cwd, self.session, self.state)

    def reset(self) -> int:
        """Clear escalation at a task boundary; returns the level bump that was cleared."""
        previous = int(self.state.get("bump", 0))
        self.state.update({"bump": 0, "failures": {}, "total": 0})
        self.save()
        return previous


def on_delegate(hook: Hook) -> Json | None:
    model = transcript_model(hook.payload.get("transcript_path"))
    decision = decide_agent_effort(hook.policy, hook.tool_input, hook.state, model)
    hook.log("delegate", parent_effort=effort_level(hook.payload.get("effort")), **decision)
    current = hook.tool_input.get("effort")
    if decision["applied"] == current:
        return None
    updated = {k: v for k, v in hook.tool_input.items() if k != "effort"}
    if decision["applied"] is not None:
        updated["effort"] = decision["applied"]
    return hook_output("PreToolUse", updatedInput=updated)


def on_skill(hook: Hook) -> Json | None:
    level = str(hook.tool_input.get("skill", "")).removeprefix("effort-")
    if level in hook.policy["levels"]:
        hook.log(
            "session_switch",
            previous=effort_level(hook.payload.get("effort")),
            new=level,
            reason=str(hook.tool_input.get("args", ""))[:200],
        )
    return None


def on_subagent_stop(hook: Hook) -> Json | None:
    transcript = hook.payload.get("agent_transcript_path")
    usage = agent_usage(Path(str(transcript))) if transcript else {}
    previous = hook.reset()
    hook.agent = "main"
    hook.log(
        "delegate_done",
        subagent=hook.payload.get("agent_type"),
        agent_id=hook.payload.get("agent_id"),
        effort=effort_level(hook.payload.get("effort")) or usage.get("runtime_effort"),
        deescalated_from_bump=previous or None,
        **usage,
    )
    return None


def on_command_failure(hook: Hook) -> Json | None:
    response = hook.payload.get("tool_response")
    error = str(hook.payload.get("error") or "")
    if isinstance(response, dict):
        error = error or f"{response.get('stderr', '')}\n{response.get('stdout', '')}"
    command = str(hook.tool_input.get("command", ""))
    return record_failure(hook, command, error)


def on_prompt(hook: Hook) -> Json | None:
    prompt = str(hook.payload.get("prompt", ""))
    if prompt.lstrip().startswith("<"):  # task notifications and other harness events
        return None
    previous = hook.reset()
    found = classify(hook.policy, prompt)
    hook.log("task_boundary", classification=found, deescalated_from_bump=previous or None)
    if found["level"] == hook.policy["default_level"]:
        return None
    note = (
        f"Effort policy: this request classifies as {found['class']} ({found['level']}); "
        f"{'; '.join(found['reasons'])}. Delegate with the matching mf-* subagent or effort; "
        "lower effort keeps every quality gate."
    )
    return hook_output("UserPromptSubmit", additionalContext=note)


def on_session_start(hook: Hook) -> Json | None:
    hook.log("session_start", source=hook.payload.get("source"), model=hook.payload.get("model"))
    return None


def handle_hook(policy: Json, payload: Json) -> Json | None:
    hook = Hook(policy, payload)
    if hook.event == "PreToolUse":
        if hook.tool in AGENT_TOOLS:
            return on_delegate(hook)
        return on_skill(hook) if hook.tool == "Skill" else None
    if hook.event == "PostToolUseFailure" and hook.tool == "Bash":
        return on_command_failure(hook)
    handlers = {
        "SubagentStop": on_subagent_stop,
        "UserPromptSubmit": on_prompt,
        "SessionStart": on_session_start,
    }
    handler = handlers.get(hook.event)
    return handler(hook) if handler else None


INFRA_NOTE = (
    "Effort policy: infrastructure failure (network, GitHub, rate limit or pending external "
    "process). Do not escalate reasoning. Retry deterministically with backoff: "
    "`python3 scripts/agent_effort.py retry -- <command>`, or wait for the harness or CI "
    "notification instead of polling."
)
ESCALATION_NOTE = (
    "Effort policy: escalated by {bump} level(s) after {kind} substantive failure. Stop "
    "retrying the same approach. Delegated subagents now run at the raised effort "
    "automatically; hand the investigation to mf-debugger (or mf-architect / "
    "mf-identity-reconciler for design or identity risk), or switch this turn's effort with "
    "the effort-<level> skills."
)


def record_failure(hook: Hook, command: str, error: str) -> Json | None:
    policy, state = hook.policy, hook.state
    if is_infrastructure_failure(policy, error):
        hook.log("infra_failure", command=command[:120], escalated=False)
        return hook_output(hook.event, additionalContext=INFRA_NOTE)
    signature = failure_signature(hook.tool, command, error)
    failures: Json = state.setdefault("failures", {})
    failures[signature] = int(failures.get(signature, 0)) + 1
    state["total"] = int(state.get("total", 0)) + 1
    rules = policy["escalation"]
    repeat = failures[signature] >= rules["same_failure_threshold"]
    many = state["total"] >= rules["any_failure_threshold"]
    previous = int(state.get("bump", 0))
    if repeat or many:
        state["bump"] = previous + rules["step"]
        failures[signature] = 0
        state["total"] = 0
    hook.save()
    escalated = state["bump"] > previous
    hook.log(
        "substantive_failure",
        signature=signature,
        command=command[:120],
        escalated=escalated,
        bump=state["bump"],
        reason="same failure repeated" if repeat else ("many failures" if many else None),
    )
    if not escalated:
        return None
    kind = "a repeated identical" if repeat else "repeated"
    note = ESCALATION_NOTE.format(bump=state["bump"], kind=kind)
    return hook_output(hook.event, additionalContext=note)


# --- Codex launcher -------------------------------------------------------------------


def codex_command(
    policy: Json, task: str, model: str, effort: str | None, exec_mode: bool, extra: list[str]
) -> tuple[list[str], Json]:
    found = classify(policy, task)
    target: str = effort if effort and effort in policy["levels"] else str(found["level"])
    target = higher(policy, target, found["floor"])
    applied, fallback = resolve(policy, "codex", model, target)
    command = ["codex"] + (["exec"] if exec_mode else []) + ["-m", model]
    if applied:
        command += ["-c", f"model_reasoning_effort={applied}"]
    command += extra + ([task] if task else [])
    return command, {
        "classification": found,
        "requested": effort,
        "target": target,
        "applied": applied,
        "fallback": fallback,
        "model": model,
    }


# --- retry ----------------------------------------------------------------------------


def retry(
    policy: Json,
    command: list[str],
    attempts: int,
    base: float,
    ceiling: float,
    sleep: Any = time.sleep,
) -> int:
    code = 1
    for attempt in range(1, attempts + 1):
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        code = result.returncode
        if code == 0 or not is_infrastructure_failure(policy, result.stderr + result.stdout):
            return code
        if attempt < attempts:
            delay = min(ceiling, base * 2 ** (attempt - 1))
            sys.stderr.write(
                f"agent_effort retry: infrastructure failure, attempt {attempt}/{attempts}; "
                f"waiting {delay:.0f}s\n"
            )
            sleep(delay)
    return code


# --- report and verify ----------------------------------------------------------------


def read_events(path: Path) -> list[Json]:
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def summarise(events: list[Json]) -> Json:
    delegations = [e for e in events if e.get("event") == "delegate"]
    done = [e for e in events if e.get("event") == "delegate_done"]
    tokens: dict[str, list[int]] = defaultdict(list)
    durations: dict[str, list[int]] = defaultdict(list)
    for e in done:
        key = str(e.get("effort") or "unset")
        if isinstance(e.get("output_tokens"), int):
            tokens[key].append(e["output_tokens"])
        if isinstance(e.get("duration_ms"), int):
            durations[key].append(e["duration_ms"])
    return {
        "delegations_by_applied_effort": dict(Counter(str(e.get("applied")) for e in delegations)),
        "effort_changed_by_policy": sum(
            1 for e in delegations if e.get("applied") != e.get("requested")
        ),
        "fallbacks": sum(1 for e in delegations if e.get("fallback")),
        "escalations": sum(1 for e in events if e.get("escalated")),
        "infra_failures_not_escalated": sum(1 for e in events if e.get("event") == "infra_failure"),
        "substantive_failures": sum(1 for e in events if e.get("event") == "substantive_failure"),
        "deescalations": sum(1 for e in events if e.get("deescalated_from_bump")),
        "completed_delegations": len(done),
        "mean_output_tokens_by_effort": {k: round(sum(v) / len(v)) for k, v in tokens.items()},
        "mean_duration_ms_by_effort": {k: round(sum(v) / len(v)) for k, v in durations.items()},
    }


def transcript_efforts(path: Path) -> Json:
    """Effort and output tokens actually sent/used per API request in one transcript."""
    efforts: Counter[str] = Counter()
    output_tokens = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if '"api-request-blob"' in line:
            match = re.search(r'"output_config":\{[^{}]*"effort":"(\w+)"', line)
            efforts[match.group(1) if match else "none"] += 1
        elif '"output_tokens":' in line and '"type":"assistant"' in line:
            found = re.search(r'"output_tokens":(\d+)', line)
            output_tokens += int(found.group(1)) if found else 0
    return {"requests_by_effort": dict(efforts), "output_tokens": output_tokens}


def verify(session_dir: Path) -> Json:
    report: Json = {}
    for transcript in sorted(session_dir.glob("*.jsonl")):
        report[transcript.stem] = transcript_efforts(transcript)
    return report


# --- CLI ------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dynamic reasoning-effort routing for MatchForge agents."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("hook", help="Claude Code hook entry point (JSON on stdin)")
    classify_p = sub.add_parser("classify", help="classify a task and resolve its effort")
    classify_p.add_argument("task")
    classify_p.add_argument("--runtime", choices=("claude-code", "codex"), default="claude-code")
    classify_p.add_argument("--model")
    codex_p = sub.add_parser("codex", help="launch Codex at the task's effort")
    codex_p.add_argument("--task", default="")
    codex_p.add_argument("--model", default="gpt-5.6-terra")
    codex_p.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"))
    codex_p.add_argument("--exec", action="store_true", dest="exec_mode")
    codex_p.add_argument("--dry-run", action="store_true")
    codex_p.add_argument("extra", nargs=argparse.REMAINDER)
    retry_p = sub.add_parser(
        "retry", help="rerun a command with backoff on infrastructure failures only"
    )
    retry_p.add_argument("--attempts", type=int)
    retry_p.add_argument("cmd", nargs=argparse.REMAINDER)
    sub.add_parser("report", help="summarise the effort event log")
    verify_p = sub.add_parser("verify", help="effort actually sent to the API, per transcript")
    verify_p.add_argument("session_dir", type=Path)
    args = parser.parse_args(argv)
    policy = load_policy()

    if args.command == "hook":
        try:
            output = handle_hook(policy, json.load(sys.stdin))
        except Exception as error:  # a policy fault must never block the agent's tool call
            sys.stderr.write(f"agent_effort hook skipped: {error}\n")
            return 0
        if output:
            print(json.dumps(output))
        return 0
    if args.command == "classify":
        found = classify(policy, args.task)
        applied, fallback = resolve(policy, args.runtime, args.model, found["level"])
        print(json.dumps({**found, "applied": applied, "fallback": fallback}, indent=2))
        return 0
    if args.command == "codex":
        extra = args.extra[1:] if args.extra[:1] == ["--"] else args.extra
        command, decision = codex_command(
            policy, args.task, args.model, args.effort, args.exec_mode, extra
        )
        write_event(
            policy,
            Path.cwd(),
            {"event": "codex_launch", "agent": "codex", "dry_run": args.dry_run, **decision},
        )
        if args.dry_run:
            print(json.dumps({"command": command, **decision}, indent=2))
            return 0
        os.execvp(command[0], command)
    if args.command == "retry":
        cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
        if not cmd:
            parser.error("retry needs a command after --")
        spec = policy["infrastructure_retry"]
        return retry(
            policy,
            cmd,
            args.attempts or spec["attempts"],
            spec["base_seconds"],
            spec["max_seconds"],
        )
    if args.command == "report":
        path = log_dir(policy, Path.cwd()) / policy["log"]["file"]
        print(json.dumps(summarise(read_events(path)), indent=2, sort_keys=True))
        return 0
    print(json.dumps(verify(args.session_dir), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
