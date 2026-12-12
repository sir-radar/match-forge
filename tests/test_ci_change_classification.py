import json
import re
import subprocess
from pathlib import Path

import pytest

from scripts.check_ci_plan import EVENT_MODE, Job, verify
from scripts.ci_selection import FULL, JOBS
from scripts.ci_selection import STORAGE as STORAGE_JOBS

CLASSIFIER = Path(__file__).resolve().parents[1] / ".github/scripts/classify-changes.sh"
STORAGE = STORAGE_JOBS | {"go"}
WEB_UI = {"frontend", "browser"}
FRONTEND = WEB_UI | {"go", "live"}
# An unlisted Python operations script: its unit tests and the full recovery shard.
OPERATIONS = {"python", "go", "storage-recovery"}
# Go API code: Go checks, the core shard's Go database suites and the web clients.
GO_API = {"go", "storage", "frontend", "browser", "live"}
# A new migration: Go checks, the core shard and Python tests that read migrations.
MIGRATION = {"go", "storage", "python"}


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # These Git fixtures have independent history from the Actions checkout.
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    subprocess.run(
        ["git", "config", "user.email", "ci-test@example.invalid"], cwd=tmp_path, check=True
    )
    subprocess.run(["git", "config", "user.name", "CI Test"], cwd=tmp_path, check=True)
    return tmp_path


def commit(repository: Path, files: dict[str, str | None]) -> str:
    for path, content in files.items():
        target = repository / path
        if content is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-qm", "Fixture"], cwd=repository, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repository, text=True).strip()


def classify(repository: Path, base: str, mode: str = "pr") -> dict[str, str]:
    result = subprocess.check_output(["bash", CLASSIFIER, base, mode], cwd=repository, text=True)
    return dict(line.split("=", 1) for line in result.splitlines())


@pytest.mark.parametrize(
    ("before", "changes", "expected"),
    [
        pytest.param(
            {"README.md": "[Report](docs/evidence/summary report.json)\n"},
            {"docs/evidence/summary report.json": '{"file":"summary report.json"}\n'},
            set(),
            id="documentation-only",
        ),
        pytest.param(
            {"docs/reference/example.json": "{}\n"},
            {"docs/reference/example.json": None, "docs/reference/renamed.json": "{}\n"},
            set(),
            id="rename-documentation",
        ),
        pytest.param(
            {"scripts/read.py": 'Path("docs") / "data.json"\n', "docs/data.json": "{}\n"},
            {"docs/data.json": None},
            FULL,
            id="delete-program-input",
        ),
        pytest.param(
            {"scripts/read.py": 'Path("docs/new-data.json")\n'},
            {"docs/new-data.json": "{}\n"},
            OPERATIONS,  # its reader, an unlisted operations script
            id="add-program-input",
        ),
        pytest.param(
            {"Makefile": "validate: docs/make-input.json\n"},
            {"docs/make-input.json": "{}\n"},
            {"python", "policy"},  # the Makefile check target reading it
            id="make-input",
        ),
        pytest.param(
            {"docs/project-status.json": '{"evidence_ref":"docs/evidence/receipt.json"}\n'},
            {"docs/evidence/receipt.json": "{}\n"},
            {"python"},  # read by project-status.json, which nothing else reads
            id="status-evidence-input",
        ),
        pytest.param(
            {"docs/input.json": "{}\n", "docs/manifest.json": '{"input":"input.json"}\n'},
            {"docs/input.json": None, "docs/manifest.json": "{}\n"},
            FULL,
            id="reference-in-base-only",
        ),
        *[
            # Unread inputs run the repository-wide unit tests only.
            pytest.param({}, {path: "{}\n"}, {"python"}, id=path)
            for path in (
                "docs/project-status.json",
                "docs/evidence/owner-decision-new.json",
                "docs/evidence/v4-issue-02-identity.json",
                "docs/evaluation/model.json",
                "docs/contracts/example.schema.json",
                "config/example.json",
            )
        ],
        pytest.param(
            {},
            {"docs/example.json": "{}\n", "scripts/task.py": "pass\n"},
            OPERATIONS,
            id="mixed-code-and-docs",
        ),
    ],
)
def test_ci_classifies_changed_json(
    repository: Path,
    before: dict[str, str | None],
    changes: dict[str, str | None],
    expected: set[str],
) -> None:
    base = commit(repository, {"README.md": "# Test\n", **before})
    commit(repository, changes)

    result = classify(repository, base)
    assert set(json.loads(result["plan"])) == expected


