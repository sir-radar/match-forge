"""Snapshot, suspend and restore the Issue #393 GitHub CI requirement."""

from __future__ import annotations

import argparse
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
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.pr_assessment import GATE, REPOSITORY, clock
from scripts.pr_ci_window import END, MARKER, START, github_time, private_directory, utcnow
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


def prepare_runner(directory: Path, workspace: Path, path: str, ports: list[int]) -> None:
    """Owner-only local CI settings and signing key read by pr_local_ci."""
    key = directory / "evidence.key"
    if not key.exists():
        key.write_text(secrets.token_hex(32))
    key.chmod(0o600)
    save(
        directory / "config.json",
        {"workspace": str(workspace), "path": path, "protected_ports": sorted(ports)},
    )


def arm(directory: Path) -> None:
    snapshot = load_snapshot(directory)
    if not (directory / "config.json").is_file():
        raise ValueError("Run the setup command before activating the window")
    if not (START <= utcnow() < END and START <= github_time() < END):
        raise ValueError("Activation is outside the owner-approved UTC window")
    job = subprocess.run(
        ["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True, timeout=10
    )
    if job.returncode or str(directory).encode() not in job.stdout:
        raise ValueError("Load and verify the independent restoration LaunchAgent first")
    pending = directory / "restore-required.json"
    if not pending.exists():
        verify_rules(snapshot, local=False)
        if github(ACTIONS) != snapshot["actions"] or workflow_states() != snapshot["workflows"]:
            raise ValueError("Actions changed since the snapshot")
        save(pending, {"repository": REPOSITORY, "restore_after": END.isoformat()})
    suspend_actions()
    if not (START <= utcnow() < END and START <= github_time() < END):
        raise ValueError("The UTC window ended before updating the ruleset")
    switch_rule(snapshot, local=True)
    if workflow_states() != snapshot["workflows"]:
        raise ValueError("Workflow states changed while suspending Actions")
    # Publish activation only after the cost stop and expected rules read back.
    marker = directory / "active"
    temporary = directory / ".active"
    temporary.write_text(MARKER)
    temporary.replace(marker)
    LOG.info("Verified repository Actions disabled and temporary main rules active")


def restore(directory: Path, *, early: bool = False) -> None:
    pending = directory / "restore-required.json"
    if not pending.exists() or (not early and utcnow() < END):
        return
    if not early and github_time() < END:
        raise ValueError("GitHub clock has not reached the reset boundary")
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
    LOG.info("Verified original source-bound rules and repository workflows restored")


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


def status(directory: Path) -> dict[str, Any]:
    """Local, read-only diagnostics; no GitHub request beyond the time sample."""
    from scripts.pr_ci_window import LocalVerification

    evidence = sorted((directory / "evidence").glob("*.json"))
    outcomes = [json.loads(path.read_text()) for path in evidence[-20:]]

    def read(name: str) -> Any:
        path = directory / name
        return json.loads(path.read_text()) if path.exists() else None

    return {
        "policy": "ZERO_SPEND_CI_WINDOW",
        "window": [START.isoformat(), END.isoformat()],
        "now": utcnow().isoformat(timespec="seconds"),
        "authorized": LocalVerification(directory).authorized_time() is not None,
        "marker": (directory / "active").exists(),
        "snapshot": (directory / "before.json").exists(),
        "restore_required": read("restore-required.json"),
        "restore_failure": read("restore-failure.json"),
        "restored": read("restored.json"),
        "probe": read("probe.json"),
        "evidence": len(evidence),
        "recent": [
            {k: o.get(k) for k in ("status", "base", "tree", "plan", "seconds", "finished_at")}
            for o in outcomes
        ],
    }


def verify_canary(directory: Path, sha: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or utcnow() < END:
        raise ValueError("Provide the exact post-reset main merge SHA tested by the canary")
    restored = directory / "restored.json"
    private_file(restored)
    if json.loads(restored.read_text())["early"]:
        raise ValueError("An early rollback does not establish post-reset restoration")
    snapshot = load_snapshot(directory)
    verify_rules(snapshot, local=False)
    if github(ACTIONS) != snapshot["actions"] or workflow_states() != snapshot["workflows"]:
        raise ValueError("The restored workflow configuration has drifted")
    cli = GitHubCLI(REPOSITORY, (DETERMINISTIC,))
    base = f"{REPO}/actions"
    run = cli.recovery_run(sha, base)
    if not run or clock(run["created_at"]) < END or not cli.pull_request(sha):
        raise ValueError("Waiting for the post-reset hosted run on the exact main merge")
    status = cli.check_run(sha, base, run)
    if status.status != "SUCCESS":
        raise ValueError(f"Hosted restoration canary has not passed. {status.detail}")
    evidence = {
        "sha": sha,
        "run_id": status.run_id,
        "attempt": status.attempt,
        "verified_at": utcnow().isoformat(),
    }
    save(directory / "canary.json", evidence)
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


def main() -> None:
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--sha")
    parser.add_argument(
        "command",
        choices=(
            "snapshot",
            "setup",
            "launchd",
            "arm",
            "status",
            "restore",
            "rollback",
            "canary",
        ),
    )
    parser.add_argument("--workspace", type=Path, help="setup: operating workspace")
    parser.add_argument("--source", type=Path, help="launchd: trusted code directory")
    parser.add_argument("--port", type=int, action="append", default=[], help="setup: deny")
    args = parser.parse_args()
    directory = args.state.absolute()
    directory.mkdir(mode=0o700, exist_ok=True)
    private_directory(directory)
    with (directory / "settings.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.command == "snapshot":
            capture(directory)
        elif args.command == "status":
            print(json.dumps(status(directory), indent=2))
        elif args.command == "setup":
            if args.workspace is None or not args.port:
                parser.error("setup requires --workspace and at least one --port")
            prepare_runner(directory, args.workspace.absolute(), os.environ["PATH"], args.port)
        elif args.command == "launchd":
            source = (args.source or Path(__file__).resolve().parents[1]).absolute()
            output = directory / f"{LABEL}.plist"
            output.write_bytes(
                plistlib.dumps(launch_job(directory, source, args.python.absolute()))
            )
            print(output)
        elif args.command == "arm":
            arm(directory)
        elif args.command == "canary":
            if not args.sha:
                parser.error("canary requires --sha")
            verify_canary(directory, args.sha)
        else:
            run_restore(directory, early=args.command == "rollback")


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
