"""Owner-controlled GitHub-hosted CI switch (Issue #393): status, off, on, verify.

`off` keeps local verification on and removes only GitHub-hosted CI gating and
billable job eligibility for a bounded, approved window. `on` and the launchd
expiry job restore the exact snapshot. See docs/ci.md.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import fcntl
import json
import logging
import os
import plistlib
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.pr_assessment import GATE, REPOSITORY, clock
from scripts.pr_ci_window import (
    ISSUE_393,
    ISSUE_393_UNTIL,
    MAX_WINDOW,
    NONBLOCKING_DEADLINE,
    Nonblocking,
    Window,
    github_time,
    owner_key,
    private_directory,
    read_nonblocking,
    read_window,
    revoked,
    signature_digest,
    utcnow,
)
from scripts.pr_controller import ACTIONS_APP, DETERMINISTIC
from scripts.pr_delivery import github, save
from scripts.pr_github import private_file
from scripts.pr_settings import (
    APP_RULE,
    MAIN_RULE,
    REPO,
    RULESET_FIELDS,
    SETTINGS,
    rule_details,
    rulesets,
    update,
    verify_rule,
)
from scripts.release_agent import GitHubCLI

LABEL = "com.matchforge.ci-window-restore"
ACTIONS = f"{REPO}/actions/permissions"
EFFECTIVE = f"{REPO}/rules/branches/main?per_page=100"
WORKFLOWS = f"{REPO}/actions/workflows?per_page=100"
LOG = logging.getLogger(LABEL)
HOSTED = {"context": DETERMINISTIC, "integration_id": ACTIONS_APP}


def without_hosted(rule: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(rule)
    statuses = [r for r in result["rules"] if r["type"] == "required_status_checks"]
    if len(statuses) != 1:
        raise ValueError("Expected one required status checks rule")
    parameters = statuses[0]["parameters"]
    checks = parameters["required_status_checks"]
    if not parameters["strict_required_status_checks_policy"] or checks.count(HOSTED) != 1:
        raise ValueError("Expected the strict GitHub Actions check with its original source")
    if sum(check["context"] == DETERMINISTIC for check in checks) != 1:
        raise ValueError("Unexpected duplicate Deterministic checks requirement")
    if not any(
        check["context"] == GATE and type(check.get("integration_id")) is int for check in checks
    ):
        raise ValueError("Expected the source-bound MatchForge Follow-Up Gate")
    checks.remove(HOSTED)
    return result


def workflow_states() -> dict[str, str]:
    live = github(WORKFLOWS)
    if len(live["workflows"]) != live["total_count"] or len(live["workflows"]) >= 100:
        raise ValueError("Workflow inventory is incomplete")
    return {row["path"]: row["state"] for row in live["workflows"]}


def capture(directory: Path) -> None:
    path = directory / "before.json"
    if path.exists():
        load_snapshot(directory)
        return
    repo = github(REPO)
    if repo["full_name"] != REPOSITORY or repo["default_branch"] != "main":
        raise ValueError("Remote repository or default branch differs from the approved scope")
    rules = {name: rule_details(row) for name, row in rulesets().items()}
    effective = github(EFFECTIVE)
    actions = github(ACTIONS)
    if actions["enabled"] is not True or len(effective) >= 100:
        raise ValueError("Expected enabled Actions and complete effective protection")
    live = {
        "repository": REPOSITORY,
        "settings": {key: repo[key] for key in SETTINGS},
        "rulesets": rules,
        "effective": effective,
        "actions": actions,
        "workflow_permissions": github(f"{ACTIONS}/workflow"),
        "workflows": workflow_states(),
    }
    expected_rules(live, local=True)
    save(path, live)


def load_snapshot(directory: Path) -> dict[str, Any]:
    private_directory(directory)
    path = directory / "before.json"
    private_file(path)
    value = json.loads(path.read_text())
    if value["repository"] != REPOSITORY:
        raise ValueError("Snapshot repository differs from the approved scope")
    return dict(value)


def expected_rules(snapshot: dict[str, Any], *, local: bool) -> tuple[dict[str, Any], list[Any]]:
    main = snapshot["rulesets"][MAIN_RULE]
    controller = snapshot["rulesets"][APP_RULE]
    if main["enforcement"] != "active" or main["bypass_actors"] != []:
        raise ValueError("Main protection must be active and have no bypass actors")
    if (
        controller["enforcement"] != "active"
        or not controller["bypass_actors"]
        or any(
            actor["actor_type"] != "Integration" or actor["bypass_mode"] != "pull_request"
            for actor in controller["bypass_actors"]
        )
    ):
        raise ValueError("Expected an active PR-only controller update ruleset")
    effective = copy.deepcopy(snapshot["effective"])
    kinds = {(rule["ruleset_id"], rule["type"]) for rule in effective}
    if (controller["id"], "update") not in kinds or any(
        (main["id"], kind) not in kinds for kind in ("deletion", "non_fast_forward", "pull_request")
    ):
        raise ValueError("Effective main rules must enforce updates, deletion, force push and PRs")
    hosted = [
        rule
        for rule in effective
        if rule["type"] == "required_status_checks"
        and any(
            entry["context"] == DETERMINISTIC
            for entry in rule["parameters"]["required_status_checks"]
        )
    ]
    if len(hosted) != 1 or hosted[0]["ruleset_id"] != main["id"]:
        raise ValueError("The hosted requirement must come only from Protect main")
    temporary = without_hosted(main)
    if local:
        hosted[0]["parameters"]["required_status_checks"].remove(HOSTED)
    return (temporary if local else main), effective


def verify_rules(snapshot: dict[str, Any], *, local: bool) -> None:
    main, effective = expected_rules(snapshot, local=local)
    actual = rulesets()
    original = snapshot["rulesets"]
    if {key: row["id"] for key, row in actual.items()} != {
        key: row["id"] for key, row in original.items()
    }:
        raise ValueError("Repository ruleset IDs changed since the snapshot")
    for name, row in actual.items():
        verify_rule(rule_details(row), main if name == MAIN_RULE else original[name])
    live_repo = github(REPO)
    if any(live_repo[key] != value for key, value in snapshot["settings"].items()):
        raise ValueError("Repository merge settings changed since the snapshot")
    if sorted(github(EFFECTIVE), key=effective_key) != sorted(effective, key=effective_key):
        raise ValueError("Effective main rules disagree with the approved protections")


def effective_key(rule: dict[str, Any]) -> tuple[int, str]:
    return rule["ruleset_id"], rule["type"]


def switch_rule(snapshot: dict[str, Any], *, local: bool) -> None:
    try:
        verify_rules(snapshot, local=local)
        return
    except ValueError:
        verify_rules(snapshot, local=not local)
    main, _ = expected_rules(snapshot, local=local)
    update("PUT", f"{REPO}/rulesets/{main['id']}", {key: main[key] for key in RULESET_FIELDS})
    verify_rules(snapshot, local=local)


def suspend_actions() -> None:
    if github(ACTIONS)["enabled"] is True:
        update("PUT", ACTIONS, {"enabled": False})
    if github(ACTIONS)["enabled"] is not False:
        raise ValueError("GitHub still accepts hosted workflow runs")
    for status in ("queued", "in_progress", "waiting", "requested", "pending"):
        runs = github(f"{REPO}/actions/runs?per_page=1&status={status}")
        if runs["total_count"]:
            raise ValueError(f"Wait for existing {status} workflow runs to finish")


def prepare_runner(
    directory: Path, workspace: Path, path: str, ports: list[int], key: Path | None
) -> None:
    """Owner-only local CI settings and signing key read by pr_local_ci."""
    evidence_key = directory / "evidence.key"
    if not evidence_key.exists():
        evidence_key.write_text(secrets.token_hex(32))
    evidence_key.chmod(0o600)
    save(
        directory / "config.json",
        {
            "workspace": str(workspace),
            "path": path,
            "protected_ports": sorted(ports),
            "owner_key": str(key) if key else None,
        },
    )


def requested_window(
    directory: Path, until: str | None, hours: float | None, reason: str, signature: Path | None
) -> Window:
    if (until is None) == (hours is None):
        raise ValueError("Give exactly one of UNTIL_UTC or HOURS")
    now = utcnow().replace(microsecond=0)
    end = (
        datetime.fromisoformat(until.replace("Z", "+00:00"))
        if until
        else now + timedelta(hours=float(hours or 0))
    )
    if end.tzinfo is None:
        raise ValueError("UNTIL_UTC must include its UTC offset, for example 2026-12-01T00:00:00Z")
    end = end.astimezone(UTC)
    if not reason.strip():
        raise ValueError("Give a REASON")
    if end - now > MAX_WINDOW:
        raise ValueError("A window may last at most 14 days; ask the owner for a new approval")
    approval = ISSUE_393 if end == ISSUE_393_UNTIL and signature is None else ""
    if signature is not None:
        approval = signature.read_text().strip()
    window = Window(now, end, reason.strip(), approval)
    try:
        window.validate(owner_key(directory))
    except ValueError:
        message = directory / "github-ci-off-request.txt"
        message.write_text(window.message())
        raise ValueError(
            f"OWNER_SIGNATURE_REQUIRED: have the owner run `ssh-keygen -Y sign -n "
            f"matchforge-delivery -f <owner key> {message}`, then repeat with "
            f"SIGNATURE={message}.sig"
        ) from None
    return window


def requested_nonblocking(
    directory: Path, until: str | None, reason: str, signature: Path | None
) -> Nonblocking:
    """Issue #410: only a new owner SSH signature over this exact policy activates it."""
    window = read_window(directory)
    if window is None:
        raise ValueError("CI_NONBLOCKING layers on an active zero-spend window; none is active")
    end = datetime.fromisoformat((until or NONBLOCKING_DEADLINE.isoformat()).replace("Z", "+00:00"))
    if end.tzinfo is None:
        raise ValueError("UNTIL_UTC must include its UTC offset")
    request = Nonblocking(end.astimezone(UTC), reason.strip(), "")
    if signature is not None:
        request = Nonblocking(request.until, request.reason, signature.read_text().strip())
    try:
        if signature_digest(request.signature) in revoked(directory):
            raise ValueError("revoked")
        request.validate(owner_key(directory), window)
    except ValueError as error:
        message = directory / "ci-nonblocking-request.txt"
        message.write_text(request.message())
        raise ValueError(
            f"OWNER_SIGNATURE_REQUIRED ({error}): have the owner run `ssh-keygen -Y sign -n "
            f"matchforge-delivery -f <owner key> {message}`, then repeat with "
            f"SIGNATURE={message}.sig"
        ) from None
    if not utcnow() < request.until or not github_time() < request.until:
        raise ValueError("CI_NONBLOCKING expiry has already passed")
    return request


