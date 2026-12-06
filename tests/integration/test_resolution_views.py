"""Read-only Admin views use existing tables and the real Python/Go bridge."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psycopg
import pytest
from football.product import resolution_cases
from football.product.resolution_cases import case_detail, case_page
from football.product.resolution_center import execute
from football.product.resolution_data import data_detail
from football.product.resolution_errors import ResolutionError

from tests.integration.test_team_identity_correction import isolated_database, retained, seed


@pytest.mark.parametrize("view", ["identity", "fixtures", "history", "parity", "cutover"])
def test_read_only_views_preserve_domain_state(tmp_path: Path, view: str) -> None:
    with isolated_database("202610310300") as url, psycopg.connect(url) as connection:
        seed(connection, tmp_path)
        connection.commit()
        before = retained(connection)
        connection.commit()
        result = execute(
            connection,
            Path.cwd(),
            tmp_path,
            {"operation": "read", "view": view, "query": {"page_size": 20}},
        )
        assert connection.execute("SHOW transaction_read_only").fetchone() == ("on",)
        assert 1 <= len(result["items"]) <= 20
        assert result["total"] >= 1
        assert sum(result["counts"].values()) == result["total"]
        assert retained(connection) == before


def test_filtered_counts_and_history_pagination_remain_accurate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_database("202610310300") as url, psycopg.connect(url) as connection:
        seed(connection, tmp_path)
        connection.commit()
        query = {"provider": "football_data_org", "kind": "team", "page_size": 1}
        first = case_page(connection, "identity", query)
        second = case_page(connection, "identity", {**query, "page": 2})
        assert first["total"] == second["total"] == 2
        assert first["items"][0]["case_key"] != second["items"][0]["case_key"]
        assert case_page(connection, "identity", {**query, "q": "no such team"})["total"] == 0
        assert case_page(connection, "identity", {**query, "q": "Brentford"})["total"] == 1
        history = case_page(connection, "history", {"page_size": 1})
        past_end = case_page(connection, "history", {"page_size": 1, "page": 1000})
        assert past_end["items"] == [] and past_end["total"] == history["total"]
        assert history["total_capped"] is False
        # History stops counting past the cap and says so; counts still add up.
        monkeypatch.setattr(resolution_cases, "HISTORY_COUNT_CAP", 1)
        capped = case_page(connection, "history", {"page_size": 1})
        assert history["total"] > 2 and capped["total"] == 2 and capped["total_capped"]
        assert sum(capped["counts"].values()) == capped["total"]


def test_provisional_fixture_and_native_case_details_are_visible(tmp_path: Path) -> None:
    with isolated_database("202610310300") as url, psycopg.connect(url) as connection:
        seed(connection, tmp_path)
        connection.execute("UPDATE football.product_fixtures SET identity_status='PROVISIONAL'")
        connection.commit()
        page = case_page(connection, "fixtures", {})
        assert page["total"] == 2
        fixture = next(
            item for item in page["items"] if item["case_key"].startswith("fixture_record:")
        )
        detail = case_detail(connection, tmp_path, fixture["case_key"])
        assert detail["source_mappings"] and detail["published_forecasts"] == 1
        native = next(item for item in page["items"] if item["case_key"].startswith("fixture:"))
        assert (
            case_detail(connection, tmp_path, native["case_key"])["decision"]["disposition"]
            == "CONTRADICTORY"
        )


def test_discovery_case_is_absent_before_its_migration(tmp_path: Path) -> None:
    with isolated_database("202610310300") as url, psycopg.connect(url) as connection:
        seed(connection, tmp_path)
        fixture = connection.execute("SELECT fixture_id FROM football.product_fixtures").fetchone()
        assert fixture is not None
        connection.commit()
        assert case_page(connection, "fixtures", {"kind": "fixture_discovery"})["total"] == 0
        with pytest.raises(ResolutionError) as error:
            case_detail(connection, tmp_path, f"fixture_discovery:{fixture[0]}")
        assert error.value.status == 404 and error.value.code == "case_not_found"
        assert connection.execute("SELECT 1").fetchone() == (1,)


@pytest.mark.parametrize(
    ("resolution_status", "active", "blocked"),
    [
        ("AMBIGUOUS_QUARANTINED", True, True),
        ("IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED", True, True),
        ("AMBIGUOUS_QUARANTINED", False, False),
        ("IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED", False, False),
        ("UNIQUE", True, False),
        ("UNIQUE", False, False),
        ("DUPLICATE_RESOLVED", True, False),
        ("DUPLICATE_RESOLVED", False, False),
    ],
)
def test_fixture_review_keeps_active_quarantine_visible(
    tmp_path: Path, resolution_status: str, active: bool, blocked: bool
) -> None:
    with isolated_database("202610310300") as url, psycopg.connect(url) as connection:
        seed(connection, tmp_path)
        fixture, competition = connection.execute(
            "SELECT fixture_id,competition_id FROM football.product_fixtures"
        ).fetchone()
        connection.execute("UPDATE football.product_fixtures SET identity_status='VERIFIED'")
        connection.execute(
            """INSERT INTO football.fixture_identity_resolutions
               (canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                resolution_status,selected_competition_id,resolution_reason,evidence_json,
                evidence_sha256,resolution_version,active,created_at)
               VALUES (%s,%s,%s,%s,%s,'retained fixture review','{}',%s,'review-test',%s,
                       clock_timestamp())""",
            (fixture, fixture, fixture, resolution_status, competition, "b" * 64, active),
        )
        connection.commit()
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        before = retained(connection)
        resolution = connection.execute(
            "SELECT to_jsonb(r) FROM football.fixture_identity_resolutions r"
        ).fetchall()
        key = f"fixture_record:{fixture}"
        page = case_page(connection, "fixtures", {})
        items = [item for item in page["items"] if item["case_key"] == key]
        assert len(items) == int(blocked)
        if blocked:
            assert items[0]["status"] == "BLOCKED"
            assert items[0]["reason"] == "retained fixture review"
            assert case_page(connection, "fixtures", {"status": "BLOCKED"})["total"] == 1
        detail = case_detail(connection, tmp_path, key)
        assert detail["status"] == ("BLOCKED" if blocked else "VERIFIED")
        assert detail["fixture"]["identity_status"] == "VERIFIED"
        assert retained(connection) == before
        assert (
            connection.execute(
                "SELECT to_jsonb(r) FROM football.fixture_identity_resolutions r"
            ).fetchall()
            == resolution
        )


def test_missing_source_case_is_actual_and_does_not_recover_or_exclude(tmp_path: Path) -> None:
    with isolated_database("202610310300") as url, psycopg.connect(url) as connection:
        seed(connection, tmp_path)
        connection.commit()
        (tmp_path / "raw/football_data_org.json").unlink()
        result = execute(
            connection, Path.cwd(), tmp_path, {"operation": "read", "view": "missing", "query": {}}
        )
        assert result["total"] == 1
        detail = data_detail(connection, tmp_path, result["items"][0]["case_key"])
        assert detail["status"] == "BLOCKED"
        assert detail["registration"]["sha256"]
        assert not (tmp_path / "raw/football_data_org.json").exists()


def test_python_bridge_rejects_mutation_requests(tmp_path: Path) -> None:
    with (
        isolated_database("202610310300") as url,
        psycopg.connect(url) as connection,
        pytest.raises((ValueError, KeyError)),
    ):
        execute(connection, Path.cwd(), tmp_path, {"operation": "apply", "view": "identity"})


def test_go_resolution_read_only_database_bridge() -> None:
    with isolated_database("202610310300") as url:
        result = subprocess.run(
            ["go", "test", "./internal/app", "-run", "^TestResolutionDatabase", "-count=1"],
            cwd="go/api",
            env={**os.environ, "TEST_DATABASE_URL": url},
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "[no tests to run]" not in result.stdout


def test_file_inventory_verification_keeps_full_dataset_checks_separate(tmp_path: Path) -> None:
    from football.integrity import PostgresIntegrityVerifier

    from tests.integration.test_integrity_verification import _registered_artifacts

    with isolated_database("202610310300") as url, psycopg.connect(url) as connection:
        _, dataset, _, paths = _registered_artifacts(connection, tmp_path)
        verifier = PostgresIntegrityVerifier(connection, tmp_path)
        assert all(check.status == "PASS" for check in verifier.dataset_file_checks(dataset))
        assert verifier.verify_dataset(dataset).status == "PASS"
        (tmp_path / paths["dataset"]).unlink()
        assert any(check.status == "MISSING" for check in verifier.dataset_file_checks(dataset))
        assert verifier.verify_dataset(dataset).status == "MISSING"


def test_resolution_center_real_browser_is_read_only(tmp_path: Path, monkeypatch) -> None:
    from tests.integration.test_remediation_browser import running_application

    with isolated_database("202610310300") as url:
        with psycopg.connect(url) as connection:
            seed(connection, tmp_path)
            # API readiness requires the visibility read models of 20261206120001; this
            # legacy schema predates them, and the resolution center never reads them.
            for view in ("product_visible_fixtures", "fixture_visible_read_model"):
                connection.execute(
                    f"CREATE VIEW football.{view} AS "
                    "SELECT * FROM football.product_serving_fixtures WHERE false"
                )
        (tmp_path / "raw/api_football.json").unlink()
        monkeypatch.setenv("FOOTBALL_DATA_ROOT", str(tmp_path))
        with running_application(url, Path.cwd(), tmp_path / "api.log") as (_, env):
            env = {**env, "MATCHFORGE_RESOLUTION_BACKEND": env["MATCHFORGE_REMEDIATION_BACKEND"]}
            result = subprocess.run(
                [
                    "pnpm",
                    "exec",
                    "playwright",
                    "test",
                    "resolution-retained.spec.ts",
                    "--grep",
                    "retained backend",
                    "--project=desktop",
                    "--workers=1",
                ],
                cwd="web",
                env=env,
                capture_output=True,
                text=True,
                timeout=150,
            )
            assert result.returncode == 0, result.stdout + result.stderr
        with psycopg.connect(url) as connection:
            assert connection.execute(
                "SELECT to_regclass('football.resolution_review_events')"
            ).fetchone() == (None,)
            assert connection.execute(
                "SELECT count(*) FROM football.product_forecasts"
            ).fetchone() == (1,)


def test_overview_and_missing_results_read_current_owners(tmp_path: Path, monkeypatch) -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        seed(connection, tmp_path)
        connection.execute(
            "UPDATE football.product_fixtures SET status='SCHEDULED',home_score=NULL,"
            "away_score=NULL,kickoff_at=now()-interval '1 day'"
        )
        connection.commit()
        before = retained(connection)
        connection.commit()
        monkeypatch.setenv("DATABASE_URL", url)
        overview = execute(
            connection, Path.cwd(), tmp_path, {"operation": "read", "view": "overview", "query": {}}
        )
        assert overview["errors"] == {}
        counts = {row["key"]: row["count"] for row in overview["categories"]}
        assert all(isinstance(value, int) for value in counts.values())
        results = execute(
            connection,
            Path.cwd(),
            tmp_path,
            {"operation": "read", "view": "results", "query": {"page_size": 20}},
        )
        assert results["total"] >= 1 and sum(results["counts"].values()) == results["total"]
        item = results["items"][0]
        assert item["case_key"].startswith("result:") and item["reason"] == "OVERDUE_UNFINISHED"
        assert item["problem"] and item["next_step"]
        assert retained(connection) == before


def test_case_details_carry_guidance_without_changing_evidence_versions(tmp_path: Path) -> None:
    with isolated_database("202610310300") as url, psycopg.connect(url) as connection:
        seed(connection, tmp_path)
        connection.commit()
        key = case_page(connection, "identity", {"page_size": 20})["items"][0]["case_key"]
        detail = case_detail(connection, tmp_path, key)
        guidance = detail.pop("guidance")
        assert guidance["owner"] and guidance["actions"]
        assert all(
            "eligible" in action and "approval_required" in action for action in guidance["actions"]
        )
        from football.product.domain import sha256_json

        unhashed = {k: v for k, v in detail.items() if k != "evidence_version"}
        assert sha256_json(unhashed) == detail["evidence_version"]
