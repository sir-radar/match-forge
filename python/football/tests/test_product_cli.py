import argparse
from datetime import date
from pathlib import Path
from typing import Any, NoReturn, cast

import pytest
from football.product import cli


@pytest.fixture(autouse=True)
def soccerway_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    # Soccerway is on by default; tests that exercise it turn it back on.
    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_ENABLED", "false")


def test_history_backfill_enforces_manual_only_soccerway_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Connection:
        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            pass

    def soccerway(*_args: object) -> dict[str, object]:
        raise AssertionError("general history backfill must never invoke Soccerway backfill")

    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_ENABLED", "true")
    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_BACKFILL_INTERVAL", "0")
    monkeypatch.setattr(cli, "_soccerway_backfill", soccerway)
    monkeypatch.setattr(cli, "_operational_history", lambda *_a: {"stored": None, "acquired": []})
    monkeypatch.setattr(cli, "_openfootball", lambda *_a: {})
    monkeypatch.setattr(cli, "_football_data_uk", lambda *_a: {})

    unscoped = cli.build_parser().parse_args(["backfill-history"])
    result = cli._history_backfill(cast(Any, Connection()), unscoped)
    assert result["soccerway"] == {
        "status": "MANUAL_ONLY",
        "policy": "SOCCERWAY_BACKFILL_MANUAL_ONLY",
    }

    targeted = cli.build_parser().parse_args(["backfill-history", "--provider-only", "soccerway"])
    with pytest.raises(ValueError, match="manual-only"):
        cli._history_backfill(cast(Any, Connection()), targeted)


def test_soccerway_backfill_cli_refuses_automatic_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Connection:
        def commit(self) -> None:
            pass

    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_ENABLED", "true")
    args = cli.build_parser().parse_args(["soccerway-backfill", "--yield-to-manual"])
    with pytest.raises(ValueError, match="manual-only"):
        cli._soccerway_backfill(cast(Any, Connection()), args)

    unscoped = cli.build_parser().parse_args(["soccerway-backfill"])
    with pytest.raises(ValueError, match="manual-only"):
        cli._soccerway_backfill(cast(Any, Connection()), unscoped)


@pytest.mark.parametrize("failed_provider", ["pitchapi", "fotmob"])
def test_history_backfill_continues_after_one_provider_fails(
    monkeypatch: pytest.MonkeyPatch, failed_provider: str
) -> None:
    calls: list[str] = []

    class Connection:
        rollbacks = 0

        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            self.rollbacks += 1

    def operational(
        _connection: Any, _args: argparse.Namespace, provider: str, _errors: dict[str, str]
    ) -> dict[str, object]:
        calls.append(provider)
        if provider == failed_provider:
            raise ValueError("provider catalogue is invalid")
        return {"stored": None, "acquired": []}

    def archive(_connection: Any, args: argparse.Namespace) -> dict[str, int]:
        calls.append(args.command)
        return {"matches_inserted": 2}

    monkeypatch.setattr(cli, "_operational_history", operational)
    monkeypatch.setattr(cli, "_openfootball", archive)
    monkeypatch.setattr(cli, "_football_data_uk", archive)
    args = cli.build_parser().parse_args(["backfill-history"])
    connection = Connection()

    result = cli._history_backfill(cast(Any, connection), args)

    assert len(calls) == 4
    assert calls[:2] == ["pitchapi", "fotmob"]
    assert result["status"] == "COMPLETED_WITH_ERRORS"
    assert result["errors"] == {failed_provider: "provider catalogue is invalid"}
    assert result[failed_provider] is None
    assert result["openfootball"] == result["football_data_uk"] == {"matches_inserted": 2}
    assert connection.rollbacks == 1