def test_ci_rejects_a_checkout_other_than_the_workflow_sha(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = commit(repository, {"README.md": "# Base\n"})
    head = commit(repository, {"README.md": "# Update\n"})

    monkeypatch.setenv("GITHUB_SHA", head)
    assert classify(repository, base)["sha"] == head

    monkeypatch.setenv("GITHUB_SHA", base)
    result = subprocess.run(
        ["bash", CLASSIFIER, base],
        cwd=repository,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert not result.stdout
    assert "CI checkout does not match the workflow SHA" in result.stderr


def test_ci_checks_whitespace_for_documentation_json(repository: Path) -> None:
    base = commit(repository, {"README.md": "# Test\n"})
    commit(repository, {"docs/example.json": "{} \n"})

    result = subprocess.run(
        ["bash", CLASSIFIER, base], cwd=repository, capture_output=True, text=True
    )

    assert result.returncode != 0
    assert "trailing whitespace" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("paths", "expected", "go_checks", "numerical"),
    [
        (("web/app/page.tsx",), WEB_UI, False, False),
        (("web/lib/api.ts",), FRONTEND, False, False),
        (("python/football/tests/test_elo.py",), {"python"}, False, False),
        (("python/football/src/football/forecasting/dixon_coles.py",), {"python"}, False, True),
        (
            ("python/football/src/football/product/runtime.py",),
            FRONTEND | STORAGE | {"python"},
            False,
            False,
        ),
        (
            ("python/football/src/football/forecasting/market_projection.py",),
            FRONTEND | STORAGE | {"python"},
            False,
            True,
        ),
        (("go/api/internal/app/list_test.go",), {"go"}, True, False),
        (("go/api/internal/app/http_limits.go",), {"go", "go-serving"}, True, False),
        ((".golangci.yml",), {"go"}, True, False),
        (
            ("go/api/internal/app/admin_backup.go",),
            {"go", "storage", "storage-recovery"},
            True,
            False,
        ),
        (("python/football/src/football/normalization/score.py",), {"python"}, False, False),
        (
            (
                "go/api/internal/app/http_limits.go",
                "python/football/src/football/product/runtime.py",
            ),
            FRONTEND | STORAGE | {"python"},
            True,
            False,
        ),
        (("go/api/internal/app/list.go",), GO_API, True, False),
        (("rust/simulation/src/lib.rs",), {"rust"}, False, False),
        (("infrastructure/migrations/999999_change.sql",), MIGRATION, False, False),
        (("scripts/prepare_release.sh",), FULL, True, True),
        (("docs/project-status.json",), {"python"}, False, False),
        (("docs/a b.md", "docs/unreferenced.json"), set(), False, False),
        (
            ("web/app/page.tsx", "python/football/tests/test_elo.py"),
            WEB_UI | {"python"},
            False,
            False,
        ),
        (("schemas/contracts/request.json", "web/app/page.tsx"), WEB_UI | {"python"}, False, False),
        (("unclassified.txt",), {"python"}, False, False),
    ],
)
def test_pr_selection(
    repository: Path, paths: tuple[str, ...], expected: set[str], go_checks: bool, numerical: bool
) -> None:
    base = commit(repository, {"README.md": "# Test\n"})
    commit(repository, dict.fromkeys(paths, "fixture\n"))
    result = classify(repository, base)
    assert set(json.loads(result["plan"])) == expected
    assert result["go_checks"] == str(go_checks).lower()
    assert result["numerical"] == str(numerical).lower()


@pytest.mark.parametrize(
    ("mode", "event", "missing"),
    [("pr", "pull_request", True), ("main", "push", False), ("scheduled", "schedule", False)],
)
def test_full_selection_and_gate(repository: Path, mode: str, event: str, missing: bool) -> None:
    original = commit(repository, {"README.md": "# Test\n"})
    commit(repository, {"README.md": "# Updated\n"})
    base = "f" * 40 if missing else original
    result = classify(repository, base, mode)
    assert set(json.loads(result["plan"])) == (
        FULL | {"rehearsal"} if mode == "scheduled" else FULL
    )
    assert result["mode"] == EVENT_MODE[event]
    assert all(result.values())
    if mode == "scheduled":
        assert result["base"] == "unavailable"
    assert verify(job_results(result), result)


def job_results(outputs: dict[str, str]) -> dict[str, Job]:
    plan = json.loads(outputs["plan"])
    return {
        "changes": {"result": "success", "outputs": outputs},
        **{job: {"result": "success" if job in plan else "skipped", "outputs": {}} for job in JOBS},
    }


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", None])
def test_required_job_result_cannot_be_bypassed(repository: Path, result: str | None) -> None:
    commit(repository, {"README.md": "# Test\n"})
    outputs = classify(repository, "f" * 40)
    needs = job_results(outputs)
    if result is None:
        del needs["live"]
    else:
        needs["live"]["result"] = result
    assert not verify(needs, outputs)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("plan", "[]"),
        ("go_checks", "false"),
        ("numerical", "false"),
        ("sha", "1" * 40),
        ("base", "2" * 40),
        ("mode", "pr"),
        ("policy_version", "1"),
        ("integration", "false"),
        ("reason", "documentation-only"),
    ],
)
def test_inconsistent_event_plan_fails(repository: Path, key: str, value: str) -> None:
    base = commit(repository, {"README.md": "# Test\n"})
    commit(repository, {"foo": "unknown\n"})
    outputs = classify(repository, base, "main")
    assert verify(job_results(outputs), outputs)
    assert not verify(job_results({**outputs, key: value}), outputs)


def test_unexpected_job_or_missing_unselected_job_fails(repository: Path) -> None:
    base = commit(repository, {"README.md": "# Test\n"})
    outputs = classify(repository, base)
    needs = job_results(outputs)
    needs["python"]["result"] = "success"
    assert not verify(needs, outputs)
    needs["python"]["result"] = "skipped"
    del needs["rust"]
    assert not verify(needs, outputs)
    needs["rust"] = {"result": "skipped", "outputs": {}}
    needs["undeclared"] = {"result": "skipped", "outputs": {}}
    assert not verify(needs, outputs)


ROOT = Path(__file__).resolve().parents[1]
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")
RELEASE_AGENT = {"python", "go", "storage-recovery"}
GO_BINARIES = STORAGE | FRONTEND


def edit_makefile(old: str, new: str) -> str:
    assert MAKEFILE.count(old) == 1, old
    return MAKEFILE.replace(old, new)


# File sets of merged or open pull requests, replayed with fixture content.
PR_317 = (
    "docs/cli.md",
    "docs/operations/score-integrity-remediation-plans-2026-11-17.md",
    "infrastructure/migrations/202611200500_team_merge_decisions.sql",
    "python/football/src/football/product/cli.py",
    "python/football/src/football/product/team_merge.py",
    "scripts/storage-integration-tests.txt",
    "tests/integration/test_team_merge.py",
)
PR_337 = (
    "README.md",
    "docs/operations/rollback-policy.md",
    "scripts/operating_services.py",
    "tests/test_operating_services.py",
)
PR_338 = ("scripts/release_agent.py", "tests/test_release_agent.py")


