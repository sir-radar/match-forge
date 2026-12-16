import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest

from scripts import new_migration, release_risk
from scripts.release_risk import check_migrations, classify
from scripts.release_sql import analyze

ROOT = Path(__file__).resolve().parents[1]
LEGACY = "infrastructure/migrations/202611200700_legacy_head.sql"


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
    # Undeclared data-changing SQL is rejected outright.
    assert classify(tmp_path, deployed, commit(tmp_path))["risk"] == "UNKNOWN"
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
    result = classify(tmp_path, deployed, commit(tmp_path))
    assert result["risk"] == "UNKNOWN"
    assert result["migration_effects"]["202611170001"] is None
    write(tmp_path, path, declared("DATA_MUTATION", "DROP TABLE football.t;"))
    result = classify(tmp_path, deployed, commit(tmp_path))
    assert result["risk"] == "UNKNOWN"
    assert "understates detected DESTRUCTIVE" in result["changes"][0]["reason"]


PR_310 = "infrastructure/migrations/202611200300_mapping_seen_noop_enqueue.sql"


def up_section(text: str) -> str:
    return text.split("-- +goose Up\n", 1)[1].split("\n-- +goose Down\n", 1)[0]


def test_pr_310_trigger_migration_is_behaviour_change_not_executed_dml() -> None:
    analysis = analyze(up_section((ROOT / PR_310).read_text()))
    assert analysis.effect == "BEHAVIOR_CHANGE"
    assert not analysis.immediate_data_change
    assert analysis.runtime_behavior_change
    assert len(analysis.findings) == 7
    assert all("Trigger" in f.reason for f in analysis.findings)


