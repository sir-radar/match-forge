"""Provider control: decision validation, fail-closed permission reads and the CLI."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from football.product import provider_control_cli
from football.product.cli import build_parser
from football.product.provider_admission import (
    ProviderDecision,
    ProviderDecisionError,
    ProviderPermission,
    ProviderSuspendedError,
    provider_permission,
    record_provider_decision,
    require_provider_admitted,
)


def _decision(**fields: Any) -> ProviderDecision:
    values: dict[str, Any] = {
        "provider_code": "api_football",
        "kind": "TRUST",
        "state": "RESTRICTED",
        "cause": "OPERATIONAL",
        "actor": "agent:mf-implementer",
        "reason": "quota exhausted",
        "evidence": {"incident": "quota"},
        "expected_control_seq": 4,
        "canonical_level": "STAGING_ONLY",
        "model_input_level": "NONE",
    } | fields
    return ProviderDecision(**values)


class _Result:
    def __init__(self, row: Any) -> None:
        self.row = row

    def fetchone(self) -> Any:
        return self.row


class _Connection:
    """Records statements; answers each with the next queued row."""

    def __init__(self, *rows: Any, error: Exception | None = None) -> None:
        self.rows = list(rows)
        self.error = error
        self.statements: list[tuple[str, Any]] = []

    def execute(self, statement: str, params: Any = None) -> _Result:
        self.statements.append((statement, params))
        if self.error is not None:
            raise self.error
        return _Result(self.rows.pop(0) if self.rows else None)

    def transaction(self) -> Any:
        connection = self

        class _Transaction:
            def __enter__(self) -> Any:
                return connection

            def __exit__(self, *exc: object) -> None:
                return None

        return _Transaction()


def test_payload_is_an_operation_decision_without_owner_confirmation() -> None:
    payload = _decision().payload()
    assert payload["origin"] == "OPERATION"
    assert payload["expected_control_seq"] == 4
    assert "owner_confirmation_id" not in payload
    assert "approved_revision" not in payload


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"kind": "OTHER"}, "kind"),
        ({"state": "ENABLED"}, "state"),
        ({"cause": "BASELINE"}, "cause"),
        ({"cause": "NEW_PROVIDER"}, "cause"),
        ({"actor": "owner"}, "actor"),
        ({"reason": " "}, "reason"),
        ({"evidence": {}}, "evidence"),
        ({"expected_control_seq": -1}, "control_seq"),
        ({"scope_kind": "COMPETITION"}, "scope_value"),
        ({"model_input_level": "STAGING_ONLY"}, "TRUST"),
        ({"channel": "SCHEDULED"}, "TRUST"),
        (
            {
                "kind": "INTENT",
                "state": "DISABLED",
                "canonical_level": None,
                "model_input_level": None,
                "scope_kind": "SEASON",
                "scope_value": "x",
            },
            "INTENT",
        ),
        ({"kind": "INTENT", "state": "DISABLED"}, "INTENT"),
    ],
)
def test_malformed_decisions_are_refused_before_the_ledger(
    fields: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _decision(**fields).validate()


def test_intent_decision_is_provider_wide_per_channel() -> None:
    payload = _decision(
        kind="INTENT",
        state="DISABLED",
        channel="SCHEDULED",
        canonical_level=None,
        model_input_level=None,
    ).payload()
    assert payload["channel"] == "SCHEDULED"
    assert "canonical_level" not in payload


def test_permission_reads_fail_closed_without_a_row() -> None:
    permission = provider_permission(_Connection(None), "api_football", "CANONICAL")  # type: ignore[arg-type]
    assert permission.level == "NONE"
    assert not permission.allows("STAGING_ONLY")


def test_permission_explains_each_limit() -> None:
    reasons = [
        {"rule": "TRUST", "state": "SUSPENDED", "cause": "INTEGRITY", "scope_kind": "PROVIDER",
         "scope_value": "*"},
        {"rule": "UNAPPROVED_REVISION"},
    ]  # fmt: skip
    connection = _Connection(("NONE", reasons, 9))
    permission = provider_permission(connection, "openfootball", "FETCH", scope={"country": None})  # type: ignore[arg-type]
    assert permission.control_seq == 9
    assert permission.summary() == ("suspended (INTEGRITY) at PROVIDER *; UNAPPROVED_REVISION")
    assert connection.statements[0][1][3].obj == {"country": None}
    with pytest.raises(ValueError):
        provider_permission(connection, "openfootball", "WRITE")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        provider_permission(connection, "openfootball", "FETCH", channel="ALL")  # type: ignore[arg-type]


def test_entry_check_refuses_only_a_registered_provider_that_may_not_fetch() -> None:
    require_provider_admitted(_Connection(None), "not_registered")  # type: ignore[arg-type]
    allowed = _Connection((1,), ("FULL", [], 3))
    require_provider_admitted(allowed, "api_football")  # type: ignore[arg-type]
    refused = _Connection(
        (1,),
        ("NONE", [{"rule": "INTENT", "state": "DISABLED", "cause": "OPERATIONAL",
                   "scope_kind": "PROVIDER", "scope_value": "*"}], 3),
    )  # fmt: skip
    with pytest.raises(ProviderSuspendedError, match="disabled"):
        require_provider_admitted(refused, "api_football")  # type: ignore[arg-type]


class _LedgerError(psycopg.Error):
    def __init__(self, sqlstate: str) -> None:
        self._state = sqlstate
        super().__init__("refused")

    @property
    def sqlstate(self) -> str | None:  # type: ignore[override]
        return self._state


@pytest.mark.parametrize(("sqlstate", "stale"), [("MFP09", True), ("MFP03", False)])
def test_ledger_refusals_become_decision_errors(sqlstate: str, stale: bool) -> None:
    connection = _Connection(error=_LedgerError(sqlstate))
    with pytest.raises(ProviderDecisionError) as caught:
        record_provider_decision(connection, _decision())  # type: ignore[arg-type]
    assert caught.value.stale is stale


def test_recorded_decision_returns_version_and_effective_result() -> None:
    connection = _Connection(("d-1", 12, {"canonical": "STAGING_ONLY"}))
    recorded = record_provider_decision(connection, _decision())  # type: ignore[arg-type]
    assert (recorded.control_seq, recorded.effective_after["canonical"]) == (12, "STAGING_ONLY")
    assert "record_provider_decision" in connection.statements[0][0]


def test_cli_parses_both_commands() -> None:
    parser = build_parser()
    permission = parser.parse_args(
        ["--database-url", "postgresql://x", "provider-permission", "--provider", "fotmob",
         "--operation", "CANONICAL", "--scope", '{"data_types": ["RESULT"]}'],
    )  # fmt: skip
    assert permission.scope == {"data_types": ["RESULT"]}
    with pytest.raises(SystemExit):
        parser.parse_args(
            ["--database-url", "x", "provider-decision", "--provider", "fotmob", "--kind",
             "TRUST", "--state", "CONDITIONAL", "--cause", "BASELINE", "--actor", "agent:a",
             "--reason", "r", "--evidence", "{}", "--expected-control-seq", "1"],
        )  # fmt: skip


def _decision_args(*extra: str) -> list[str]:
    return [
        "--database-url", "postgresql://x", "provider-decision", "--provider", "openfootball",
        "--kind", "TRUST", "--state", "CONDITIONAL", "--canonical-level", "FULL",
        "--model-input-level", "FULL", "--cause", "OPERATIONAL", "--actor", "agent:mf-test",
        "--reason", "lift", "--evidence", '{"x": 1}', "--expected-control-seq", "7", *extra,
    ]  # fmt: skip


def test_cli_cannot_reinstate_an_integrity_hold(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded: list[ProviderDecision] = []

    class _Connect:
        def __enter__(self) -> object:
            return object()

        def __exit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(psycopg, "connect", lambda *_: _Connect())
    monkeypatch.setattr(provider_control_cli, "held_for_integrity", lambda *_: True)
    monkeypatch.setattr(
        provider_control_cli,
        "record_provider_decision",
        lambda _c, decision: recorded.append(decision),
    )
    args = build_parser().parse_args(_decision_args())
    assert provider_control_cli.run_provider_control(args) == 2
    assert "cannot reinstate" in capsys.readouterr().err
    assert recorded == []


def test_cli_reports_stale_decisions_distinctly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class _Connect:
        def __enter__(self) -> object:
            return object()

        def __exit__(self, *exc: object) -> None:
            return None

    def stale(*_: object) -> None:
        raise ProviderDecisionError("stale provider decision", stale=True)

    monkeypatch.setattr(psycopg, "connect", lambda *_: _Connect())
    monkeypatch.setattr(provider_control_cli, "held_for_integrity", lambda *_: False)
    monkeypatch.setattr(provider_control_cli, "record_provider_decision", stale)
    args = build_parser().parse_args(_decision_args())
    assert provider_control_cli.run_provider_control(args) == 3
    assert "stale" in capsys.readouterr().err


def test_permission_allows_compares_levels() -> None:
    permission = ProviderPermission("x", "CANONICAL", "CONFIRMED_ONLY", (), 1)
    assert permission.allows("STAGING_ONLY") and permission.allows("CONFIRMED_ONLY")
    assert not permission.allows("FULL")