@pytest.mark.parametrize(
    ("paths", "expected", "go_checks", "reason"),
    [
        # The manifest is added here, so the harness change keeps full CI.
        pytest.param(PR_317, FULL, True, "ci-or-operations", id="pr-317"),
        pytest.param(PR_338, RELEASE_AGENT, False, "component-selection", id="pr-338"),
        pytest.param(
            ("scripts/release_preflight.py", "scripts/release_risk.py", "scripts/release_sql.py"),
            RELEASE_AGENT,
            False,
            "component-selection",
            id="release-decision-modules",
        ),
        pytest.param(
            ("scripts/run_pitchapi_v5_evaluation.py", "tests/test_qualification_audit.py"),
            {"python"},
            False,
            "component-selection",
            id="research-script",
        ),
        *[
            pytest.param((path,), {"python"}, False, "component-selection", id=path)
            for path in (
                "scripts/check_docs.py",
                "scripts/dev.sh",
                "scripts/doctor.sh",
                "scripts/verify_pretraining_snapshot.py",
                "scripts/benchmark_admin_reads.py",
            )
        ],
        pytest.param(
            ("scripts/release_agent.py", "web/app/page.tsx"),
            RELEASE_AGENT | WEB_UI,
            False,
            "component-selection",
            id="mixed-release-agent-and-frontend",
        ),
        pytest.param(
            ("scripts/analyze_pitchapi_snapshot_v1.py", "rust/simulation/src/lib.rs"),
            {"python", "rust"},
            False,
            "component-selection",
            id="mixed-research-and-rust",
        ),
        pytest.param(
            ("scripts/run_pitchapi_v4_evaluation.py", "scripts/manual_backup.py"),
            OPERATIONS,
            False,
            "component-selection",
            id="mixed-research-and-backup",
        ),
        *[
            # A Python script no runtime file reaches (in this fixture): an operations,
            # release or CI tool. Its unit tests and the full recovery shard run.
            pytest.param((path,), OPERATIONS, False, "component-selection", id=path)
            for path in (
                "scripts/manual_backup.py",
                "scripts/backup_recovery.py",
                "scripts/recovery_scope.py",
                "scripts/capture_architecture_v2_baseline.py",
                "scripts/release_environment.py",
                "scripts/release_backup_store.py",
                "scripts/release_schema_guard.py",
                "scripts/foundation_release.py",
                "scripts/check_ci_plan.py",
                "scripts/install_restic.py",
                "scripts/operating_services.py",
            )
        ],
        *[
            pytest.param((path,), FULL, True, "ci-or-operations", id=path)
            for path in (
                # Shell, SQL and data under scripts/: deployment, CI or scheduled
                # refresh can run them without a Python import to follow.
                "scripts/prepare_release.sh",
                "scripts/start_release.sh",
                "scripts/release_service.sh",
                "scripts/run_release_agent.sh",
                "scripts/mvp-refresh.sh",
                "scripts/integration.sh",
                "scripts/storage-integration.sh",
                "scripts/storage-integration-tests.txt",
                "scripts/toolchain.sh",
                "scripts/rehearse_pitr.sh",
                "scripts/check-migrations-current.sh",
                "scripts/identity/apply-identity-backlog.sh",
                "scripts/p02/preservation.sql",
                "scripts/__init__.py",
                "scripts/new_tool.sh",
            )
        ],
    ],
)
def test_script_selection(
    repository: Path,
    paths: tuple[str, ...],
    expected: set[str],
    go_checks: bool,
    reason: str,
) -> None:
    base = commit(repository, {"README.md": "# Test\n"})
    commit(repository, dict.fromkeys(paths, "fixture\n"))
    result = classify(repository, base)
    assert set(json.loads(result["plan"])) == expected
    assert result["go_checks"] == str(go_checks).lower()
    assert result["reason"] == reason


SERVICES_TARGETS = (
    "\nservices-stop:\n\t@uv run python scripts/operating_services.py stop\n"
    "\nservices-start:\n\t@uv run python scripts/operating_services.py start\n"
)