@pytest.mark.parametrize("provider", ["pitchapi", "fotmob"])
def test_operational_history_retains_discovery_summary(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    class Connection:
        def commit(self) -> None:
            pass

    monkeypatch.setenv(f"MATCHFORGE_{provider.upper()}_ENABLED", "true")
    monkeypatch.setenv("PITCH_API_TOKEN", "test-token")
    monkeypatch.setattr(cli, "OperationalProviderSync", lambda *_a, **_kw: object())
    discovery = {"scopes": 3, "requests": 1, "errors": {"native-league": "missing seasons"}}
    monkeypatch.setattr(cli, "_discover_history", lambda *_a: discovery)
    monkeypatch.setattr(cli, "run_scopes", lambda *_a, **_kw: [])
    args = cli.build_parser().parse_args(["backfill-history", "--scheduled"])
    args.data_root = Path("retained")
    errors: dict[str, str] = {}

    result = cli._operational_history(cast(Any, Connection()), args, provider, errors)

    assert result["discovery"] == discovery
    assert result["acquired"] == []
    assert errors == {f"{provider}-discovery": "{'native-league': 'missing seasons'}"}


@pytest.mark.parametrize("provider", ["openfootball", "football_data_uk"])
def test_history_backfill_selects_archive_provider_without_http_work(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    class Connection:
        def commit(self) -> None:
            pass

    def unexpected(*_args: object, **_kwargs: object) -> NoReturn:
        pytest.fail("unselected provider must not run")

    monkeypatch.setattr(cli, "_operational_history", unexpected)
    monkeypatch.setattr(cli, "_openfootball", unexpected)
    monkeypatch.setattr(cli, "_football_data_uk", unexpected)
    monkeypatch.setattr(cli, f"_{provider}", lambda *_a: {"matches_inserted": 7})
    args = cli.build_parser().parse_args(["backfill-history", "--provider-only", provider])

    result = cli._history_backfill(cast(Any, Connection()), args)

    assert result[provider] == {"matches_inserted": 7}
    assert result["status"] == "COMPLETED"


def test_scheduled_history_rejects_archive_selection_before_any_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MATCHFORGE_HISTORY_SYNC_ENABLED", "true")
    args = cli.build_parser().parse_args(
        ["backfill-history", "--scheduled", "--provider-only", "openfootball"]
    )
    with pytest.raises(ValueError, match="scheduled.*provider"):
        cli._history_backfill(cast(Any, object()), args)


@pytest.mark.parametrize("stage", ["stored", "discovery", "acquired"])
def test_history_backfill_propagates_nested_provider_failure(
    monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    class Connection:
        def commit(self) -> None:
            pass

    failed = {"status": "FAILED", "error": "invalid retained resource"}
    summary: dict[str, Any] = {"stored": None, "discovery": None, "acquired": []}
    summary[stage] = [failed] if stage == "acquired" else failed
    monkeypatch.setattr(cli, "_operational_history", lambda *_a: summary)
    args = cli.build_parser().parse_args(["backfill-history", "--provider-only", "fotmob"])

    result = cli._history_backfill(cast(Any, Connection()), args)

    assert result["fotmob"] is summary
    assert result["errors"] == {"fotmob": "invalid retained resource"}
    assert result["status"] == "COMPLETED_WITH_ERRORS"


def test_country_refresh_is_explicit_and_does_not_request_acquisition() -> None:
    args = cli.build_parser().parse_args(
        ["refresh-competition-geography", "--provider", "pitchapi", "--data-root", "retained"]
    )
    assert args.command == "refresh-competition-geography"
    assert args.provider == "pitchapi"
    assert args.data_root == Path("retained")
    assert not hasattr(args, "refresh")


def test_scheduled_history_requires_explicit_enablement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MATCHFORGE_HISTORY_SYNC_ENABLED", raising=False)
    args = cli.build_parser().parse_args(["backfill-history", "--scheduled"])
    with pytest.raises(ValueError, match="disabled"):
        cli._history_backfill(cast(Any, object()), args)


def test_scheduled_history_limits_preserve_manual_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    args = cli.build_parser().parse_args(["backfill-history", "--scheduled"])
    monkeypatch.delenv("MATCHFORGE_HISTORY_DISCOVERY_LIMIT", raising=False)
    for provider in ("fotmob", "pitchapi"):
        monkeypatch.delenv(f"MATCHFORGE_{provider.upper()}_HISTORY_SCOPE_LIMIT", raising=False)
        assert cli._history_limits(args, provider) == (8, 8)
    monkeypatch.setenv("MATCHFORGE_FOTMOB_HISTORY_SCOPE_LIMIT", "0")
    assert cli._history_limits(args, "fotmob") == (0, 8)
    monkeypatch.setenv("MATCHFORGE_FOTMOB_HISTORY_SCOPE_LIMIT", "3")
    assert cli._history_limits(args, "fotmob") == (3, 8)
    monkeypatch.setenv("MATCHFORGE_FOTMOB_HISTORY_SCOPE_LIMIT", "-1")
    with pytest.raises(ValueError, match="nonnegative"):
        cli._history_limits(args, "fotmob")
    manual = cli.build_parser().parse_args(["backfill-history", "--provider-scope-budget", "8"])
    assert cli._history_limits(manual, "fotmob") == (8, 8)


@pytest.mark.parametrize(
    "result",
    [
        {"errors": {"league": "discovery failed"}},
        {"status": "COMPLETED_WITH_ERRORS", "steps": [{"status": "FAILED"}]},
        {"resources": [{"errors": {"detail": "unavailable"}}]},
    ],
)
def test_sync_step_preserves_structured_failures(result: dict[str, object]) -> None:
    class Connection:
        def commit(self) -> None:
            pass

    errors: dict[str, str] = {}
    assert cli._run_sync_step(cast(Any, Connection()), "provider", lambda: result, errors) == result
    assert "provider" in errors


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (("ENABLED", "NO_PREDICTIONS"), "COMPLETED"),
        (("ENABLED", "PARSER_BROKEN"), "COMPLETED_WITH_ERRORS"),
        (("PARTIAL",), "COMPLETED_WITH_ERRORS"),
        (("PARSER_BROKEN", "TECHNICALLY_UNAVAILABLE"), "FAILED"),
        (("DATE_MISMATCH",), "FAILED"),
        (("NO_DATE_PAGE",), "OUTSIDE_WINDOW"),
    ],
)
def test_source_collection_completion_is_truthful(statuses: tuple[str, ...], expected: str) -> None:
    from football.product.external_prediction_sources import SourceCollection

    results = [
        SourceCollection(f"source_{index}", "https://example.test", state)
        for index, state in enumerate(statuses)
    ]
    results.append(SourceCollection("forebet", "https://example.test", "TECHNICALLY_UNAVAILABLE"))
    assert cli._collection_status(results) == expected


def test_intentionally_disabled_forebet_is_not_a_failed_attempt() -> None:
    from football.product.external_prediction_sources import SourceCollection

    assert (
        cli._collection_status(
            [SourceCollection("forebet", "https://example.test", "TECHNICALLY_UNAVAILABLE")]
        )
        == "DISABLED"
    )


@pytest.mark.parametrize("failed_publication", [False, True])
def test_external_collection_reports_incident_rows_without_calling_zero_new_a_failure(
    monkeypatch: pytest.MonkeyPatch,
    failed_publication: bool,
) -> None:
    from football.product.external_prediction_sources import SourceCollection
    from football.product.external_predictions import PredictionPublication
    from football.product.external_source_collection import CollectionAttempt

    start = date(2026, 11, 19)
    end = date(2026, 11, 20)
    statuses = (
        ("freesoccertips_eu", "PARTIAL", 3),
        ("matchoutlook", "ENABLED", 6),
        ("r2bet", "PERSISTENCE_FAILED" if failed_publication else "ENABLED", 8),
        ("slybet", "NO_PREDICTIONS", 0),
        ("tips1960", "NO_PREDICTIONS", 0),
        ("forebet", "SOURCE_DISABLED", 0),
    )

    def collect(
        database_url: str,
        target: date,
        today: date,
        requested: str | None,
        *,
        from_date: date | None,
    ) -> list[CollectionAttempt]:
        assert (database_url, from_date, target, requested) == (
            "postgresql://test",
            start,
            end,
            None,
        )
        results = [
            CollectionAttempt(
                SourceCollection("tips1960", "", "NO_DATE_PAGE", error="Outside the source window"),
                start,
            )
        ]
        for code, status, parsed in statuses:
            publication = (
                PredictionPublication(persistence_failures=parsed)
                if status == "PERSISTENCE_FAILED"
                else PredictionPublication(existing=parsed, captures=parsed)
            )
            results.append(
                CollectionAttempt(
                    SourceCollection(code, "", status),
                    end,
                    publication=publication,
                    parsed=parsed,
                )
            )
        return results

    monkeypatch.setenv("EXTERNAL_PREDICTION_USAGE_MODE", "PRIVATE_LOCAL")
    monkeypatch.setattr(cli, "collect_registry", collect)
    args = cli.build_parser().parse_args(
        [
            "--database-url",
            "postgresql://test",
            "external-predictions",
            "--from-date",
            start.isoformat(),
            "--date",
            end.isoformat(),
        ]
    )
    summary, exit_code = cli._external_collection_summary(args)
    assert exit_code == int(failed_publication)
    assert summary["status"] == "COMPLETED_WITH_ERRORS"
    assert summary["collected"] == 0
    assert summary["successful_sources"] == (3 if failed_publication else 4)
    assert summary["partial_sources"] == 1
    assert summary["skipped_sources"] == 2
    sources = cast(list[dict[str, Any]], summary["sources"])
    assert sum(item["parsed"] for item in sources) == 17
    assert sum(item.get("existing", 0) for item in sources) == (9 if failed_publication else 17)
    assert sum(item.get("persistence_failures", 0) for item in sources) == (
        8 if failed_publication else 0
    )
    assert sources[0]["requested_date"] == start.isoformat()
    assert sources[1]["requested_date"] == end.isoformat()


def test_repair_coverage_gaps_runs_convergence_and_external_discovery(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from unittest.mock import MagicMock

    from football.product import (
        competition_redirects,
        external_match_recovery,
        mapping_convergence,
        provider_coverage_recovery,
        soccerway_recovery,
    )

    monkeypatch.setattr(
        provider_coverage_recovery,
        "repair_provider_coverage_gaps",
        lambda *_a, **_kw: {
            "status": "SUCCEEDED",
            "soccerway_repair": {"checked": 2, "applied": 1, "limit": 25},
        },
    )
    monkeypatch.setattr(
        soccerway_recovery,
        "repair_soccerway_mappings",
        lambda _sync, _counts, limit=25: {"checked": 2, "applied": 1, "limit": limit},
    )
    monkeypatch.setattr(
        mapping_convergence,
        "converge_all_providers",
        lambda _conn, _root, limit=200: {"bound": 3, "limit": limit},
    )
    monkeypatch.setattr(
        external_match_recovery,
        "recover",
        lambda _conn, _root, *, limit, budget: {"matched": 2, "limit": limit},
    )
    monkeypatch.setattr(
        competition_redirects, "record_proven_copies", lambda _conn: {"recorded": 4}
    )
    monkeypatch.delenv("MATCHFORGE_FOTMOB_ENABLED", raising=False)
    connection = MagicMock()
    summary = cli._repair_coverage_gaps(connection, tmp_path)
    assert summary["competition_redirects"] == {"recorded": 4}
    assert summary["soccerway_repair"] == {"checked": 2, "applied": 1, "limit": 25}
    assert summary["mapping_convergence"] == {"bound": 3, "limit": 200}
    assert summary["external_discovery"] == {"matched": 2, "limit": 200}
    assert summary["fotmob_remediation"] == {}
    connection.commit.assert_called_once()


def test_repair_coverage_gaps_emits_single_line_json(monkeypatch: Any, capsys: Any) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    monkeypatch.setattr(cli.psycopg, "connect", lambda *_a, **_kw: MagicMock())
    monkeypatch.setattr(
        "football.product.provider_coverage_recovery.repair_provider_coverage_gaps",
        lambda *_a, **_kw: {"status": "SUCCEEDED", "bound": 2},
    )
    args = SimpleNamespace(
        database_url="postgresql://localhost/test",
        data_root=Path("."),
        provider="soccerway",
        date=None,
        from_date=None,
        to_date=None,
        limit=10,
        budget_seconds=30,
        command="repair-coverage-gaps",
    )
    assert cli._run_coverage_repair(args) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0]) == {"bound": 2, "status": "SUCCEEDED"}


def test_soccerway_standings_enforces_fetch_permission_unless_report(monkeypatch: Any) -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    monkeypatch.setattr(cli.psycopg, "connect", lambda *_a, **_kw: MagicMock())
    monkeypatch.setattr(
        "football.product.soccerway_standings.standings_coverage_report",
        lambda _conn: {"covered": 1},
    )
    called: list[str] = []

    def deny(_conn: Any, provider: str) -> None:
        called.append(provider)
        raise ValueError("provider soccerway is suspended")

    monkeypatch.setattr(cli, "require_provider_permission", deny)
    sync_args = SimpleNamespace(
        database_url="postgresql://localhost/test",
        report=False,
        competition=None,
        all=False,
        limit=5,
        force=False,
        delay_ms=0,
    )
    assert cli._run_soccerway_standings(sync_args) == 1
    assert called == ["soccerway"]

    report_args = SimpleNamespace(database_url="postgresql://localhost/test", report=True)
    assert cli._run_soccerway_standings(report_args) == 0