def test_pr_310_migration_with_accurate_declaration_needs_only_checksum(tmp_path: Path) -> None:
    deployed = baseline(tmp_path)
    original = (ROOT / PR_310).read_text()
    header, rest = original.split("\n", 1)
    assert header.startswith("-- matchforge-release:")
    path = "infrastructure/migrations/202611200300_test.sql"
    write(tmp_path, path, rest)  # the merged migration body without its declaration
    result = classify(tmp_path, deployed, commit(tmp_path))
    assert result["risk"] == "UNKNOWN"
    assert "detected BEHAVIOR_CHANGE" in result["changes"][0]["reason"]
    accurate = json.dumps(
        {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": True, "reason": "Guards."}
    )
    write(tmp_path, path, f"-- matchforge-release: {accurate}\n{rest}")
    result = classify(tmp_path, deployed, commit(tmp_path))
    assert result["risk"] == "MODERATE"
    assert result["migration_effects"]["202611200300"]["effect"] == "BEHAVIOR_CHANGE"
    # The merged file's over-declaration is still honoured: more protection, never less.
    write(tmp_path, path, original)
    result = classify(tmp_path, deployed, commit(tmp_path))
    assert result["risk"] == "HIGH"
    analysis = result["changes"][0]["analysis"]
    assert analysis["detected_effect"] == "BEHAVIOR_CHANGE"
    assert analysis["immediate_data_change"] is False


@pytest.mark.parametrize(
    ("sql", "effect"),
    [
        (
            "CREATE TABLE football.t (id int PRIMARY KEY, note text DEFAULT 'x');",
            "ADDITIVE_MIGRATION",
        ),
        ("CREATE INDEX CONCURRENTLY t_note ON football.t (note);", "ADDITIVE_MIGRATION"),
        ("ALTER TABLE football.t ADD COLUMN n int;", "ADDITIVE_MIGRATION"),
        ("ALTER TYPE football.kind ADD VALUE 'NEW';", "ADDITIVE_MIGRATION"),
        ("COMMENT ON TABLE football.t IS 'DELETE FROM football.t';", "ADDITIVE_MIGRATION"),
        ("SELECT 1;", "ADDITIVE_MIGRATION"),
        (
            "CREATE TRIGGER t AFTER INSERT OR UPDATE OR DELETE ON football.t"
            " FOR EACH ROW EXECUTE FUNCTION football.f();",
            "BEHAVIOR_CHANGE",
        ),
        (
            "CREATE OR REPLACE FUNCTION football.f() RETURNS trigger LANGUAGE plpgsql AS $$\n"
            "BEGIN INSERT INTO football.q VALUES (NEW.id); RETURN NEW; END $$;",
            "BEHAVIOR_CHANGE",
        ),
        (
            "CREATE PROCEDURE football.p() LANGUAGE sql AS $p$ DELETE FROM football.q; $p$;",
            "BEHAVIOR_CHANGE",
        ),
        ("ALTER TABLE football.t ADD CONSTRAINT c CHECK (id > 0) NOT VALID;", "BEHAVIOR_CHANGE"),
        ("ALTER TABLE football.t ALTER COLUMN note SET NOT NULL;", "BEHAVIOR_CHANGE"),
        (
            "ALTER TABLE football.t ADD COLUMN d timestamptz NOT NULL DEFAULT now();",
            "BEHAVIOR_CHANGE",
        ),
        ("DROP TRIGGER t ON football.t;", "BEHAVIOR_CHANGE"),
        ("ALTER TABLE football.t DISABLE TRIGGER t;", "BEHAVIOR_CHANGE"),
        ("CREATE OR REPLACE VIEW football.v AS SELECT id FROM football.t;", "BEHAVIOR_CHANGE"),
        ("UPDATE football.t SET note = 'x' WHERE id = 1;", "DATA_MUTATION"),
        ("INSERT INTO football.t (id) VALUES (1);", "DATA_MUTATION"),
        ("DELETE FROM football.t WHERE id = 1;", "DATA_MUTATION"),
        ("WITH moved AS (DELETE FROM football.t RETURNING id) SELECT 1;", "DATA_MUTATION"),
        ("SELECT football.enqueue_refresh(id) FROM football.t;", "DATA_MUTATION"),
        ("DO $$ BEGIN PERFORM football.backfill(); END $$;", "DATA_MUTATION"),
        ("CALL football.backfill();", "DATA_MUTATION"),
        ("ALTER TABLE football.t ALTER COLUMN id TYPE bigint;", "DATA_MUTATION"),
        ("ALTER TABLE football.t ADD COLUMN u uuid DEFAULT gen_random_uuid();", "DATA_MUTATION"),
        ("CREATE TABLE football.c AS SELECT * FROM football.t;", "DATA_MUTATION"),
        ("CREATE MATERIALIZED VIEW football.m AS SELECT * FROM football.t;", "DATA_MUTATION"),
        ("ALTER SEQUENCE football.s RESTART WITH 1;", "DATA_MUTATION"),
        ("FROBNICATE football.t;", "DATA_MUTATION"),
        (
            "CREATE FUNCTION football.f(t text) RETURNS void LANGUAGE plpgsql AS $$\n"
            "BEGIN EXECUTE format('DELETE FROM %I', t); END $$;",
            "DATA_MUTATION",
        ),
        (
            "CREATE FUNCTION football.f() RETURNS void LANGUAGE plpgsql AS $$\n"
            "BEGIN TRUNCATE football.q; END $$;",
            "DATA_MUTATION",
        ),
        ("DROP TABLE football.t;", "DESTRUCTIVE"),
        ("ALTER TABLE football.t DROP COLUMN note;", "DESTRUCTIVE"),
        ("DROP FUNCTION football.f() CASCADE;", "DESTRUCTIVE"),
        ("TRUNCATE football.t;", "DESTRUCTIVE"),
        ("DELETE FROM football.t;", "DESTRUCTIVE"),
        ("DO $$ BEGIN DROP TABLE football.t; END $$;", "DESTRUCTIVE"),
    ],
)
def test_sql_effects(sql: str, effect: str) -> None:
    assert analyze(sql).effect == effect


def test_hidden_mutations_inside_quotes_comments_and_bodies() -> None:
    # DML words in comments, strings and identifiers are not statements...
    assert analyze('-- DELETE FROM t;\n/* UPDATE t */ CREATE TABLE "delete" (id int);').effect == (
        "ADDITIVE_MIGRATION"
    )
    # ...but a statement after a string containing a semicolon is still seen.
    assert analyze("COMMENT ON TABLE t IS 'a; b'; DELETE FROM t;").effect == "DESTRUCTIVE"
    # Nested dollar quotes and E-strings do not hide the outer statement.
    sql = (
        "CREATE FUNCTION f() RETURNS text AS $o$ SELECT $i$;$i$ $o$ LANGUAGE sql;"
        " UPDATE t SET a=E'it\\'s; x'"
    )
    assert analyze(sql).effect == "DATA_MUTATION"
    assert analyze("ALTER SYSTEM SET work_mem = '1GB';").unsupported


def test_unterminated_sql_fails_closed(tmp_path: Path) -> None:
    deployed = baseline(tmp_path)
    path = "infrastructure/migrations/202611170001_test.sql"
    write(tmp_path, path, declared("BEHAVIOR_CHANGE", "CREATE FUNCTION f() AS $$ SELECT 1;"))
    result = classify(tmp_path, deployed, commit(tmp_path))
    assert result["risk"] == "UNKNOWN"
    assert "could not be parsed" in result["changes"][0]["reason"]


@pytest.mark.parametrize(
    ("header", "message"),
    [
        ('{"effect": "SAFE", "previous_build_compatible": true, "reason": "x"}', "effect must be"),
        ('{"effect": "BEHAVIOR_CHANGE", "reason": "x"}', "previous_build_compatible"),
        (
            '{"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": " "}',
            "reason",
        ),
        (
            '{"effect": "DESTRUCTIVE", "previous_build_compatible": false, "reason": "x"}',
            "irreversible",
        ),
        (
            '{"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true,'
            ' "reason": "x", "x": 1}',
            "Unknown",
        ),
        ('{"effect": "BEHAVIOR_CHANGE",', "Invalid"),
    ],
)
def test_invalid_declarations_name_the_correction(
    tmp_path: Path, header: str, message: str
) -> None:
    deployed = baseline(tmp_path)
    path = "infrastructure/migrations/202611170001_test.sql"
    write(tmp_path, path, f"-- matchforge-release: {header}\n-- +goose Up\nDROP TRIGGER t ON x;\n")
    reason = classify(tmp_path, deployed, commit(tmp_path))["changes"][0]["reason"]
    assert message in reason


def test_ci_check_rejects_then_accepts_after_correction(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(
        tmp_path,
        "infrastructure/migrations/202611170001_first.sql",
        declared("ADDITIVE_MIGRATION", "CREATE TABLE football.t (id int);"),
    )
    base = commit(tmp_path)
    path = "infrastructure/migrations/202611170002_backfill.sql"
    write(tmp_path, path, "-- +goose Up\nUPDATE football.t SET id = 1;\n")
    head = commit(tmp_path)
    problems = check_migrations(tmp_path, base, head)["problems"]
    assert [p["path"] for p in problems] == [path]
    assert "detected DATA_MUTATION (line 2" in problems[0]["message"]
    assert '"effect": "DATA_MUTATION"' in problems[0]["message"]
    assert problems[0]["line"] == 2
    write(tmp_path, path, declared("DATA_MUTATION", "UPDATE football.t SET id = 1;"))
    result = check_migrations(tmp_path, base, commit(tmp_path))
    assert result["problems"] == []
    assert result["accepted"][0]["backup"] == "VERIFIED_RESTORE"


def test_ci_check_rejects_history_edits_ordering_and_duplicates(tmp_path: Path) -> None:
    baseline(tmp_path)
    first = "infrastructure/migrations/202611170005_first.sql"
    write(tmp_path, first, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.t (id int);"))
    base = commit(tmp_path)
    write(tmp_path, first, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.u (id int);"))
    problems = check_migrations(tmp_path, base, commit(tmp_path))["problems"]
    assert "never edit an applied migration" in problems[0]["message"]
    git(tmp_path, "checkout", "--quiet", base, "--", first)
    early = "infrastructure/migrations/202611170001_early.sql"
    write(tmp_path, early, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.e (id int);"))
    problems = check_migrations(tmp_path, base, commit(tmp_path))["problems"]
    assert problems[0]["path"] == early and "sorts before" in problems[0]["message"]
    (tmp_path / early).unlink()
    write(
        tmp_path,
        "infrastructure/migrations/202611170005_twin.sql",
        declared("ADDITIVE_MIGRATION", "SELECT 1;"),
    )
    problems = check_migrations(tmp_path, base, commit(tmp_path))["problems"]
    assert "Duplicate" in problems[0]["message"]


@pytest.mark.parametrize(
    ("effect", "sql"),
    [
        ("BEHAVIOR_CHANGE", "DROP TRIGGER t ON football.t;"),
        ("BEHAVIOR_CHANGE", "CREATE PROCEDURE p() LANGUAGE sql AS $$ SELECT 1 $$;"),
        ("DATA_MUTATION", "DROP TRIGGER t ON football.t; UPDATE football.t SET id=1;"),
    ],
)
def test_ci_requires_committed_behavior_test_in_storage_shard(
    tmp_path: Path, effect: str, sql: str
) -> None:
    base = baseline(tmp_path)
    migration = "infrastructure/migrations/202611170001_test.sql"
    test_file = "tests/integration/test_migration_202611170001.py"
    manifest = "scripts/storage-integration-tests.txt"
    write(tmp_path, migration, declared(effect, sql))
    write(tmp_path, test_file, "def test_runtime_behavior():\n    assert True\n")
    assert test_file in check_migrations(tmp_path, base, commit(tmp_path))["problems"][0]["message"]
    write(tmp_path, manifest, f"live {test_file}\n")
    assert check_migrations(tmp_path, base, commit(tmp_path))["problems"]
    write(tmp_path, manifest, f"critical {test_file}\nlive {test_file}\n")
    assert check_migrations(tmp_path, base, commit(tmp_path))["problems"]
    write(tmp_path, manifest, f"critical {test_file}\n")
    assert check_migrations(tmp_path, base, commit(tmp_path))["problems"] == []
    (tmp_path / test_file).unlink()
    (tmp_path / test_file).symlink_to("other_test.py")
    assert check_migrations(tmp_path, base, commit(tmp_path))["problems"]


def test_ci_check_ignores_documentation_and_code(tmp_path: Path) -> None:
    base = baseline(tmp_path)
    write(tmp_path, "docs/guide.md", "DROP TABLE everything;")
    write(tmp_path, "go/api/x.go", 'const q = "DELETE FROM t"')
    result = check_migrations(tmp_path, base, commit(tmp_path))
    assert result == {"problems": [], "accepted": [], "added_migrations": []}


def test_ci_check_does_not_recheck_already_merged_migrations() -> None:
    """A previously accepted trigger change would need a runtime test if proposed now."""
    head = git(ROOT, "rev-parse", "HEAD")
    first = git(ROOT, "log", "--diff-filter=A", "--format=%H", "-1", "--", PR_310)
    if not first or git(ROOT, "rev-parse", "--is-shallow-repository") == "true":
        pytest.skip("Full history is unavailable.")
    problems = check_migrations(ROOT, f"{first}^", first)["problems"]
    assert [problem["path"] for problem in problems] == [PR_310]
    assert "tests/integration/test_migration_202611200300.py" in problems[0]["message"]
    assert check_migrations(ROOT, head, head)["problems"] == []


def test_main_migration_202611200310_is_a_behaviour_change() -> None:
    path = ROOT / "infrastructure/migrations/202611200310_legacy_external_context_identity_wake.sql"
    analysis = analyze(up_section(path.read_text()))
    assert analysis.effect == "BEHAVIOR_CHANGE" and not analysis.immediate_data_change


NOW = dt.datetime(2026, 11, 18, 12, 0, tzinfo=dt.UTC)


def test_ci_check_requires_timestamp_versions_after_the_legacy_head(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, LEGACY, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.t (id int);"))
    base = commit(tmp_path)

    def problems(name: str) -> list[str]:
        path = f"infrastructure/migrations/{name}"
        write(tmp_path, path, declared("ADDITIVE_MIGRATION", "SELECT 1;"))
        found = check_migrations(tmp_path, base, commit(tmp_path), now=NOW)["problems"]
        (tmp_path / path).unlink()
        return [p["message"] for p in found if p["path"] == path]

    assert problems("20261118115959_timestamped.sql") == []
    assert "not a UTC timestamp" in problems("202611210100_hand_picked.sql")[0]
    assert "not a valid UTC timestamp" in problems("20261318000000_bad_month.sql")[0]
    assert "in the future" in problems("20261119000000_tomorrow.sql")[0]
    assert "snake_case" in problems("20261118110000_Bad-Name.sql")[0]
    assert all("make migration-new" in m for m in problems("202611210100_hand_picked.sql"))


def test_future_dated_head_admits_only_its_next_second(tmp_path: Path) -> None:
    """A merged head ahead of the clock must not block every later migration."""
    baseline(tmp_path)
    head = "infrastructure/migrations/20261118180000_merged_ahead.sql"
    write(tmp_path, head, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.t (id int);"))
    base = commit(tmp_path)

    def problems(name: str) -> list[str]:
        path = f"infrastructure/migrations/{name}"
        write(tmp_path, path, declared("ADDITIVE_MIGRATION", "SELECT 1;"))
        found = check_migrations(tmp_path, base, commit(tmp_path), now=NOW)["problems"]
        (tmp_path / path).unlink()
        return [p["message"] for p in found if p["path"] == path]

    assert problems("20261118180001_next_second.sql") == []
    assert "in the future" in problems("20261118180002_skips_ahead.sql")[0]
    assert "in the future" in problems("20261119000000_tomorrow.sql")[0]
    assert "sorts before" in problems("20261118115959_now.sql")[0]


def test_ci_check_rejects_a_timestamp_older_than_the_merged_head(tmp_path: Path) -> None:
    baseline(tmp_path)
    merged = "infrastructure/migrations/20261118110000_merged_first.sql"
    write(tmp_path, merged, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.t (id int);"))
    base = commit(tmp_path)
    late = "infrastructure/migrations/20261118100000_branched_earlier.sql"
    write(tmp_path, late, declared("ADDITIVE_MIGRATION", "SELECT 1;"))
    found = check_migrations(tmp_path, base, commit(tmp_path), now=NOW)["problems"]
    assert [p["path"] for p in found] == [late]
    assert "sorts before" in found[0]["message"] and "make migration-new" in found[0]["message"]


def test_new_migration_uses_the_utc_second_and_never_overwrites(tmp_path: Path) -> None:
    (tmp_path / "202611200700_legacy.sql").write_text("")
    path = new_migration.create(tmp_path, "team_audit", NOW)
    assert path.name == "20261118120000_team_audit.sql"
    assert path.read_text().startswith("-- matchforge-release: ")
    assert "-- +goose Up" in path.read_text()
    # A clock behind the newest timestamp still yields a later version.
    assert new_migration.create(tmp_path, "second", NOW).name == "20261118120001_second.sql"
    with pytest.raises(ValueError, match="snake_case"):
        new_migration.create(tmp_path, "Bad-Name", NOW)


def test_migration_new_target_uses_the_locked_uv_python() -> None:
    """System python3 is 3.9/3.10 on macOS and lacks datetime.UTC; uv pins 3.13."""
    makefile = (ROOT / "Makefile").read_text().splitlines()
    recipe = makefile[makefile.index("migration-new:") + 1]
    assert "uv run --locked python -m scripts.new_migration" in recipe
    assert "$(TOOL_ENV)" in recipe and "python3" not in recipe


def test_new_migration_refuses_an_unsupported_interpreter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(new_migration.sys, "version_info", (3, 10, 6))
    monkeypatch.setattr(new_migration, "MIGRATIONS", tmp_path)
    with pytest.raises(SystemExit, match="make migration-new"):
        new_migration.main()
    assert list(tmp_path.iterdir()) == []


def test_new_migration_versions_are_utc_whatever_the_local_zone(tmp_path: Path) -> None:
    lagos_evening = dt.datetime(2026, 11, 18, 23, 30, 5, tzinfo=dt.timezone(dt.timedelta(hours=1)))
    new_york_evening = dt.datetime(
        2026, 11, 18, 17, 30, 5, tzinfo=dt.timezone(-dt.timedelta(hours=5))
    )
    assert new_migration.next_version(tmp_path, lagos_evening) == 20261118223005
    assert new_migration.next_version(tmp_path, new_york_evening) == 20261118223005


def test_new_migration_versions_stay_unique_and_increasing(tmp_path: Path) -> None:
    (tmp_path / "202611200700_legacy.sql").write_text("")  # 12-digit legacy head
    names = [new_migration.create(tmp_path, f"m{i}", NOW).name for i in range(5)]
    versions = [int(name.split("_", 1)[0]) for name in names]
    assert versions == sorted(set(versions)) and len(versions) == 5
    assert versions[0] == 20261118120000
    # A newest timestamp at the end of a day rolls over to a valid next-day second.
    (tmp_path / "20261118235959_late.sql").write_text("")
    assert new_migration.next_version(tmp_path, NOW) == 20261119000000


def test_generated_migration_passes_ci_once_its_integration_test_is_registered(
    tmp_path: Path,
) -> None:
    baseline(tmp_path)
    write(tmp_path, LEGACY, declared("ADDITIVE_MIGRATION", "CREATE TABLE football.t (id int);"))
    base = commit(tmp_path)
    directory = tmp_path / "infrastructure/migrations"
    path = new_migration.create(directory, "audit_trigger", NOW)
    relative = str(path.relative_to(tmp_path))

    path.write_text(declared("ADDITIVE_MIGRATION", "CREATE TABLE football.audit (id int);"))
    assert check_migrations(tmp_path, base, commit(tmp_path), now=NOW)["problems"] == []

    path.write_text(declared("BEHAVIOR_CHANGE", "DROP TRIGGER t ON football.t;"))
    problems = check_migrations(tmp_path, base, commit(tmp_path), now=NOW)["problems"]
    test = "tests/integration/test_migration_20261118120000.py"
    assert [p["path"] for p in problems] == [relative]
    assert test in problems[0]["message"] and test in new_migration.next_steps(path)

    write(tmp_path, test, "def test_runtime_behavior():\n    assert True\n")
    write(tmp_path, new_migration.INTEGRATION_MANIFEST, f"storage {test}\n")
    assert check_migrations(tmp_path, base, commit(tmp_path), now=NOW)["problems"] == []


# Issue #441: a reviewed, declaration-only correction of a merged but unapplied
# migration passes the pre-merge check; nothing else about history edits changes.
CORRECTED = "infrastructure/migrations/202611170001_registry.sql"
CORRECTED_TEST = "tests/integration/test_migration_202611170001.py"
# Mirrors 20261121221522: a new table, its default row and a runtime trigger.
REGISTRY_SQL = (
    "CREATE TABLE football.s (id int);\nINSERT INTO football.s DEFAULT VALUES;\n"
    "DROP TRIGGER t ON football.s;"
)


def understated_history(root: Path) -> tuple[str, str]:
    """Main holds an understated migration; returns (base, original blob)."""
    baseline(root)
    write(root, CORRECTED_TEST, "def test_runtime_behavior():\n    assert True\n")
    write(root, "scripts/storage-integration-tests.txt", f"critical {CORRECTED_TEST}\n")
    write(root, CORRECTED, declared("ADDITIVE_MIGRATION", REGISTRY_SQL))
    base = commit(root)
    return base, git(root, "rev-parse", f"{base}:{CORRECTED}")


def pin(monkeypatch: pytest.MonkeyPatch, original: str, corrected: str) -> None:
    monkeypatch.setattr(
        release_risk, "DECLARATION_CORRECTIONS", {202611170001: (original, corrected)}
    )


def test_pinned_declaration_correction_passes_the_pr_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, original = understated_history(tmp_path)
    write(tmp_path, CORRECTED, declared("DATA_MUTATION", REGISTRY_SQL))
    head = commit(tmp_path)
    unpinned = check_migrations(tmp_path, base, head)["problems"]
    assert "never edit an applied migration" in unpinned[0]["message"]
    pin(monkeypatch, original, git(tmp_path, "rev-parse", f"{head}:{CORRECTED}"))
    result = check_migrations(tmp_path, base, head)
    assert result["problems"] == []
    assert result["accepted"] == [
        {
            "path": CORRECTED,
            "effect": "DATA_MUTATION",
            "detected_effect": "DATA_MUTATION",
            "previous_build_compatible": True,
            "backup": "VERIFIED_RESTORE",
        }
    ]
    assert result["added_migrations"] == []


def test_release_sql_extracts_target_tables() -> None:
    from scripts import release_sql

    analysis = release_sql.analyze(
        "UPDATE football.fixtures SET status = 'FT' WHERE id = 1;\n"
        "INSERT INTO football.audit_log (msg) VALUES ('ok');\n"
        "CREATE INDEX idx_fixtures_kickoff ON football.fixtures (kickoff_at);\n"
    )
    assert analysis.target_tables == ("football.fixtures", "football.audit_log")
    assert analysis.describe()["target_tables"] == ["football.fixtures", "football.audit_log"]


def test_claims_backfill_migration_has_no_invented_targets() -> None:
    from scripts import release_sql

    sql = (
        (ROOT / "infrastructure/migrations/20261212214649_merged_copy_result_claims.sql")
        .read_text()
        .split("-- +goose Down")[0]
    )
    analysis = release_sql.analyze(sql)
    # Its backfill runs a function, so no table list can be complete.
    assert analysis.target_tables == ()
    assert analysis.immediate_data_change and analysis.target_gaps


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TRIGGER t AFTER INSERT OR UPDATE OF active ON football.a"
        " FOR EACH ROW EXECUTE FUNCTION football.f();",
        "CREATE TRIGGER t AFTER INSERT OR UPDATE ON football.a"
        " FOR EACH ROW EXECUTE FUNCTION football.f();",
        "CREATE TRIGGER t BEFORE UPDATE OR DELETE ON football.a"
        " FOR EACH STATEMENT EXECUTE FUNCTION football.f();",
        "CREATE OR REPLACE TRIGGER t INSTEAD OF UPDATE ON football.v"
        " FOR EACH ROW EXECUTE PROCEDURE football.f();",
        "CREATE CONSTRAINT TRIGGER t AFTER UPDATE OF a, b OR INSERT ON football.a"
        " DEFERRABLE FOR EACH ROW WHEN (OLD.a IS DISTINCT FROM NEW.a)"
        " EXECUTE FUNCTION football.f();",
        "CREATE POLICY p ON football.a FOR UPDATE USING (true);",
        "GRANT INSERT, UPDATE ON football.a TO reader;",
        "CREATE TABLE football.b (a_id bigint REFERENCES football.a (id) ON UPDATE CASCADE);",
    ],
)
def test_update_clauses_are_not_target_tables(sql: str) -> None:
    from scripts import release_sql

    analysis = release_sql.analyze(sql)
    assert analysis.target_tables == () and analysis.target_gaps == ()


@pytest.mark.parametrize(
    ("sql", "tables"),
    [
        ("INSERT INTO football.a (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET id = 2", ["a"]),
        ("UPDATE ONLY football.a AS x SET n = y.n FROM football.b y WHERE y.id = x.id", ["a"]),
        (
            "WITH gone AS (DELETE FROM football.a RETURNING id), kept AS ("
            " UPDATE football.b SET n = 1 RETURNING id)"
            " INSERT INTO football.c (id) SELECT id FROM gone",
            ["a", "b", "c"],
        ),
        ("WITH x AS (SELECT 1) UPDATE football.a SET n = 1", ["a"]),
        (
            "WITH x AS (SELECT id FROM football.b FOR UPDATE OF b) DELETE FROM football.a"
            " USING x WHERE a.id = x.id",
            ["a"],
        ),
        (
            "MERGE INTO football.a USING football.b ON a.id = b.id"
            " WHEN MATCHED THEN UPDATE SET n = b.n",
            ["a"],
        ),
        ('UPDATE "football"."a" SET n = 1', ["a"]),
        ("ALTER TABLE football.a ALTER COLUMN n TYPE bigint", ["a"]),
        ("CREATE TABLE football.n (id int); INSERT INTO football.n SELECT 1", []),
        ("CREATE TEMP TABLE n AS SELECT 1 AS id; UPDATE football.a SET n = 1", ["a"]),
        ("CREATE TABLE IF NOT EXISTS football.a (id int); DELETE FROM football.a WHERE 1=1", ["a"]),
    ],
)
def test_every_written_table_is_a_target(sql: str, tables: list[str]) -> None:
    from scripts import release_sql

    analysis = release_sql.analyze(sql)
    assert sorted(analysis.target_tables) == [f"football.{name}" for name in tables]
    assert analysis.target_gaps == ()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT football.refresh_all();",
        "UPDATE football.a SET n = football.next_value();",
        "ALTER TABLE football.a ADD COLUMN n int DEFAULT football.next_value();",
        "DO $$ BEGIN UPDATE football.a SET n = 1; END $$;",
        "COPY football.a FROM '/tmp/rows';",
        "UPDATE a SET n = 1;",
        'DELETE FROM football."Mixed Case" WHERE true;',
        "SET search_path = other; UPDATE football.a SET n = 1;",
        "TRUNCATE football.a, football.b;",
        "REFRESH MATERIALIZED VIEW football.v;",
    ],
)
def test_unprovable_targets_are_reported_as_gaps(sql: str) -> None:
    from scripts import release_sql

    assert release_sql.analyze(sql).target_gaps


def test_no_repository_migration_targets_a_keyword() -> None:
    from scripts import release_sql

    for path in sorted((ROOT / "infrastructure/migrations").glob("*.sql")):
        analysis = release_sql.analyze(path.read_text().split("-- +goose Down")[0])
        assert all("." in table for table in analysis.target_tables), path.name


def test_pinned_correction_still_obeys_added_migration_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, original = understated_history(tmp_path)
    write(tmp_path, CORRECTED, declared("BEHAVIOR_CHANGE", REGISTRY_SQL))
    head = commit(tmp_path)
    pin(monkeypatch, original, git(tmp_path, "rev-parse", f"{head}:{CORRECTED}"))
    problems = check_migrations(tmp_path, base, head)["problems"]
    assert "understates detected DATA_MUTATION" in problems[0]["message"]
    write(tmp_path, CORRECTED, declared("DATA_MUTATION", REGISTRY_SQL))
    (tmp_path / CORRECTED_TEST).unlink()
    head = commit(tmp_path)
    pin(monkeypatch, original, git(tmp_path, "rev-parse", f"{head}:{CORRECTED}"))
    assert CORRECTED_TEST in check_migrations(tmp_path, base, head)["problems"][0]["message"]


@pytest.mark.parametrize(
    "edit",
    [
        # The SQL changes as well as the declaration.
        lambda: declared("DATA_MUTATION", REGISTRY_SQL + "\nUPDATE football.s SET id = 2;"),
        # Only the SQL changes; the declaration still understates it.
        lambda: declared("ADDITIVE_MIGRATION", REGISTRY_SQL.replace("int", "bigint")),
    ],
)
def test_pinned_blobs_never_admit_sql_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit
) -> None:
    base, original = understated_history(tmp_path)
    write(tmp_path, CORRECTED, edit())
    head = commit(tmp_path)
    # Even a pin of these exact blobs refuses an edit outside the declaration line.
    pin(monkeypatch, original, git(tmp_path, "rev-parse", f"{head}:{CORRECTED}"))
    problems = check_migrations(tmp_path, base, head)["problems"]
    assert "never edit an applied migration" in problems[0]["message"]


def test_unreviewed_blob_or_version_is_still_a_history_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, original = understated_history(tmp_path)
    write(tmp_path, CORRECTED, declared("DATA_MUTATION", REGISTRY_SQL))
    head = commit(tmp_path)
    corrected = git(tmp_path, "rev-parse", f"{head}:{CORRECTED}")
    for pinned in ((original, "0" * 40), ("0" * 40, corrected)):
        pin(monkeypatch, *pinned)
        problems = check_migrations(tmp_path, base, head)["problems"]
        assert "never edit an applied migration" in problems[0]["message"]
    monkeypatch.setattr(
        release_risk, "DECLARATION_CORRECTIONS", {202611170002: (original, corrected)}
    )
    assert check_migrations(tmp_path, base, head)["problems"]


def test_release_agent_never_accepts_a_corrected_migration_it_already_deployed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """classify() compares with the deployed commit; there the edit is history."""
    deployed, original = understated_history(tmp_path)
    write(tmp_path, CORRECTED, declared("DATA_MUTATION", REGISTRY_SQL))
    head = commit(tmp_path)
    pin(monkeypatch, original, git(tmp_path, "rev-parse", f"{head}:{CORRECTED}"))
    result = classify(tmp_path, deployed, head)
    assert result["risk"] == "UNKNOWN"
    assert "never edit an applied migration" in result["changes"][0]["reason"]


SERVING_441 = "cd45c0fe4208de6bd623f601399355af37147522"
FAILED_441 = "e3108fb54177340a794864e9fe6b03c81d93a930"
REGISTRY_441 = "infrastructure/migrations/20261121221522_official_source_registry.sql"


def test_registry_correction_is_declaration_only_and_matches_main() -> None:
    original, corrected = release_risk.DECLARATION_CORRECTIONS[20261121221522]
    assert git(ROOT, "hash-object", REGISTRY_441) == corrected
    try:
        before = git(ROOT, "cat-file", "blob", original)
    except subprocess.CalledProcessError:
        pytest.skip("The original blob is unavailable in this clone.")
    after = (ROOT / REGISTRY_441).read_text()
    assert release_risk.without_declaration(before) == release_risk.without_declaration(after)
    assert '"effect": "ADDITIVE_MIGRATION"' in before
    assert '"effect": "DATA_MUTATION"' in after


def test_registry_correction_passes_from_the_failed_merge_and_the_serving_release() -> None:
    head = git(ROOT, "rev-parse", "HEAD")
    for sha in (SERVING_441, FAILED_441):
        if subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "-e", f"{sha}^{{commit}}"]
        ).returncode:
            pytest.skip("The issue #441 commits are unavailable in this clone.")
    if git(ROOT, "rev-parse", f"{FAILED_441}:{REGISTRY_441}") == git(
        ROOT, "rev-parse", f"{head}:{REGISTRY_441}"
    ):
        pytest.skip("HEAD does not carry the committed correction.")
    for base in (FAILED_441, SERVING_441):
        result = check_migrations(ROOT, base, head)
        # Later migrations are judged by their own PRs' checks, not this test.
        assert [item for item in result["problems"] if item["path"] == REGISTRY_441] == []
        effects = {item["path"]: item["effect"] for item in result["accepted"]}
        assert effects[REGISTRY_441] == "DATA_MUTATION"


def test_no_transaction_migrations_are_refused_before_the_release_rehearsal(
    tmp_path: Path,
) -> None:
    baseline(tmp_path)
    write(tmp_path, "README.md", "base\n")
    base = commit(tmp_path)
    path = "infrastructure/migrations/202611170003_index.sql"
    sql = "CREATE INDEX CONCURRENTLY t_id ON football.t (id);"
    write(tmp_path, path, "-- +goose NO TRANSACTION\n" + declared("ADDITIVE_MIGRATION", sql))
    problems = check_migrations(tmp_path, base, commit(tmp_path))["problems"]
    assert [p["path"] for p in problems] == [path]
    assert "cannot be rehearsed" in problems[0]["message"]


def test_pinned_unreleased_sql_correction_passes_only_for_its_exact_blobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, original = understated_history(tmp_path)
    write(tmp_path, CORRECTED, declared("DATA_MUTATION", REGISTRY_SQL + "\nSELECT 2;"))
    head = commit(tmp_path)
    corrected = git(tmp_path, "rev-parse", f"{head}:{CORRECTED}")
    monkeypatch.setattr(release_risk, "UNRELEASED_SQL_CORRECTIONS", {})
    assert (
        "never edit an applied migration"
        in (check_migrations(tmp_path, base, head)["problems"][0]["message"])
    )
    monkeypatch.setattr(
        release_risk, "UNRELEASED_SQL_CORRECTIONS", {202611170001: (original, "0" * 40)}
    )
    assert check_migrations(tmp_path, base, head)["problems"]
    monkeypatch.setattr(
        release_risk, "UNRELEASED_SQL_CORRECTIONS", {202611170001: (original, corrected)}
    )
    result = check_migrations(tmp_path, base, head)
    assert result["problems"] == [] and result["accepted"][0]["path"] == CORRECTED


def test_pinned_unreleased_migration_removal_passes_only_for_exact_blob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, original = understated_history(tmp_path)
    (tmp_path / CORRECTED).unlink()
    head = commit(tmp_path)
    monkeypatch.setattr(release_risk, "UNRELEASED_MIGRATION_REMOVALS", {})
    assert (
        "never edit an applied migration"
        in (check_migrations(tmp_path, base, head)["problems"][0]["message"])
    )
    monkeypatch.setattr(release_risk, "UNRELEASED_MIGRATION_REMOVALS", {202611170001: "0" * 40})
    assert check_migrations(tmp_path, base, head)["problems"]
    monkeypatch.setattr(release_risk, "UNRELEASED_MIGRATION_REMOVALS", {202611170001: original})
    result = check_migrations(tmp_path, base, head)
    assert result["problems"] == [] and result["accepted"] == []
