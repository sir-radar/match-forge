"""Issue #450: a migration cannot be delivered with a weaker effect than its SQL.

These tests drive the generator, the shared release classifier and the local
`make migration-safety-check` wrapper on throwaway Git repositories only.
"""

import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest

from scripts import migration_safety, new_migration
from scripts.release_risk import check_migrations

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 11, 21, 12, 0, tzinfo=dt.UTC)
FIRST = "infrastructure/migrations/20261121100000_first.sql"
MANIFEST = "scripts/storage-integration-tests.txt"


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "--allow-empty", "-m", "test")
    return git(root, "rev-parse", "HEAD")


def write(root: Path, path: str, contents: str) -> Path:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(contents)
    return target


def declared(
    effect: str, sql: str, reason: str = "Reviewed against the SQL.", **extra: object
) -> str:
    header = {"effect": effect, "previous_build_compatible": True, "reason": reason, **extra}
    return f"-- matchforge-release: {json.dumps(header)}\n-- +goose Up\n{sql}\n-- +goose Down\n"


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "config", "user.name", "Migration Safety Test")
    git(tmp_path, "config", "user.email", "migrations@example.invalid")
    write(tmp_path, FIRST, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.t (id int);"))
    base = commit(tmp_path)
    git(tmp_path, "update-ref", "refs/remotes/origin/main", base)
    return tmp_path, base


def generate(root: Path, sql: str | None = None) -> Path:
    """Create a migration exactly as `make migration-new` does, then add Up SQL."""
    path = new_migration.create(root / "infrastructure/migrations", "change", NOW)
    if sql is not None:
        path.write_text(path.read_text().replace("-- +goose Up\n", f"-- +goose Up\n{sql}\n"))
    return path


def problems(root: Path, base: str) -> list[str]:
    return [p["message"] for p in check_migrations(root, base, commit(root), now=NOW)["problems"]]


def test_generated_template_is_unclassified_and_claims_no_compatibility(tmp_path: Path) -> None:
    text = new_migration.create(tmp_path, "x", NOW).read_text()
    header = json.loads(text.splitlines()[0].split(":", 1)[1])
    assert header["effect"] == "UNCLASSIFIED"
    assert header["previous_build_compatible"] is None
    assert "ADDITIVE_MIGRATION" not in text and "true" not in text


@pytest.mark.parametrize("sql", [None, "CREATE TABLE football.audit (id int);"])
def test_unedited_generated_placeholder_never_passes(
    repo: tuple[Path, str], sql: str | None
) -> None:
    root, base = repo
    generate(root, sql)
    found = problems(root, base)
    assert len(found) == 1 and "UNCLASSIFIED" in found[0]


def test_placeholder_reason_is_refused_even_with_a_real_effect(repo: tuple[Path, str]) -> None:
    root, base = repo
    path = generate(root)
    for reason in ("TODO: classify later", "<what changes and why>"):
        path.write_text(declared("ADDITIVE_MIGRATION", "CREATE TABLE football.a (id int);", reason))
        assert "placeholder" in problems(root, base)[0]


def test_justified_additive_migration_passes(repo: tuple[Path, str]) -> None:
    root, base = repo
    generate(root).write_text(
        declared("ADDITIVE_MIGRATION", "CREATE TABLE football.audit (id int);")
    )
    assert problems(root, base) == []


@pytest.mark.parametrize(
    ("sql", "evidence"),
    [
        # The PR #432 / issue #448 shape: "adds columns" yet restricts writes.
        (
            "ALTER TABLE football.t\n"
            "    ADD COLUMN publication jsonb CHECK (jsonb_typeof(publication) = 'object'),\n"
            "    ADD COLUMN operational_error boolean NOT NULL DEFAULT false;",
            "Column constraint restricts future writes",
        ),
        ("ALTER TABLE football.t ADD CONSTRAINT c CHECK (id > 0);", "restricts future writes"),
        (
            "CREATE TRIGGER t BEFORE INSERT ON football.t FOR EACH ROW EXECUTE FUNCTION f();",
            "Trigger changes future write behaviour",
        ),
        ("ALTER TABLE football.t ALTER COLUMN id SET DEFAULT 0;", "Column default"),
        ("UPDATE football.t SET id = 1;", "changes rows while migrating"),
    ],
)
def test_misdeclared_additive_migration_fails_with_the_sql_evidence(
    repo: tuple[Path, str], sql: str, evidence: str
) -> None:
    root, base = repo
    generate(root).write_text(declared("ADDITIVE_MIGRATION", sql))
    found = problems(root, base)
    assert len(found) == 1
    assert "Declared ADDITIVE_MIGRATION understates detected" in found[0]
    assert evidence in found[0]


def test_behavior_change_passes_only_with_its_registered_integration_test(
    repo: tuple[Path, str],
) -> None:
    root, base = repo
    path = generate(root)
    path.write_text(
        declared("BEHAVIOR_CHANGE", "ALTER TABLE football.t ADD CONSTRAINT c CHECK (id > 0);")
    )
    test = f"tests/integration/test_migration_{path.name.split('_', 1)[0]}.py"
    assert test in problems(root, base)[0]
    write(root, test, "def test_previous_build_writes_still_succeed():\n    assert True\n")
    assert test in problems(root, base)[0]  # unregistered test is not enough
    write(root, MANIFEST, f"storage {test}\n")
    assert problems(root, base) == []


def test_history_edits_out_of_order_and_unsupported_sql_are_still_refused(
    repo: tuple[Path, str],
) -> None:
    root, base = repo
    write(root, FIRST, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.t (id bigint);"))
    assert "never edit an applied migration" in problems(root, base)[0]
    git(root, "reset", "--quiet", "--hard", base)
    write(
        root,
        "infrastructure/migrations/20261121090000_late.sql",
        declared("ADDITIVE_MIGRATION", "CREATE TABLE football.late (id int);"),
    )
    assert "sorts before" in problems(root, base)[0]
    git(root, "reset", "--quiet", "--hard", base)
    write(root, "infrastructure/migrations/20261121110000_x.sql", "SELECT 1;\n")
    assert "could not be isolated" in problems(root, base)[0]


def test_local_check_defaults_to_the_fork_point_and_reports(
    repo: tuple[Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    root, base = repo
    generate(root).write_text(declared("ADDITIVE_MIGRATION", "UPDATE football.t SET id = 1;"))
    head = commit(root)
    assert migration_safety.comparison(root, None, None) == (base, head)
    assert migration_safety.run(root, None, None) == 1
    assert "FAIL" in capsys.readouterr().out


def test_local_check_refuses_uncommitted_sql_and_unknown_refs(
    repo: tuple[Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = repo
    generate(root, "CREATE TABLE football.audit (id int);")
    assert migration_safety.run(root, None, None) == 2
    assert "Commit these first" in capsys.readouterr().err
    assert migration_safety.run(root, "no-such-ref", "HEAD") == 2
    assert "not a commit" in capsys.readouterr().err


def test_local_check_requires_the_branch_to_contain_current_main_migrations(
    repo: tuple[Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    root, base = repo
    write(
        root,
        "infrastructure/migrations/20261121103000_main.sql",
        declared("ADDITIVE_MIGRATION", "CREATE TABLE football.m (id int);"),
    )
    git(root, "update-ref", "refs/remotes/origin/main", commit(root))
    git(root, "reset", "--quiet", "--hard", base)
    assert migration_safety.run(root, None, None) == 2
    assert "20261121103000" in capsys.readouterr().err


def test_local_check_passes_a_correct_branch(
    repo: tuple[Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = repo
    generate(root).write_text(
        declared("ADDITIVE_MIGRATION", "CREATE TABLE football.audit (id int);")
    )
    commit(root)
    assert migration_safety.run(root, None, None) == 0
    assert "PASSED: 1 new migration(s)" in capsys.readouterr().out


def test_make_target_reuses_the_release_classifier_in_the_locked_runtime() -> None:
    makefile = (ROOT / "Makefile").read_text().splitlines()
    recipe = makefile[makefile.index("migration-safety-check:") + 1]
    assert "uv run --locked python -m scripts.migration_safety" in recipe
    assert '"$(BASE)"' in recipe and '"$(HEAD)"' in recipe
    source = (ROOT / "scripts/migration_safety.py").read_text()
    assert "from scripts.release_risk import check_migrations" in source