@pytest.mark.parametrize(
    ("head", "expected", "go_checks"),
    [
        pytest.param(MAKEFILE + SERVICES_TARGETS, FULL, True, id="pr-337-new-operations-targets"),
        pytest.param(
            edit_makefile(
                "--ignore=tests/integration -n auto\n",
                "--ignore=tests/integration -n auto -q\n",
            ),
            {"python"},
            False,
            id="python-recipe",
        ),
        pytest.param(
            edit_makefile("cargo test --workspace", "cargo test --locked --workspace"),
            {"rust"},
            False,
            id="rust-recipe",
        ),
        pytest.param(
            edit_makefile("$(HEAVY) go test ./...", "$(HEAVY) go test -count=1 ./..."),
            {"go"},
            True,
            id="go-recipe",
        ),
        pytest.param(
            edit_makefile(
                "-o $(CURDIR)/.local/bin/matchforge-storage",
                "-trimpath -o $(CURDIR)/.local/bin/matchforge-storage",
            ),
            GO_BINARIES,
            True,
            id="go-binary-build",
        ),
        pytest.param(
            edit_makefile("$(HEAVY) pnpm build", "$(HEAVY) pnpm build --no-lint"),
            WEB_UI,
            False,
            id="frontend-recipe",
        ),
        pytest.param(
            edit_makefile("$(HEAVY) pnpm build", "$(HEAVY) pnpm build --no-lint").replace(
                "cargo test --workspace", "cargo test --locked --workspace"
            ),
            WEB_UI | {"rust"},
            False,
            id="mixed-targets",
        ),
        pytest.param(
            edit_makefile("docs-check:\n", "# Documentation hygiene check.\ndocs-check:\n"),
            {"python"},
            False,
            id="comment-only",
        ),
        pytest.param(
            edit_makefile(".PHONY: bootstrap ", ".PHONY: docs-check bootstrap "),
            {"python"},
            False,
            id="phony-known-target",
        ),
        pytest.param(
            edit_makefile(".PHONY: bootstrap ", ".PHONY: unknown-target bootstrap "),
            FULL,
            True,
            id="phony-unknown-target",
        ),
        pytest.param(
            edit_makefile(
                "MIGRATIONS_DIR := infrastructure/migrations",
                "MIGRATIONS_DIR := infrastructure/migrations/",
            ),
            FULL,
            True,
            id="global-variable",
        ),
        pytest.param(
            edit_makefile(
                "scripts/install_restic.py\n", "scripts/install_restic.py scripts/new.py\n"
            ),
            FULL,
            True,
            id="variable-used-by-python-lint",
        ),
        pytest.param(
            edit_makefile("scripts/rehearse_pitr.sh", "scripts/rehearse_pitr.sh scripts/x.sh"),
            FULL,
            True,
            id="ci-shell-lint",
        ),
        pytest.param(
            edit_makefile(
                "serving) $(HEAVY) ./scripts/integration.sh serving ;;",
                "serving) $(HEAVY) ./scripts/integration.sh serving -v ;;",
            ),
            FULL,
            True,
            id="integration-harness",
        ),
        pytest.param(
            edit_makefile("refresh-forecasts\n", "refresh-forecasts --all\n"),
            FULL,
            True,
            id="operational-refresh",
        ),
        pytest.param(
            edit_makefile("check: format-check lint test", "check: format-check lint"),
            FULL,
            True,
            id="aggregate-target",
        ),
        pytest.param(None, FULL, True, id="deleted-makefile"),
    ],
)
def test_makefile_selection(
    repository: Path, head: str | None, expected: set[str], go_checks: bool
) -> None:
    base = commit(repository, {"Makefile": MAKEFILE})
    commit(repository, {"Makefile": head})
    result = classify(repository, base)
    assert set(json.loads(result["plan"])) == expected
    assert result["go_checks"] == str(go_checks).lower()


def test_pr_337_with_makefile_runs_full_ci(repository: Path) -> None:
    base = commit(repository, {"Makefile": MAKEFILE})
    commit(
        repository,
        {"Makefile": MAKEFILE + SERVICES_TARGETS, **dict.fromkeys(PR_337, "fixture\n")},
    )
    result = classify(repository, base)
    assert set(json.loads(result["plan"])) == FULL
    assert result["reason"] in {"makefile-shared", "ci-or-operations"}


def test_added_makefile_runs_full_ci(repository: Path) -> None:
    base = commit(repository, {"README.md": "# Test\n"})
    commit(repository, {"Makefile": "docs-check:\n\t@python3 scripts/check_docs.py\n"})
    result = classify(repository, base)
    assert set(json.loads(result["plan"])) == FULL
    assert result["reason"] == "makefile-shared"


def test_unusable_makefile_classifier_runs_full_ci(repository: Path, monkeypatch) -> None:
    from scripts import ci_selection

    monkeypatch.chdir(repository)
    monkeypatch.setattr(ci_selection, "ROOT", repository)
    base = commit(repository, {"Makefile": MAKEFILE})
    head = commit(
        repository,
        {"Makefile": MAKEFILE.replace("cargo test --workspace", "cargo test -q --workspace")},
    )
    result = ci_selection.select(base, "pr", head).outputs()
    assert set(json.loads(result["plan"])) == FULL
    assert result["reason"] == "uncertain-makefile"


@pytest.mark.parametrize("paths", [PR_338, ("Makefile",)])
def test_main_push_still_runs_full_ci(repository: Path, paths: tuple[str, ...]) -> None:
    base = commit(repository, {"Makefile": MAKEFILE})
    changes = {path: "fixture\n" for path in paths if path != "Makefile"}
    if "Makefile" in paths:
        changes["Makefile"] = MAKEFILE.replace(
            "python3 scripts/check_docs.py", "python3 scripts/check_docs.py --verbose"
        )
    commit(repository, changes)
    result = classify(repository, base, "main")
    assert set(json.loads(result["plan"])) == FULL
    assert verify(job_results(result), result)


def test_release_agent_plan_requires_storage_result(repository: Path) -> None:
    base = commit(repository, {"README.md": "# Test\n"})
    commit(repository, dict.fromkeys(PR_338, "fixture\n"))
    outputs = classify(repository, base)
    needs = job_results(outputs)
    assert verify(needs, outputs)
    needs["storage-recovery"]["result"] = "skipped"
    assert not verify(needs, outputs)


RUNTIME_ROOTS = ("go", "web", "tests/integration", "compose.yaml", "infrastructure")


def script_references(text: str, names: set[str]) -> set[str]:
    found = set()
    for match in re.findall(r"scripts[/.]([A-Za-z0-9_./-]+)", text):
        stem = match.rstrip(".")
        for candidate in (f"scripts/{stem}", f"scripts/{stem.split('.')[0]}.py"):
            if candidate in names:
                found.add(candidate)
    return found


def runtime_scripts() -> set[str]:
    """Scripts that runtime code, deployment or integration tests reach."""
    names = set(
        subprocess.check_output(["git", "ls-files", "scripts"], cwd=ROOT, text=True).split()
    )
    files = subprocess.check_output(
        ["git", "grep", "-lE", r"scripts[/.]", "--", *RUNTIME_ROOTS], cwd=ROOT, text=True
    ).split()
    from scripts.ci_selection import COMMENT

    def code(path: str) -> str:
        # A mention on a comment line runs nothing (ci_selection.COMMENT).
        lines = (ROOT / path).read_text(errors="ignore").splitlines()
        return "\n".join(line for line in lines if not COMMENT.match(line))

    reached: set[str] = set()
    for path in files:
        reached |= script_references(code(path), names)
    pending = list(reached)
    while pending:
        text = code(pending.pop())
        for found in script_references(text, names) - reached:
            reached.add(found)
            pending.append(found)
    return reached


