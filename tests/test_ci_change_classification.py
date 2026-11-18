import json
import re
import subprocess
from pathlib import Path

import pytest

from scripts.check_ci_plan import FULL, JOBS, Job, verify

CLASSIFIER = Path(__file__).resolve().parents[1] / ".github/scripts/classify-changes.sh"
STORAGE = {"go", "storage"}
FRONTEND = {"go", "frontend", "live"}


@pytest.fixture
def repository(tmp_path: Path) -> Path:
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
    ("before", "changes", "full_ci"),
    [
        pytest.param(
            {"README.md": "[Report](docs/evidence/summary report.json)\n"},
            {"docs/evidence/summary report.json": '{"file":"summary report.json"}\n'},
            False,
            id="documentation-only",
        ),
        pytest.param(
            {"docs/reference/example.json": "{}\n"},
            {"docs/reference/example.json": None, "docs/reference/renamed.json": "{}\n"},
            False,
            id="rename-documentation",
        ),
        pytest.param(
            {"scripts/read.py": 'Path("docs") / "data.json"\n', "docs/data.json": "{}\n"},
            {"docs/data.json": None},
            True,
            id="delete-program-input",
        ),
        pytest.param(
            {"scripts/read.py": 'Path("docs/new-data.json")\n'},
            {"docs/new-data.json": "{}\n"},
            True,
            id="add-program-input",
        ),
        pytest.param(
            {"Makefile": "validate: docs/make-input.json\n"},
            {"docs/make-input.json": "{}\n"},
            True,
            id="make-input",
        ),
        pytest.param(
            {"docs/project-status.json": '{"evidence_ref":"docs/evidence/receipt.json"}\n'},
            {"docs/evidence/receipt.json": "{}\n"},
            True,
            id="status-evidence-input",
        ),
        pytest.param(
            {"docs/input.json": "{}\n", "docs/manifest.json": '{"input":"input.json"}\n'},
            {"docs/input.json": None, "docs/manifest.json": "{}\n"},
            True,
            id="reference-in-base-only",
        ),
        *[
            pytest.param({}, {path: "{}\n"}, True, id=path)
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
            True,
            id="mixed-code-and-docs",
        ),
    ],
)
def test_ci_classifies_changed_json(
    repository: Path, before: dict[str, str | None], changes: dict[str, str | None], full_ci: bool
) -> None:
    base = commit(repository, {"README.md": "# Test\n", **before})
    commit(repository, changes)

    result = classify(repository, base)
    assert set(json.loads(result["plan"])) == (FULL if full_ci else set())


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
        (("web/app/page.tsx",), {"frontend"}, False, False),
        (("web/lib/api.ts",), FRONTEND, False, False),
        (("python/football/tests/test_elo.py",), {"python"}, False, False),
        (("python/football/src/football/forecasting/dixon_coles.py",), {"python"}, False, True),
        (
            ("python/football/src/football/product/domain.py",),
            FRONTEND | STORAGE | {"python"},
            False,
            True,
        ),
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
        (("go/api/internal/app/list_test.go",), STORAGE, True, False),
        (("go/api/internal/app/http_limits.go",), {"go", "go-serving"}, True, False),
        ((".golangci.yml",), {"go"}, True, False),
        (("go/api/internal/app/admin_backup.go",), FULL, True, True),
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
        (("go/api/internal/app/list.go",), FRONTEND | STORAGE, True, False),
        (("rust/simulation/src/lib.rs",), {"rust"}, False, False),
        (("infrastructure/migrations/999999_change.sql",), FULL, True, True),
        (("scripts/prepare_release.sh",), FULL, True, True),
        (("docs/project-status.json",), FULL, True, True),
        (("docs/a b.md", "docs/unreferenced.json"), set(), False, False),
        (
            ("web/app/page.tsx", "python/football/tests/test_elo.py"),
            {"frontend", "python"},
            False,
            False,
        ),
        (("schemas/contracts/request.json", "web/app/page.tsx"), FULL, True, True),
        (("unclassified.txt",), FULL, True, True),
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
    assert verify(job_results(result), event)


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
    assert not verify(needs, "pull_request")


def test_invalid_skip_or_main_plan_fails(repository: Path) -> None:
    base = commit(repository, {"README.md": "# Test\n"})
    outputs = classify(repository, base)
    needs = job_results(outputs)
    assert verify(needs, "pull_request")
    with pytest.raises(ValueError, match="missing required jobs"):
        verify(needs, "push")
    needs["python"]["result"] = "success"
    assert not verify(needs, "pull_request")


