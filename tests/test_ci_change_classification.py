import json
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