def test_runtime_scripts_keep_integration_checks() -> None:
    from scripts.ci_selection import RELEASE_DECISIONS
    from scripts.ci_selection import runtime_scripts as runtime_graph

    reached = runtime_scripts()
    actual = runtime_graph(
        subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    )
    assert {"scripts/manual_backup.py", "scripts/release_agent.py"} <= reached
    assert reached <= actual | RELEASE_DECISIONS


PR_377 = (
    ".github/workflows/pr-delivery-events.yml",
    "AGENTS.md",
    "docs/ci.md",
    "docs/git-delivery.md",
    "schemas/contracts/pr-self-review.schema.json",
    "scripts/install_pr_delivery.py",
    "scripts/pr_assessment.py",
    "scripts/pr_controller.py",
    "scripts/pr_delivery.py",
    "scripts/pr_follow_ups.py",
    "scripts/pr_github.py",
    "scripts/pr_policy.py",
    "scripts/pr_service.py",
    "scripts/pr_settings.py",
    "tests/test_pr_delivery.py",
)


def test_pr_377_selects_delivery_only(repository: Path) -> None:
    base = commit(repository, {".gitignore": "CURRENT_TASK.md\n"})
    commit(
        repository,
        {
            **dict.fromkeys(PR_377, "fixture\n"),
            ".gitignore": "CURRENT_TASK.md\nCURRENT_TASK_2.md\n",
            "infrastructure/release/operations/autonomous-pr-delivery.json": json.dumps(
                {"version": 1, "classification": "NONE", "operations": []}
            ),
        },
    )
    result = classify(repository, base)
    assert result["reason"] == "delivery-policy"
    assert json.loads(result["plan"]) == ["policy"]
    assert verify(job_results(result), result)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("README.md", set()),
        ("AGENTS.md", {"policy"}),
        (".github/workflows/ci-performance.yml", {"policy"}),
        ("scripts/ci_performance.py", {"policy"}),
        (".github/workflows/ci.yml", {"policy"}),
        (".github/actions/setup-python/action.yml", FULL),
        ("schemas/contracts/score.json", {"python"}),  # read by nothing in the fixture
        ("scripts/release_agent.py", FULL),
        ("infrastructure/migrations/999999_change.sql", {"go", "storage", "python"}),
        ("rust/simulation/src/lib.rs", {"rust"}),
        ("web/lib/example.test.ts", {"frontend"}),
        ("web/e2e/resolution-decisions.spec.ts", FRONTEND),
    ],
)
def test_exact_main_merge_selects_fresh_jobs(
    repository: Path, path: str, expected: set[str]
) -> None:
    base = commit(repository, {"README.md": "# Base\n"})
    subprocess.run(["git", "switch", "-qc", "topic"], cwd=repository, check=True)
    topic = commit(repository, {path: "change\n"})
    subprocess.run(["git", "switch", "--detach", base], cwd=repository, check=True)
    subprocess.run(
        ["git", "merge", "-q", "--no-ff", "--no-edit", topic], cwd=repository, check=True
    )
    outputs = classify(repository, base, "main")
    assert outputs["sha"] != topic
    assert outputs["base"] == base
    assert set(json.loads(outputs["plan"])) == expected
    assert verify(job_results(outputs), outputs)


@pytest.mark.parametrize("introduced", [False, True])
def test_runtime_script_change_selects_its_runtime_consumers(
    repository: Path, introduced: bool
) -> None:
    """A script the Go API runs (directly or through another script) affects what the
    Go API affects, plus the unit tests importing it; not every job."""
    research = "scripts/run_match_analysis.py"
    entrypoint = "go/api/internal/app/admin.go"
    as_before = 'const script = "scripts/runtime.py"\n' if not introduced else "package app\n"
    base = commit(
        repository,
        {
            entrypoint: as_before,
            "scripts/runtime.py": "from scripts import run_match_analysis\n",
            research: "x = 1\n",
        },
    )
    commit(
        repository,
        {
            entrypoint: 'const script = "scripts/runtime.py"\n' if introduced else "package app\n",
            research: "x = 2\n",
        },
    )
    assert json.loads(classify(repository, base)["plan"]) == sorted(GO_API | {"python"})


