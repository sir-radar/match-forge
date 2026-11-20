"""Snapshot, activate, and verify MatchForge's GitHub delivery protections."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from scripts.pr_assessment import GATE, REPOSITORY
from scripts.pr_controller import ACTIONS_APP, DETERMINISTIC
from scripts.pr_delivery import github, save
from scripts.pr_github import App

REPO = f"repos/{REPOSITORY}"
MAIN_RULE = "Protect main"
APP_RULE = "MatchForge delivery controller"
SETTINGS = (
    "allow_auto_merge",
    "allow_update_branch",
    "allow_merge_commit",
    "allow_squash_merge",
    "allow_rebase_merge",
)
RULESET_FIELDS = ("name", "target", "enforcement", "bypass_actors", "conditions", "rules")


def rulesets() -> dict[str, dict[str, Any]]:
    rows = github(f"{REPO}/rulesets?per_page=100")
    if len(rows) >= 100 or len({row["name"] for row in rows}) != len(rows):
        raise ValueError("Reconcile duplicate or paginated rulesets before activation")
    return {row["name"]: row for row in rows}


def rule_details(row: dict[str, Any]) -> dict[str, Any]:
    return dict(github(f"{REPO}/rulesets/{row['id']}"))


def snapshot(directory: Path) -> Path:
    path = directory / "settings-before.json"
    if path.exists():
        return path
    repo = github(REPO)
    save(
        path,
        {
            "repository": REPOSITORY,
            "settings": {key: repo[key] for key in SETTINGS},
            "rulesets": [rule_details(row) for row in rulesets().values()],
            "effective_main": github(f"{REPO}/rules/branches/main"),
            "workflow_permissions": github(f"{REPO}/actions/permissions/workflow"),
        },
    )
    return path


def update(method: str, path: str, body: dict[str, Any]) -> Any:
    return github("--method", method, path, "--input", "-", input_text=json.dumps(body))


def exclusive_rule(app_id: int) -> dict[str, Any]:
    return {
        "name": APP_RULE,
        "target": "branch",
        "enforcement": "active",
        "bypass_actors": [
            {"actor_id": app_id, "actor_type": "Integration", "bypass_mode": "pull_request"}
        ],
        "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
        "rules": [{"type": "update"}],
    }


def protected_main(original: dict[str, Any], app_id: int) -> dict[str, Any]:
    body = {key: original[key] for key in RULESET_FIELDS}
    if body["target"] != "branch" or body["enforcement"] != "active":
        raise ValueError("Expected the existing active main ruleset")
    if body["conditions"]["ref_name"] != {"include": ["refs/heads/main"], "exclude": []}:
        raise ValueError("Existing ruleset targets unexpected branches")
    body["bypass_actors"] = []
    by_type = {rule["type"]: rule for rule in body["rules"]}
    if not {"deletion", "non_fast_forward", "pull_request", "required_status_checks"} <= set(
        by_type
    ):
        raise ValueError("Existing ruleset is missing required protections")
    pr = by_type["pull_request"]["parameters"]
    pr.update(
        allowed_merge_methods=["merge"],
        required_approving_review_count=0,
        require_extra_approval_for_unattributed_changes=False,
    )
    status = by_type["required_status_checks"]["parameters"]
    checks = status["required_status_checks"]
    if not any(
        check == {"context": DETERMINISTIC, "integration_id": ACTIONS_APP} for check in checks
    ):
        raise ValueError("Existing Deterministic checks source does not match GitHub Actions")
    status["strict_required_status_checks_policy"] = True
    status["required_status_checks"] = [check for check in checks if check["context"] != GATE] + [
        {"context": GATE, "integration_id": app_id}
    ]
    return body


def verify_rule(actual: dict[str, Any], expected: dict[str, Any]) -> None:
    for field in RULESET_FIELDS:
        if field == "rules":
            kinds = {rule["type"]: rule.get("parameters") for rule in actual[field]}
            expected_kinds = {rule["type"]: rule.get("parameters") for rule in expected[field]}
            if kinds == expected_kinds:
                continue
        elif actual[field] == expected[field]:
            continue
        raise ValueError(f"Read-back differs for {expected['name']}: {field}")


def activate(directory: Path, verified_head: str) -> None:
    app = App(directory)
    checks = github(f"{REPO}/commits/{verified_head}/check-runs?per_page=100")["check_runs"]
    if not any(
        check["name"] == GATE
        and check["app"]["id"] == app.id
        and check["head_sha"] == verified_head
        and check["conclusion"] == "success"
        for check in checks
    ):
        raise ValueError("Activate only after a successful shadow check from the installed App")
    snapshot(directory)
    (directory / "pause").touch()
    current = rulesets()
    if set(current) - {MAIN_RULE, APP_RULE}:
        raise ValueError("Inspect additional rulesets before changing effective main protection")
    main = rule_details(current[MAIN_RULE])
    core = protected_main(main, app.id)
    exclusive = exclusive_rule(app.id)
    if APP_RULE in current:
        verify_rule(rule_details(current[APP_RULE]), exclusive)
    else:
        provisioned = update("POST", f"{REPO}/rulesets", exclusive)
        verify_rule(rule_details(provisioned), exclusive)
    update("PUT", f"{REPO}/rulesets/{main['id']}", core)
    verify_rule(rule_details(main), core)
    desired = {
        "allow_auto_merge": True,
        "allow_update_branch": True,
        "allow_merge_commit": True,
        "allow_squash_merge": False,
        "allow_rebase_merge": False,
    }
    update("PATCH", REPO, desired)
    live = github(REPO)
    if any(live[key] != value for key, value in desired.items()):
        raise ValueError("Active repository settings differ from requested merge settings")
    effective = github(f"{REPO}/rules/branches/main")
    kinds = {rule["type"] for rule in effective}
    if (
        not {"update", "required_status_checks", "pull_request", "deletion", "non_fast_forward"}
        <= kinds
    ):
        raise ValueError("Expected rules are missing from effective main protection")
    (directory / "active").touch()
    (directory / "pause").unlink()
    print("Activated MatchForge delivery after verifying GitHub settings and effective rules.")


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--activate-after-shadow", metavar="VERIFIED_HEAD")
    args = parser.parse_args()
    args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.activate_after_shadow:
        activate(args.state, args.activate_after_shadow)
    else:
        print(snapshot(args.state))


if __name__ == "__main__":
    main()