ROOT = Path(__file__).resolve().parents[1]
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")
RELEASE_AGENT = {"python", "go", "storage"}
GO_BINARIES = {"go", "storage", "frontend", "live"}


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
        pytest.param(PR_317, FULL, True, "migrations", id="pr-317"),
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
                "scripts/ci_performance.py",
                "scripts/check_docs.py",
                "scripts/dev.sh",
                "scripts/doctor.sh",
                "scripts/verify_pretraining_snapshot.py",
                "scripts/benchmark_admin_reads.py",
            )
        ],
        pytest.param(
            ("scripts/release_agent.py", "web/app/page.tsx"),
            RELEASE_AGENT | {"frontend"},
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
            FULL,
            True,
            "ci-or-operations",
            id="mixed-research-and-backup",
        ),
        *[
            pytest.param((path,), FULL, True, "ci-or-operations", id=path)
            for path in (
                # Called by Go, deployment, CI or scheduled refresh, or a new
                # or unlisted script.
                "scripts/manual_backup.py",
                "scripts/backup_recovery.py",
                "scripts/recovery_scope.py",
                "scripts/capture_architecture_v2_baseline.py",
                "scripts/release_environment.py",
                "scripts/release_backup_store.py",
                "scripts/release_schema_guard.py",
                "scripts/foundation_release.py",
                "scripts/prepare_release.sh",
                "scripts/start_release.sh",
                "scripts/release_service.sh",
                "scripts/run_release_agent.sh",
                "scripts/mvp-refresh.sh",
                "scripts/check_ci_plan.py",
                "scripts/integration.sh",
                "scripts/storage-integration.sh",
                "scripts/storage-integration-tests.txt",
                "scripts/toolchain.sh",
                "scripts/install_restic.py",
                "scripts/rehearse_pitr.sh",
                "scripts/check-migrations-current.sh",
                "scripts/identity/apply-identity-backlog.sh",
                "scripts/p02/preservation.sql",
                "scripts/__init__.py",
                "scripts/operating_services.py",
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
            edit_makefile("--ignore=tests/integration\n", "--ignore=tests/integration -q\n"),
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
            edit_makefile("cd go/api && go test ./...", "cd go/api && go test -count=1 ./..."),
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
            edit_makefile("cd web && pnpm build", "cd web && pnpm build --no-lint"),
            {"frontend"},
            False,
            id="frontend-recipe",
        ),
        pytest.param(
            edit_makefile("cd web && pnpm build", "cd web && pnpm build --no-lint").replace(
                "cargo test --workspace", "cargo test --locked --workspace"
            ),
            {"frontend", "rust"},
            False,
            id="mixed-targets",
        ),
        pytest.param(
            edit_makefile("codex-sol:\n", "# Cheapest model.\ncodex-sol:\n"),
            {"python"},
            False,
            id="comment-only",
        ),
        pytest.param(
            edit_makefile(".PHONY: bootstrap ", ".PHONY: codex-sol bootstrap "),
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
            edit_makefile(
                "@sh -n scripts/rehearse_pitr.sh", "@sh -n scripts/rehearse_pitr.sh scripts/x.sh"
            ),
            FULL,
            True,
            id="ci-shell-lint",
        ),
        pytest.param(
            edit_makefile(
                "serving) ./scripts/integration.sh serving ;;",
                "serving) ./scripts/integration.sh serving -v ;;",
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
    commit(repository, {"Makefile": "codex-sol:\n\tcodex\n"})
    result = classify(repository, base)
    assert set(json.loads(result["plan"])) == FULL
    assert result["reason"] == "makefile-shared"


def test_unusable_makefile_classifier_runs_full_ci(repository: Path, tmp_path_factory) -> None:
    copy = tmp_path_factory.mktemp("classifier")
    (copy / "classify-changes.sh").write_text(CLASSIFIER.read_text(encoding="utf-8"))
    (copy / "classify_makefile.py").write_text("raise SystemExit(3)\n")
    base = commit(repository, {"Makefile": MAKEFILE})
    commit(
        repository,
        {"Makefile": MAKEFILE.replace("cargo test --workspace", "cargo test -q --workspace")},
    )
    output = subprocess.check_output(
        ["bash", copy / "classify-changes.sh", base, "pr"], cwd=repository, text=True
    )
    result = dict(line.split("=", 1) for line in output.splitlines())
    assert set(json.loads(result["plan"])) == FULL
    assert result["reason"] == "uncertain-makefile"


@pytest.mark.parametrize("paths", [PR_338, ("Makefile",)])
def test_main_push_still_runs_full_ci(repository: Path, paths: tuple[str, ...]) -> None:
    base = commit(repository, {"Makefile": MAKEFILE})
    changes = {path: "fixture\n" for path in paths if path != "Makefile"}
    if "Makefile" in paths:
        changes["Makefile"] = MAKEFILE.replace(
            "codex -m gpt-5.6-sol", "codex -m gpt-5.6-sol --quiet"
        )
    commit(repository, changes)
    result = classify(repository, base, "main")
    assert set(json.loads(result["plan"])) == FULL
    assert verify(job_results(result), "push")


def test_release_agent_plan_requires_storage_result(repository: Path) -> None:
    base = commit(repository, {"README.md": "# Test\n"})
    commit(repository, dict.fromkeys(PR_338, "fixture\n"))
    needs = job_results(classify(repository, base))
    assert verify(needs, "pull_request")
    needs["storage"]["result"] = "skipped"
    assert not verify(needs, "pull_request")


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
    reached: set[str] = set()
    for path in files:
        reached |= script_references((ROOT / path).read_text(errors="ignore"), names)
    pending = list(reached)
    while pending:
        text = (ROOT / pending.pop()).read_text(errors="ignore")
        for found in script_references(text, names) - reached:
            reached.add(found)
            pending.append(found)
    return reached


def test_runtime_scripts_keep_integration_checks(repository: Path) -> None:
    reached = runtime_scripts()
    assert "scripts/manual_backup.py" in reached
    assert "scripts/release_agent.py" in reached
    base = commit(repository, {"README.md": "# Test\n"})
    for path in sorted(reached):
        subprocess.run(["git", "checkout", "-q", "--detach", base], cwd=repository, check=True)
        commit(repository, {path: "fixture\n"})
        plan = set(json.loads(classify(repository, base)["plan"]))
        assert plan == FULL or {"storage", "go", "python"} <= plan, path