def test_non_prose_rename_and_symlink_fail_closed(repository: Path) -> None:
    base = commit(repository, {"rust/simulation/src/old.rs": "fixture\n"})
    renamed = commit(
        repository,
        {
            "rust/simulation/src/old.rs": None,
            "rust/simulation/src/new.rs": "fixture\n",
        },
    )
    assert json.loads(classify(repository, base)["plan"]) == sorted(FULL)
    target = repository / "rust/simulation/src/link.rs"
    target.symlink_to("new.rs")
    subprocess.run(["git", "add", str(target)], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-qm", "Link"], cwd=repository, check=True)
    assert json.loads(classify(repository, renamed)["plan"]) == sorted(FULL)


def test_workflow_requires_the_complete_same_run_plan() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    gate = workflow.split("\n  check:\n", 1)[1]
    needs = re.search(r"needs: \[([^\n]+)\]", gate)
    assert needs is not None
    assert set(needs[1].split(", ")) == JOBS | {"changes"}
    assert "Scheduled verification' || 'Deterministic checks" in gate
    assert "uses: ./.github/actions/ci-comparison" in gate
    assert "run: python3 -m scripts.check_ci_plan" in gate
    assert "CI_NEEDS: ${{ toJSON(needs) }}" in gate


def test_privileged_delivery_workflow_is_only_a_signal() -> None:
    workflow = (ROOT / ".github/workflows/pr-delivery-events.yml").read_text()
    assert re.search(r"^permissions: \{\}$", workflow, re.MULTILINE)
    job = workflow.split("\njobs:\n", 1)[1]
    assert re.findall(r"^  (\S+):$", job, re.MULTILINE) == ["signal"]
    steps = job.split("    steps:\n", 1)[1]
    assert steps.strip() == '- run: "true"'
    assert not re.search(r"\$\{\{|^\s*(?:env|uses|secrets|container|services):", job, re.MULTILINE)


def test_external_workflow_and_action_refs_are_pinned() -> None:
    for directory in (ROOT / ".github/workflows", ROOT / ".github/actions"):
        for path in directory.rglob("*.yml"):
            targets = re.findall(r"^\s*(?:-\s+)?uses:\s*([^\s#]+)", path.read_text(), re.MULTILINE)
            for target in targets:
                assert target.startswith("./") or re.fullmatch(r"[^@]+@[a-f0-9]{40}", target), (
                    path,
                    target,
                )


def test_makefile_operating_dependent_keeps_full_ci(repository: Path) -> None:
    original = MAKEFILE + "\noperating-task: build-rust\n\t@./scripts/prepare_release.sh\n"
    base = commit(repository, {"Makefile": original})
    commit(
        repository,
        {
            "Makefile": original.replace(
                "cargo build --workspace", "cargo build --locked --workspace"
            )
        },
    )
    assert json.loads(classify(repository, base)["plan"]) == sorted(FULL)


def test_integration_file_ownership_needs_both_revisions(repository: Path) -> None:
    path = "tests/integration/test_team_merge.py"
    manifest = "scripts/storage-integration-tests.txt"
    base = commit(repository, {path: "x = 1\n", manifest: f"identity {path}\n"})
    stable = commit(repository, {path: "x = 2\n"})
    assert set(json.loads(classify(repository, base)["plan"])) == {
        "policy",
        "storage-identity",
        "go",
    }
    commit(repository, {path: "x = 3\n", manifest: f"recovery {path}\n"})
    assert json.loads(classify(repository, stable)["plan"]) == sorted(FULL)


def test_storage_group_maps_to_storage_job(repository: Path) -> None:
    path = "tests/integration/test_migration_example.py"
    manifest = "scripts/storage-integration-tests.txt"
    base = commit(repository, {path: "x = 1\n", manifest: f"storage {path}\n"})
    commit(repository, {path: "x = 2\n"})

    assert set(json.loads(classify(repository, base)["plan"])) == {"policy", "storage", "go"}


def rev(repository: Path, name: str) -> str:
    return subprocess.check_output(["git", "rev-parse", name], cwd=repository, text=True).strip()


MIGRATION = "infrastructure/migrations/20261205180000_owner_confirmations.sql"
HEADER = '-- matchforge-release: {"effect": "%s", "previous_build_compatible": true}\n'
SQL = "-- +goose Up\nCREATE TABLE t (id int);\n"


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (HEADER % "DATA_MUTATION" + SQL, {"policy"}),
        (HEADER % "DATA_MUTATION" + SQL.replace("int", "bigint"), set(FULL)),
        (HEADER % "ADDITIVE_MIGRATION" + "-- +goose Down\n" + SQL, set(FULL)),
        ("-- matchforge-release: not json\n" + SQL, set(FULL)),
    ],
)
def test_declaration_only_migration_correction_runs_policy(
    repository: Path, head: str, expected: set[str]
) -> None:
    base = commit(repository, {MIGRATION: HEADER % "ADDITIVE_MIGRATION" + SQL})
    commit(repository, {MIGRATION: head})
    assert set(json.loads(classify(repository, base)["plan"])) == expected


def test_pr_815_shape_runs_only_the_registered_shard(repository: Path) -> None:
    manifest = "scripts/storage-integration-tests.txt"
    test = "tests/integration/test_migration_20261205180000.py"
    base = commit(
        repository,
        {
            MIGRATION: HEADER % "ADDITIVE_MIGRATION" + SQL,
            manifest: "identity tests/integration/test_team.py\n",
        },
    )
    commit(
        repository,
        {
            MIGRATION: HEADER % "DATA_MUTATION" + SQL,
            manifest: f"identity tests/integration/test_team.py\ncritical {test}\n",
            test: "def test_effect():\n    pass\n",
        },
    )
    result = classify(repository, base)
    assert set(json.loads(result["plan"])) == {"policy", "storage", "go"}
    assert result["python_tests"] == "none"
    assert result["integration_tests"] == test
    # An unregistered new integration test runs full CI.
    registered = rev(repository, "HEAD")
    unregistered = commit(repository, {"tests/integration/test_other.py": "x = 1\n"})
    assert set(json.loads(classify(repository, registered)["plan"])) == set(FULL)
    commit(repository, {manifest: f"identity tests/integration/test_team.py\nlive {test}\n"})
    # The shard the test left has nothing new to verify; only the test's new shard runs.
    moved = classify(repository, unregistered)
    assert moved["integration_tests"] == test
    assert set(json.loads(moved["plan"])) == {
        "policy",
        "live",
        "go",
        "frontend",
        "browser",
    }