def nonblocking_on(directory: Path, request: Nonblocking) -> str:
    current = read_nonblocking(directory, read_window(directory))
    if current == request:
        return f"No change: already CI_NONBLOCKING_UNTIL {request.until.isoformat()}"
    with drained(directory):
        path = directory / "nonblocking"
        save(path, request.record())
        path.chmod(0o600)
        audit(directory, "NONBLOCKING_ON", {**request.record(), "signature": request.reference})
    return f"CI_NONBLOCKING_UNTIL {request.until.isoformat()}"


def nonblocking_off(directory: Path, reason: str = "owner") -> str:
    """End CI_NONBLOCKING now and revoke its signature so it cannot be replayed."""
    path = directory / "nonblocking"
    if not path.exists():
        return "No change: CI_NONBLOCKING is not active"
    record = json.loads(path.read_text())
    with (directory / "nonblocking-revoked").open("a") as revocations:
        revocations.write(signature_digest(str(record.get("signature", ""))) + "\n")
    path.unlink()
    audit(directory, "NONBLOCKING_OFF", {"until": record.get("until"), "reason": reason})
    return "CI_NONBLOCKING ended; signed local CI is required again during the window"


@contextlib.contextmanager
def drained(directory: Path) -> Iterator[None]:
    """Pause merges and wait for a release cycle boundary during a transition."""
    config = json.loads((directory / "config.json").read_text())
    workspace = Path(config["workspace"]) / ".local"
    pause = workspace / "pr-delivery" / "pause"
    paused_here = not pause.exists()
    pause.touch()
    try:
        with (workspace / "release-agent" / "agent.lock").open("a") as agent:
            deadline = time.monotonic() + 900
            while True:
                try:
                    fcntl.flock(agent, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise ValueError(
                            "A release cycle is still running; nothing changed"
                        ) from None
                    time.sleep(5)
            yield
    finally:
        if paused_here:
            pause.unlink(missing_ok=True)


def require_restorer(directory: Path) -> None:
    job = subprocess.run(
        ["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True, timeout=10
    )
    if job.returncode or str(directory).encode() not in job.stdout:
        raise ValueError("Load and verify the independent restoration LaunchAgent first")


def local_ci_health(directory: Path) -> list[str]:
    """Problems that would stop the local runner; empty when it can run."""
    problems = []
    config = json.loads((directory / "config.json").read_text())
    tools = Path(config["workspace"]) / ".tools/bin"
    for name, path in (("sandbox-exec", Path("/usr/bin/sandbox-exec")), ("uv", tools / "uv")):
        if not path.exists():
            problems.append(f"{name} missing")
    if not (directory / "evidence.key").exists():
        problems.append("evidence key missing")
    env = {**os.environ, "PATH": config["path"]}
    docker = subprocess.run(
        ["docker", "info"], capture_output=True, env=env, timeout=30, check=False
    )
    if docker.returncode:
        problems.append("Docker is not reachable")
    return problems


def turn_off(directory: Path, window: Window) -> str:
    current = read_window(directory)
    pending = directory / "restore-required.json"
    if current and (current.until, current.reason) == (window.until, window.reason):
        if classify(directory)[0].startswith("LOCAL_CI_ONLY_UNTIL"):
            return f"No change: already LOCAL_CI_ONLY_UNTIL {current.until.isoformat()}"
        window = current  # Finish an interrupted activation of the same window.
    require_restorer(directory)
    if problems := local_ci_health(directory):
        raise ValueError(f"Local verification is not ready: {', '.join(problems)}")
    if not pending.exists() and (directory / "before.json").exists():
        # A new window starts from the current hosted configuration.
        stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
        (directory / "before.json").rename(directory / f"before-{stamp}.json")
    capture(directory)
    snapshot = load_snapshot(directory)
    with drained(directory):
        if not pending.exists():
            verify_rules(snapshot, local=False)
            if github(ACTIONS) != snapshot["actions"] or workflow_states() != snapshot["workflows"]:
                raise ValueError("Actions changed since the snapshot")
        save(pending, {"repository": REPOSITORY, "restore_after": window.until.isoformat()})
        suspend_actions()
        if not window.start <= github_time() < window.until:
            raise ValueError("GitHub's clock is outside the requested window")
        switch_rule(snapshot, local=True)
        if workflow_states() != snapshot["workflows"]:
            raise ValueError("Workflow states changed while suspending Actions")
        # Publish the window only after the cost stop and rules read back.
        save(directory / "active", window.record())
        (directory / "active").chmod(0o600)
        (directory / "restored.json").unlink(missing_ok=True)
        (directory / "probe.json").unlink(missing_ok=True)
        audit(directory, "OFF", window.record())
    return f"LOCAL_CI_ONLY_UNTIL {window.until.isoformat()}"


def audit(directory: Path, action: str, detail: dict[str, Any]) -> None:
    with (directory / "audit.jsonl").open("a") as log:
        log.write(json.dumps({"at": utcnow().isoformat(), "action": action, **detail}) + "\n")


def expire_nonblocking(directory: Path, *, early: bool) -> None:
    """The restore job ends CI_NONBLOCKING at its expiry, before any hosted restoration."""
    if (directory / "nonblocking").exists():
        record = json.loads((directory / "nonblocking").read_text())
        if early or utcnow() >= datetime.fromisoformat(record["until"]):
            nonblocking_off(directory, "restore" if early else "expired")


def restore(directory: Path, *, early: bool = False) -> None:
    pending = directory / "restore-required.json"
    expire_nonblocking(directory, early=early)
    if not pending.exists():
        return
    due = datetime.fromisoformat(json.loads(pending.read_text())["restore_after"])
    if not early and utcnow() < due:
        return
    if not early and github_time() < due:
        raise ValueError("GitHub's clock has not reached the window's expiry")
    snapshot = load_snapshot(directory)
    (directory / "active").unlink(missing_ok=True)
    # Reinstating the merge gate first keeps failures to enable Actions closed.
    switch_rule(snapshot, local=False)
    probe = directory / "probe.json"
    if not early and probe_wait(json.loads(probe.read_text()) if probe.exists() else {}):
        raise ValueError("ALLOWANCE_NOT_RESET: Actions stay off until the next hourly probe")
    actions = snapshot["actions"]
    live = github(ACTIONS)
    if live != actions:
        if live["enabled"] is not False or any(
            key != "enabled" and value != actions.get(key) for key, value in live.items()
        ):
            raise ValueError("Unexpected Actions permission changes; review before re-enabling")
        update(
            "PUT",
            ACTIONS,
            {key: value for key, value in actions.items() if key != "selected_actions_url"},
        )
    if (
        github(ACTIONS) != actions
        or github(f"{ACTIONS}/workflow") != snapshot["workflow_permissions"]
    ):
        raise ValueError("Restored Actions permission read-back differs from the snapshot")
    if workflow_states() != snapshot["workflows"]:
        raise ValueError("Restored workflow states differ from the snapshot")
    verify_rules(snapshot, local=False)
    if not early:
        probe_allowance(directory)
    save(directory / "restored.json", {"restored_at": utcnow().isoformat(), "early": early})
    pending.unlink()
    (directory / "restore-failure.json").unlink(missing_ok=True)
    audit(directory, "ON", {"early": early})
    LOG.info("Verified original source-bound rules and repository workflows restored")


def turn_on(directory: Path) -> str:
    pending = (directory / "restore-required.json").exists()
    if not pending and classify(directory)[0] == "HOSTED_CI_ON":
        return "No change: HOSTED_CI_ON"
    with drained(directory):
        run_restore(directory, early=True)
    return classify(directory)[0]


BILLING = "spending limit"
PROBE = "pr-delivery-events.yml"
PROBE_INTERVAL = timedelta(hours=1)


def probe_allowance(directory: Path) -> None:
    """Prove hosted runners start again with one 1-minute signal job.

    The spending limit stays at $0, so a refused job costs nothing. If GitHub
    still refuses, Actions are suspended again and restoration retries hourly.
    """
    state = directory / "probe.json"
    record = json.loads(state.read_text()) if state.exists() else {}
    if record.get("result") == "started":
        return
    if not record.get("pending"):
        if probe_wait(record):
            raise ValueError("ALLOWANCE_NOT_RESET: waiting before the next hosted probe")
        latest = latest_probe_run()
        update("POST", f"{REPO}/actions/workflows/{PROBE}/dispatches", {"ref": "main"})
        save(
            state,
            {"pending": True, "after": latest["id"] if latest else 0, "at": utcnow().isoformat()},
        )
        raise ValueError("ALLOWANCE_PROBE_PENDING: dispatched the hosted signal job")
    run = latest_probe_run()
    if run is None or run["id"] <= record["after"] or run.get("status") != "completed":
        raise ValueError("ALLOWANCE_PROBE_PENDING: waiting for the hosted probe to finish")
    jobs = github(f"{REPO}/actions/runs/{run['id']}/jobs")["jobs"]
    if run["conclusion"] == "success" and any(
        j.get("runner_name") and j.get("steps") for j in jobs
    ):
        save(state, {"result": "started", "run_id": run["id"], "at": utcnow().isoformat()})
        return
    notes = [
        note["message"]
        for job in jobs
        for note in github(f"{REPO}/check-runs/{job['id']}/annotations")
    ]
    save(state, {"refused_at": utcnow().isoformat(), "run_id": run["id"]})
    if any(BILLING in message for message in notes):
        update("PUT", ACTIONS, {"enabled": False})
        raise ValueError("ALLOWANCE_NOT_RESET: GitHub refused the hosted probe; Actions off again")
    raise ValueError(f"ALLOWANCE_PROBE_FAILED: run {run['id']} concluded {run['conclusion']}")


def probe_wait(record: dict[str, Any]) -> bool:
    refused = record.get("refused_at")
    return bool(refused) and utcnow() - datetime.fromisoformat(str(refused)) < PROBE_INTERVAL


def latest_probe_run() -> dict[str, Any] | None:
    runs = github(f"{REPO}/actions/workflows/{PROBE}/runs?event=workflow_dispatch&per_page=1")
    return runs["workflow_runs"][0] if runs["workflow_runs"] else None


def alert(directory: Path, message: str) -> None:
    """Notify the owner once per distinct restoration blocker."""
    path = directory / "last-alert.txt"
    if path.exists() and path.read_text() == message:
        return
    path.write_text(message)
    subprocess.run(
        [
            "osascript",
            "-e",
            f'display notification {json.dumps(message)} with title "MatchForge CI"',
        ],
        capture_output=True,
        timeout=10,
        check=False,
    )
    subprocess.run(
        [
            "gh",
            "issue",
            "comment",
            "393",
            "--repo",
            REPOSITORY,
            "--body",
            f"CI window restoration blocker ({utcnow():%Y-%m-%d %H:%M} UTC): {message}",
        ],
        capture_output=True,
        timeout=40,
        check=False,
    )


def classify(
    directory: Path, *, effective_rules: list[dict[str, Any]] | None = None
) -> tuple[str, list[str]]:
    """One of the six documented states, plus any drift between desired and live."""
    with (directory / "settings.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return "TRANSITIONING", []
        pending = directory / "restore-required.json"
        try:
            window = read_window(directory)
        except (ValueError, KeyError, TypeError) as error:
            return "ERROR_FAIL_CLOSED", [f"unsafe activation record: {error}"]
        if pending.exists():
            due = datetime.fromisoformat(json.loads(pending.read_text())["restore_after"])
            if utcnow() >= due:
                failed = (directory / "restore-failure.json").exists()
                return ("ERROR_FAIL_CLOSED" if failed else "EXPIRED_RESTORE_PENDING"), []
        drift = live_drift(directory, window, effective_rules=effective_rules)
        state = f"LOCAL_CI_ONLY_UNTIL {window.until.isoformat()}" if window else "HOSTED_CI_ON"
        try:
            nonblocking = read_nonblocking(directory, window)
        except (ValueError, KeyError, TypeError) as error:
            return "ERROR_FAIL_CLOSED", [f"unsafe CI_NONBLOCKING record: {error}"]
        if nonblocking is not None and utcnow() < nonblocking.until:
            state = f"CI_NONBLOCKING_UNTIL {nonblocking.until.isoformat()}"
        return ("DRIFT_DETECTED" if drift else state), drift


def live_drift(
    directory: Path,
    window: Window | None,
    *,
    effective_rules: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Differences between the live GitHub settings and the desired mode."""
    drift = []
    actions = github(ACTIONS)["enabled"]
    rules = github(EFFECTIVE) if effective_rules is None else effective_rules
    hosted = any(
        entry == HOSTED
        for rule in rules
        if rule["type"] == "required_status_checks"
        for entry in rule["parameters"]["required_status_checks"]
    )
    if (directory / "before.json").exists():
        try:
            verify_rules(load_snapshot(directory), local=window is not None)
        except ValueError as error:
            drift.append(str(error))
    if window is not None and actions is not False:
        drift.append("Actions are enabled during the window")
    if window is not None and hosted:
        drift.append("Deterministic checks is still required during the window")
    if window is None and actions is not True:
        drift.append("Actions are disabled without an active window")
    if window is None and not hosted:
        drift.append("Deterministic checks is not required without an active window")
    return drift


def status(directory: Path) -> dict[str, Any]:
    effective_rules = github(EFFECTIVE)
    state, drift = classify(directory, effective_rules=effective_rules)
    window = None
    with contextlib.suppress(ValueError, KeyError, TypeError):
        window = read_window(directory)
    evidence = sorted((directory / "evidence").glob("*.json"), key=lambda p: p.stat().st_mtime)

    def read(name: str) -> Any:
        path = directory / name
        return json.loads(path.read_text()) if path.exists() else None

    services = {}
    launchctl_outputs: dict[str, str] = {}
    for label in (LABEL, "com.matchforge.pr-delivery", "com.matchforge.release-agent"):
        job = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        launchctl_outputs[label] = str(job.stdout)
        lines = [line.strip() for line in job.stdout.splitlines() if "state =" in line]
        services[label] = lines[0].removeprefix("state = ") if lines else "not loaded"
    remaining = (window.until - utcnow()) if window else None
    return {
        "state": state,
        "drift": drift,
        "now": utcnow().isoformat(timespec="seconds"),
        "window": window.record()
        | {"approval": "signed" if window.approval != ISSUE_393 else ISSUE_393}
        if window
        else None,
        "remaining": str(remaining).split(".")[0] if remaining else None,
        "ci_nonblocking": nonblocking_status(directory, window),
        "required_checks": sorted(
            entry["context"]
            for rule in effective_rules
            if rule["type"] == "required_status_checks"
            for entry in rule["parameters"]["required_status_checks"]
        ),
        "controller_revision": installed_revision(
            "com.matchforge.pr-delivery",
            launchctl_output=launchctl_outputs.get("com.matchforge.pr-delivery"),
        ),
        "release_revision": installed_revision(
            "com.matchforge.release-agent",
            launchctl_output=launchctl_outputs.get("com.matchforge.release-agent"),
        ),
        "local_ci": local_ci_health(directory) or "ready",
        "services": services,
        "controller_paused": (
            Path(json.loads((directory / "config.json").read_text())["workspace"])
            / ".local/pr-delivery/pause"
        ).exists(),
        "restore_required": read("restore-required.json"),
        "restore_failure": read("restore-failure.json"),
        "probe": read("probe.json"),
        "recent_evidence": [
            {k: json.loads(p.read_text()).get(k) for k in ("status", "base", "tree", "seconds")}
            for p in evidence[-5:]
        ],
        "next_action": NEXT[state.split()[0]],
    }


def nonblocking_status(directory: Path, window: Window | None) -> dict[str, Any] | None:
    try:
        nonblocking = read_nonblocking(directory, window)
    except (ValueError, KeyError, TypeError) as error:
        return {"signature": f"invalid: {error}"}
    if nonblocking is None:
        return None
    return {
        "until": nonblocking.until.isoformat(),
        "revision": nonblocking.revision,
        "reason": nonblocking.reason,
        "signature": "valid owner SSH",
        "reference": nonblocking.reference,
    }


def installed_revision(label: str, *, launchctl_output: str | None = None) -> str:
    if launchctl_output is None:
        job = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        launchctl_output = str(job.stdout)
    found = re.search(r"[0-9a-f]{40}", launchctl_output)
    if found:
        return found.group(0)
    current = Path.home() / ".local/share/matchforge/releases/current"
    return current.resolve().name if current.exists() else "unknown"


NEXT = {
    "HOSTED_CI_ON": "none",
    "CI_NONBLOCKING_UNTIL": "none; ends automatically, or run make ci-nonblocking-off",
    "LOCAL_CI_ONLY_UNTIL": "none; restoration runs automatically at the expiry",
    "EXPIRED_RESTORE_PENDING": "wait for com.matchforge.ci-window-restore (every 5 min)",
    "TRANSITIONING": "wait for the running command to finish",
    "ERROR_FAIL_CLOSED": "read restore-failure.json; merges and releases wait in strict mode",
    "DRIFT_DETECTED": "run make github-ci-off or make github-ci-on to reconcile",
}


def verify_canary(directory: Path, sha: str) -> None:
    restored = directory / "restored.json"
    private_file(restored)
    record = json.loads(restored.read_text())
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or record["early"]:
        raise ValueError("Give the exact main merge SHA tested after the automatic restore")
    snapshot = load_snapshot(directory)
    verify_rules(snapshot, local=False)
    if github(ACTIONS) != snapshot["actions"] or workflow_states() != snapshot["workflows"]:
        raise ValueError("The restored workflow configuration has drifted")
    cli = GitHubCLI(REPOSITORY, (DETERMINISTIC,))
    base = f"{REPO}/actions"
    run = cli.recovery_run(sha, base)
    query = f"{base}/workflows/ci.yml/runs?head_sha={sha}&event=push&per_page=1"
    run = (cli.api(query)["workflow_runs"] or [None])[0] or run
    if not run or clock(run["created_at"]) < datetime.fromisoformat(record["restored_at"]):
        raise ValueError("Waiting for a hosted run created after restoration")
    result = cli.check_run(sha, base, run)
    if result.status != "SUCCESS" or not cli.pull_request(sha):
        raise ValueError(f"Hosted restoration canary has not passed. {result.detail}")
    evidence = {"sha": sha, "run_id": result.run_id, "attempt": result.attempt}
    save(directory / "canary.json", evidence | {"verified_at": utcnow().isoformat()})
    print(json.dumps(evidence))


def launch_job(directory: Path, source: Path, python: Path) -> dict[str, Any]:
    log = str(directory / "restore.log")
    return {
        "Label": LABEL,
        "ProgramArguments": [
            str(python),
            "-m",
            "scripts.pr_ci_settings",
            "--state",
            str(directory),
            "restore",
        ],
        "WorkingDirectory": str(source),
        "RunAtLoad": True,
        "StartInterval": 300,
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "GH_PROMPT_DISABLED": "1",
        },
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "Umask": 0o077,
    }


COMMANDS = (
    "status",
    "verify",
    "off",
    "on",
    "nonblocking-on",
    "nonblocking-off",
    "restore",
    "snapshot",
    "setup",
    "launchd",
    "canary",
)


def main() -> None:
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--until", help="off: absolute UTC expiry, e.g. 2026-12-01T00:00:00Z")
    parser.add_argument("--hours", type=float, help="off: window length from now")
    parser.add_argument("--reason", default="", help="off: why hosted CI is off")
    parser.add_argument("--signature", type=Path, help="off: owner's SSH signature file")
    parser.add_argument("--sha", help="canary: post-restore main merge SHA")
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--workspace", type=Path, help="setup: operating workspace")
    parser.add_argument("--owner-key", type=Path, help="setup: owner SSH public key")
    parser.add_argument("--source", type=Path, help="launchd: trusted code directory")
    parser.add_argument("--port", type=int, action="append", default=[], help="setup: deny")
    args = parser.parse_args()
    directory = args.state.absolute()
    directory.mkdir(mode=0o700, exist_ok=True)
    private_directory(directory)
    if args.command in {"status", "verify"}:
        report = status(directory)
        print(json.dumps(report, indent=2))
        if args.command == "verify" and report["state"].split()[0] in {
            "DRIFT_DETECTED",
            "ERROR_FAIL_CLOSED",
        }:
            raise SystemExit(1)
        return
    with (directory / "settings.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("TRANSITIONING: another CI mode command is running") from None
        dispatch(args, parser, directory)


def dispatch_nonblocking(args: argparse.Namespace, directory: Path) -> str:
    if args.command == "nonblocking-off":
        return nonblocking_off(directory)
    request = requested_nonblocking(directory, args.until, args.reason, args.signature)
    return nonblocking_on(directory, request)


def dispatch(args: argparse.Namespace, parser: argparse.ArgumentParser, directory: Path) -> None:
    if args.command.startswith("nonblocking-"):
        print(dispatch_nonblocking(args, directory))
    elif args.command == "off":
        window = requested_window(directory, args.until, args.hours, args.reason, args.signature)
        print(turn_off(directory, window))
    elif args.command == "on":
        print(turn_on(directory))
    elif args.command == "snapshot":
        capture(directory)
    elif args.command == "setup":
        if args.workspace is None or not args.port:
            parser.error("setup requires --workspace and at least one --port")
        key = args.owner_key.absolute() if args.owner_key else None
        prepare_runner(directory, args.workspace.absolute(), os.environ["PATH"], args.port, key)
    elif args.command == "launchd":
        source = (args.source or Path(__file__).resolve().parents[1]).absolute()
        output = directory / f"{LABEL}.plist"
        output.write_bytes(plistlib.dumps(launch_job(directory, source, args.python.absolute())))
        print(output)
    elif args.command == "canary":
        if not args.sha:
            parser.error("canary requires --sha")
        verify_canary(directory, args.sha)
    else:
        run_restore(directory, early=False)


def run_restore(directory: Path, *, early: bool) -> None:
    try:
        restore(directory, early=early)
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        save(directory / "restore-failure.json", {"at": utcnow().isoformat(), "error": str(error)})
        LOG.error("CI restoration failed; will retry through launchd. %s", error)
        if not str(error).startswith("ALLOWANCE_PROBE_PENDING"):
            alert(directory, str(error))
        raise


if __name__ == "__main__":
    main()
