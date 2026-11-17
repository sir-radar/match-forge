import json
import subprocess
from pathlib import Path

from scripts.release_risk import classify


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", "test release")
    return git(root, "rev-parse", "HEAD")


def baseline(root: Path) -> str:
    git(root, "init", "--quiet")
    git(root, "config", "user.name", "Release Test")
    git(root, "config", "user.email", "release@example.invalid")
    (root / "readme.txt").write_text("base")
    return commit(root)


def write(root: Path, path: str, contents: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(contents)


def test_runtime_effects_must_be_reviewed_at_exact_commits(tmp_path: Path) -> None:
    deployed = baseline(tmp_path)
    route = "web/app/matches/page.tsx"
    handler = "go/api/internal/app/matches.go"
    write(tmp_path, route, "export default async function Page() {return await getMatches()}")
    write(tmp_path, handler, 'pool.Query(ctx, "SELECT * FROM matches")')
    candidate = commit(tmp_path)
    assert classify(tmp_path, deployed, candidate)["risk"] == "UNKNOWN"
    review = {
        "deployed_sha": deployed,
        "candidate_sha": candidate,
        "reference": "review/123",
        "changes": {
            route: {"effect": "READ_ONLY", "reason": "SSR only calls the read route."},
            handler: {"effect": "READ_ONLY", "reason": "Handler only reads existing rows."},
        },
    }
    assert classify(tmp_path, deployed, candidate, review)["risk"] == "LOW"
    write(tmp_path, handler, "startBackfill()")
    assert classify(tmp_path, deployed, commit(tmp_path), review)["risk"] == "UNKNOWN"


def test_additive_and_destructive_migrations_inspect_up_sql(tmp_path: Path) -> None:
    deployed = baseline(tmp_path)
    path = "infrastructure/migrations/202611170001_test.sql"
    write(
        tmp_path,
        path,
        "-- +goose Up\nALTER TABLE football.matches ADD COLUMN note text;\n"
        "-- +goose Down\nALTER TABLE football.matches DROP COLUMN note;",
    )
    candidate = commit(tmp_path)
    assert classify(tmp_path, deployed, candidate)["risk"] == "MODERATE"
    write(
        tmp_path,
        path,
        "-- +goose Up\nTRUNCATE TABLE football.matches;\n-- +goose Down\nSELECT 1;",
    )
    assert classify(tmp_path, deployed, commit(tmp_path))["risk"] == "HIGH"
    write(tmp_path, path, "-- +goose Up\nSELECT perform_backfill();\n-- +goose Down\nSELECT 1;")
    assert classify(tmp_path, deployed, commit(tmp_path))["risk"] == "UNKNOWN"


def test_existing_migration_rewrite_and_unreviewed_paths_block(tmp_path: Path) -> None:
    baseline(tmp_path)
    path = "infrastructure/migrations/202611170001_test.sql"
    write(tmp_path, path, "-- +goose Up\nSELECT 1;")
    deployed = commit(tmp_path)
    write(tmp_path, path, "-- +goose Up\nSELECT 2;")
    assert classify(tmp_path, deployed, commit(tmp_path))["risk"] == "UNKNOWN"


def test_review_marks_bulk_backfill_high(tmp_path: Path) -> None:
    deployed = baseline(tmp_path)
    path = "scripts/backfill.py"
    write(tmp_path, path, "rewrite_canonical_identities()")
    candidate = commit(tmp_path)
    assert (
        classify(
            tmp_path,
            deployed,
            candidate,
            {
                "deployed_sha": deployed,
                "candidate_sha": candidate,
                "reference": "review/124",
                "changes": {path: {"effect": "DATA_MUTATION", "reason": "Bulk identity rewrite."}},
            },
        )["risk"]
        == "HIGH"
    )


def declared(effect: str, sql: str, **extra: object) -> str:
    header = {"effect": effect, "previous_build_compatible": True, "reason": "Reviewed.", **extra}
    header_line = f"-- matchforge-release: {json.dumps(header)}\n"
    return f"{header_line}-- +goose Up\n{sql}\n-- +goose Down\nSELECT 1;\n"


def test_reviewed_migration_declarations_cannot_understate_sql(tmp_path: Path) -> None:
    deployed = baseline(tmp_path)
    path = "infrastructure/migrations/202611170001_test.sql"
    write(tmp_path, path, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.t (id int);"))
    result = classify(tmp_path, deployed, commit(tmp_path))
    assert result["risk"] == "MODERATE"
    assert result["migration_effects"]["202611170001"]["effect"] == "ADDITIVE_MIGRATION"
    write(tmp_path, path, declared("ADDITIVE_MIGRATION", "UPDATE football.t SET id = 1;"))
    assert classify(tmp_path, deployed, commit(tmp_path))["risk"] == "UNKNOWN"
    write(tmp_path, path, declared("DATA_MUTATION", "UPDATE football.t SET id = 1;"))
    result = classify(tmp_path, deployed, commit(tmp_path))
    assert (
        result["risk"] == "HIGH"
        and result["migration_effects"]["202611170001"]["effect"] == "DATA_MUTATION"
    )
    write(tmp_path, path, declared("DESTRUCTIVE", "DROP TABLE football.t;"))
    assert classify(tmp_path, deployed, commit(tmp_path))["risk"] == "UNKNOWN"
    write(tmp_path, path, declared("DESTRUCTIVE", "DROP TABLE football.t;", irreversible=True))
    assert classify(tmp_path, deployed, commit(tmp_path))["risk"] == "HIGH"
    write(tmp_path, path, "-- +goose Up\nTRUNCATE football.t;\n-- +goose Down\nSELECT 1;")
    assert (
        classify(tmp_path, deployed, commit(tmp_path))["migration_effects"]["202611170001"] is None
    )