def test_python_tests_follow_the_import_graph(repository: Path) -> None:
    base = commit(
        repository,
        {
            "scripts/run_thing.py": "VALUE = 1\n",
            "scripts/run_helper.py": "from scripts import run_thing\n",
            "tests/test_thing.py": "from scripts.run_helper import run_thing\n",
            "tests/test_cli.py": "COMMAND = ['python3', 'scripts/run_helper.py']\n",
            "tests/test_other.py": "from scripts import (\n    run_other,\n)\n",
            "tests/test_repo.py": "FILES = ['git', 'ls-files']\n",
            "scripts/run_other.py": "VALUE = 2\n",
        },
    )
    commit(repository, {"scripts/run_thing.py": "VALUE = 3\n"})
    result = classify(repository, base)
    assert json.loads(result["plan"]) == ["python"]
    assert result["python_tests"].split() == [
        "tests/test_cli.py",
        "tests/test_repo.py",
        "tests/test_thing.py",
    ]
    first = rev(repository, "HEAD")
    commit(repository, {"scripts/run_other.py": "VALUE = 4\n"})
    assert classify(repository, first)["python_tests"].split() == [
        "tests/test_other.py",
        "tests/test_repo.py",
    ]
    # Main pushes keep the whole suite; source code runs its importers and the
    # repository-wide tests.
    assert classify(repository, first, "main")["python_tests"] == "all"
    before = rev(repository, "HEAD")
    source = commit(repository, {"python/football/src/football/normalization/score.py": "x = 1\n"})
    assert classify(repository, before)["python_tests"] == "tests/test_repo.py"
    assert classify(repository, source)["python_tests"] == "none"


def test_integration_shards_follow_the_import_graph(repository: Path) -> None:
    """Pull requests run only the integration tests that can execute a changed module."""
    src = "python/football/src/football/"
    base = commit(
        repository,
        {
            "scripts/storage-integration-tests.txt": (
                "critical tests/integration/test_core.py\n"
                "identity tests/integration/test_names.py\n"
                "live tests/integration/test_api.py\n"
                "feature tests/integration/test_console.py\n"
            ),
            src + "__init__.py": "",
            src + "product/__init__.py": "",
            src + "product/names.py": "from .shared import VALUE\n",
            src + "product/shared.py": "VALUE = 1\n",
            src + "product/cli.py": "import football.product.served\n",
            src + "product/served.py": "VALUE = 2\n",
            src + "product/alone.py": "VALUE = 3\n",
            src + "product/harness.py": "VALUE = 4\n",
            src + "cli/__init__.py": "",
            "go/api/main.go": 'var args = []string{"-m", "football.product.cli"}\n',
            "tests/integration/conftest.py": "from tests.integration import helper\n",
            "tests/integration/helper.py": "from football.product import harness\n",
            "tests/integration/test_core.py": "from football.product.shared import VALUE\n",
            "tests/integration/test_names.py": "from football.product import names\n",
            "tests/integration/test_api.py": "BINARY = '.local/bin/football-api'\n",
            "tests/integration/test_console.py": "ARGS = ['football', 'sync']\n",
        },
    )

    def focus(files: dict[str, str]) -> tuple[list[str], list[str]]:
        before = rev(repository, "HEAD")
        commit(repository, files)
        result = classify(repository, before)
        return result["integration_tests"].split(), json.loads(result["plan"])

    tests, plan = focus({src + "product/shared.py": "VALUE = 5\n"})
    assert tests == ["tests/integration/test_core.py", "tests/integration/test_names.py"]
    assert {"storage", "storage-identity"} <= set(plan)
    assert not {"live", "storage-recovery"} & set(plan)
    # A module the Go API spawns reaches every test that starts the Go API.
    tests, plan = focus({src + "product/served.py": "VALUE = 6\n"})
    assert tests == ["tests/integration/test_api.py"]
    assert "live" in plan and not STORAGE_JOBS & set(plan)
    # Nothing reaches it: no integration shard runs.
    tests, plan = focus({src + "product/alone.py": "VALUE = 7\n"})
    assert tests == ["none"] and not (STORAGE_JOBS | {"live"}) & set(plan)
    # Reaching the shared harness, or a main push, runs every selected shard.
    assert focus({src + "product/harness.py": "VALUE = 8\n"})[0] == ["all"]
    before = rev(repository, "HEAD")
    commit(repository, {src + "product/shared.py": "VALUE = 9\n"})
    assert classify(repository, before, "main")["integration_tests"] == "all"
    # A changed integration test runs itself. A data-only migration names no object:
    # the core shard applies it with the Go database suites; no other test reads it.
    tests, plan = focus({"tests/integration/test_names.py": "from football.product import x\n"})
    assert tests == ["tests/integration/test_names.py"] and "storage" not in plan
    tests, plan = focus({"infrastructure/migrations/1_x.sql": "SELECT 1;\n"})
    assert tests == ["none"] and "storage" in plan
    # A migration that alters an object runs the tests and code that name it.
    tests, plan = focus(
        {"infrastructure/migrations/2_x.sql": "ALTER TABLE football.shared ADD COLUMN x int;\n"}
    )
    assert "tests/integration/test_core.py" in tests
    assert "tests/integration/test_api.py" not in tests
    assert classify(repository, base)["integration_tests"] == "all"


def test_developer_tooling_target_selects_only_the_scripts_it_runs(repository: Path) -> None:
    script = "scripts/pr_local_ci.py"
    base = commit(repository, {"Makefile": MAKEFILE, script: "print()\n"})
    commit(
        repository,
        {"Makefile": edit_makefile("$(if $(RERUN),--rerun)", "$(if $(RERUN),--rerun) --quiet")},
    )
    result = classify(repository, base)
    plan = set(json.loads(result["plan"]))
    assert result["reason"] != "makefile-shared"
    assert plan != FULL and not plan & {"rust", "browser", "frontend"}


def test_env_example_runs_only_what_reads_it(repository: Path) -> None:
    reader = 'EXAMPLE = ".env.example"\n'
    base = commit(
        repository,
        {
            "README.md": "# Test\n",
            "scripts/storage-integration-tests.txt": "critical tests/integration/test_core.py\n",
            "tests/integration/test_core.py": "VALUE = 1\n",
            ".env.example": "MATCHFORGE_A=1\n",
            "scripts/release_environment.py": reader,
            "tests/test_release_environment.py": "from scripts import release_environment\n",
        },
    )
    commit(repository, {".env.example": "MATCHFORGE_A=1\nMATCHFORGE_B=2\n"})
    result = classify(repository, base)
    assert result["reason"] == "component-selection"
    assert "python" in set(json.loads(result["plan"])) < FULL


def test_frontend_unit_tests_do_not_trigger_browser_or_live(repository: Path) -> None:
    base = commit(
        repository,
        {
            "web/lib/duplicate-resolution.test.ts": "export const x = 1;\n",
            "web/components/fixture-duplicates.test.tsx": "export const y = 1;\n",
            "web/e2e/resolution-center.spec.ts": "export const z = 1;\n",
        },
    )
    commit(
        repository,
        {
            "web/lib/duplicate-resolution.test.ts": "export const x = 2;\n",
            "web/components/fixture-duplicates.test.tsx": "export const y = 2;\n",
        },
    )
    assert json.loads(classify(repository, base)["plan"]) == ["frontend"]
    # E2E specs under web/e2e/ still require browser checks.
    after_unit = rev(repository, "HEAD")
    commit(repository, {"web/e2e/resolution-center.spec.ts": "export const z = 2;\n"})
    assert set(json.loads(classify(repository, after_unit)["plan"])) == {
        "frontend",
        "browser",
        "go",
        "live",
    }


def test_docstrings_and_reversal_strings_do_not_create_integration_edges(
    repository: Path,
) -> None:
    src = "python/football/src/football/"
    base = commit(
        repository,
        {
            "scripts/storage-integration-tests.txt": (
                "feature tests/integration/test_cli.py\nfeature tests/integration/test_other.py\n"
            ),
            src + "__init__.py": "",
            src + "product/__init__.py": "",
            src + "product/cli.py": "from .reconcile import run\n",
            src + "product/reconcile.py": (
                '"""Run via python -m football.product.cli reconcile."""\n'
                'HELP = {"reversal": "python -m football.product.cli reconcile"}\n'
                "VALUE = 1\n"
            ),
            "tests/integration/test_cli.py": "from football.product import cli\n",
            "tests/integration/test_other.py": "VALUE = 2\n",
        },
    )
    commit(repository, {src + "product/cli.py": "from .reconcile import run\nX = 1\n"})
    result = classify(repository, base)
    # cli.py reaches test_cli.py only; docstring/help mentions of cli in reconcile.py
    # do not make cli.py appear imported by reconcile.py.
    assert result["integration_tests"] == "tests/integration/test_cli.py"
    # Changing reconcile.py reaches cli.py (real import) -> test_cli.py, not test_other.py.
    after_cli = rev(repository, "HEAD")
    commit(
        repository,
        {
            src + "product/reconcile.py": (
                '"""Run via python -m football.product.cli reconcile."""\n'
                'HELP = {"reversal": "python -m football.product.cli reconcile"}\n'
                "VALUE = 2\n"
            )
        },
    )
    assert classify(repository, after_cli)["integration_tests"] == "tests/integration/test_cli.py"


def test_local_ci_full_makefile_target_uses_tooling_classification(repository: Path) -> None:
    script = "scripts/pr_local_ci.py"
    base = commit(repository, {"Makefile": MAKEFILE, script: "print()\n"})
    commit(
        repository,
        {
            "Makefile": MAKEFILE
            + "\nlocal-ci-full:\n\tuv run --locked python -m scripts.pr_local_ci\n"
        },
    )
    result = classify(repository, base)
    plan = set(json.loads(result["plan"]))
    assert result["reason"] != "makefile-shared"
    assert plan != FULL and not plan & {"rust", "browser", "frontend"}


def test_pure_go_unit_test_omits_storage_and_db_test_keeps_it(repository: Path) -> None:
    base = commit(
        repository,
        {
            "go/api/internal/app/pure_test.go": "package app\nfunc TestPure(t *testing.T) {}\n",
            "go/api/internal/app/store_test.go": (
                "package app\nfunc TestDatabaseStore(t *testing.T) {}\n"
            ),
        },
    )
    commit(
        repository,
        {
            "go/api/internal/app/pure_test.go": (
                "package app\nfunc TestPure(t *testing.T) { _ = 1 }\n"
            ),
        },
    )
    unit_plan = classify(repository, base)
    assert json.loads(unit_plan["plan"]) == ["go"]
    assert unit_plan["go_database"] == "false"

    after_unit = rev(repository, "HEAD")
    commit(
        repository,
        {
            "go/api/internal/app/store_test.go": (
                "package app\nfunc TestDatabaseStore(t *testing.T) { _ = 1 }\n"
            ),
        },
    )
    db_plan = classify(repository, after_unit)
    assert set(json.loads(db_plan["plan"])) == {"go", "storage"}
    assert db_plan["go_database"] == "true"


def test_narrow_python_product_change_omits_frontend_browser_and_unrelated_go(
    repository: Path,
) -> None:
    base = commit(
        repository,
        {
            "python/football/src/football/product/narrow.py": "VALUE = 1\n",
            "python/football/tests/test_narrow.py": "from football.product import narrow\n",
            "scripts/storage-integration-tests.txt": "feature tests/integration/test_narrow.py\n",
            "tests/integration/test_narrow.py": "from football.product import narrow\n",
        },
    )
    commit(repository, {"python/football/src/football/product/narrow.py": "VALUE = 2\n"})
    result = classify(repository, base)
    plan = set(json.loads(result["plan"]))
    assert plan == {"go", "python", "storage"}
    assert not plan & {"frontend", "browser", "live"}
