"""Official result extraction, identity and precedence decisions (G2).

The database writes are covered by the PostgreSQL integration suite; these tests
pin the decision rules that run on values already read.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from football.product import official_results as module
from football.product.official_results import Decision, OfficialResult
from football.product.official_sources import ADAPTERS, ParseOptions
from psycopg import Connection

NOW = datetime(2030, 3, 10, 12, tzinfo=UTC)
FIXTURE = UUID(int=7)

FEED = b"""<html><body><table>
<tr><th>Date</th><th>Time</th><th>Home</th><th>Score</th><th>Away</th></tr>
<tr><td>2030-03-01</td><td>14:00</td><td>Alpha</td><td>2-0</td><td>Beta</td></tr>
<tr><td>2030-03-02</td><td>19:00</td><td>Gamma</td><td></td><td>Delta</td></tr>
</table></body></html>"""
MAPPING = {
    "version": 1,
    "columns": {"date": "Date", "time": "Time", "home": "Home", "away": "Away", "score": "Score"},
    "date_formats": ["%Y-%m-%d"],
}


class _Rows:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


class _Connection:
    """Answers each query with the next queued row set."""

    def __init__(self, *answers: list[tuple[Any, ...]]) -> None:
        self.answers = list(answers)

    def execute(self, _sql: str, _params: object = None) -> _Rows:
        return _Rows(self.answers.pop(0))


def _result(**change: Any) -> OfficialResult:
    values: dict[str, Any] = {
        "key": "native:9",
        "record_key": "table:1/row/2",
        "day": date(2030, 3, 1),
        "kickoff_at": datetime(2030, 3, 1, 14, tzinfo=UTC),
        "precision": "EXACT",
        "home": "Alpha",
        "away": "Beta",
        "home_goals": 2,
        "away_goals": 0,
        "score_basis": "REGULATION_90",
        "native_id": "9",
    }
    return OfficialResult(**(values | change))


def test_only_finished_fixtures_with_both_named_teams_become_official_results() -> None:
    parsed = ADAPTERS["HTML_RESULTS_TABLE"].parse(
        FEED,
        publisher="example",
        competition=None,
        season="2030",
        kickoff_timezone="UTC",
        options=ParseOptions(MAPPING, None, "REGULATION_90"),
    )
    [result] = module.official_results(parsed.observations)
    assert (result.home, result.away, result.home_goals, result.away_goals) == (
        "Alpha",
        "Beta",
        2,
        0,
    )
    assert result.day == date(2030, 3, 1)
    assert result.precision == "EXACT"
    # Without an organizer ID the date and both names identify the result.
    assert result.native_id is None
    assert result.key == "2030-03-01|alpha|beta"


def _decide(row: tuple[Any, ...] | None, result: OfficialResult | None = None) -> Decision:
    connection = _Connection([row] if row else [])
    return module.decide(cast(Connection[Any], connection), FIXTURE, result or _result(), NOW)


KICKED_OFF = NOW - timedelta(days=1)


@pytest.mark.parametrize(
    ("row", "outcome"),
    [
        (("FINISHED", 2, 0, "REGULATION_90", KICKED_OFF), "CONFIRMED"),
        (("FINISHED", 1, 1, "REGULATION_90", KICKED_OFF), "CORRECT"),
        (("FINISHED", 2, 0, None, KICKED_OFF), "CORRECT"),
        (("SCHEDULED", None, None, None, KICKED_OFF), "RECOVER"),
        (("SCHEDULED", None, None, None, NOW - timedelta(hours=1)), "NOT_APPLICABLE"),
        (("LIVE", None, None, None, None), "NOT_APPLICABLE"),
        (("POSTPONED", None, None, None, KICKED_OFF), "NOT_APPLICABLE"),
        (("FINISHED", 2, 0, "EXTRA_TIME", KICKED_OFF), "BASIS_MISMATCH"),
    ],
)
def test_precedence_outcome_follows_the_canonical_state(row: tuple[Any, ...], outcome: str) -> None:
    decision = _decide(row)
    assert decision.outcome == outcome
    assert decision.fixture_id == FIXTURE
    assert decision.canonical == row[:4]


def test_correction_reason_names_the_replaced_score_or_the_settled_basis() -> None:
    assert _decide(("FINISHED", 1, 1, "REGULATION_90", KICKED_OFF)).reason == (
        "Official 2-0 replaces 1-1"
    )
    assert "establishes regulation time" in _decide(("FINISHED", 2, 0, None, KICKED_OFF)).reason


def test_a_non_regulation_official_final_is_confirmed_only_on_the_same_basis() -> None:
    extra = _result(score_basis="EXTRA_TIME")
    assert _decide(("FINISHED", 2, 0, "EXTRA_TIME", KICKED_OFF), extra).outcome == "CONFIRMED"
    mismatch = _decide(("FINISHED", 2, 0, "REGULATION_90", KICKED_OFF), extra)
    assert mismatch.outcome == "BASIS_MISMATCH"
    assert "EXTRA_TIME" in mismatch.reason


def test_a_fixture_without_a_known_kickoff_is_never_recovered() -> None:
    assert _decide(None).outcome == "NOT_APPLICABLE"


def _identify(names: dict[str, set[UUID]], *answers: list[tuple[Any, ...]]) -> Decision | UUID:
    return module.identify(cast(Connection[Any], _Connection(*answers)), uuid4(), _result(), names)


def test_identity_needs_both_team_names_before_searching_fixtures() -> None:
    decision = _identify({"alpha": {uuid4()}})
    assert isinstance(decision, Decision)
    assert decision.outcome == "UNMATCHED"
    assert decision.reason == "No MatchForge team is named Beta"


def test_identity_binds_exactly_one_fixture_and_refuses_reversed_or_split_pairs() -> None:
    names = {"alpha": {uuid4()}, "beta": {uuid4()}}
    assert _identify(names, [(FIXTURE,)], []) == FIXTURE
    other = UUID(int=8)
    reversed_ = _identify(names, [(FIXTURE,)], [(other,)])
    assert isinstance(reversed_, Decision)
    assert reversed_.outcome == "AMBIGUOUS"
    assert reversed_.evidence and reversed_.evidence["candidates"] == [str(FIXTURE), str(other)]
    split = _identify(names, [(FIXTURE,), (other,)], [])
    assert isinstance(split, Decision) and split.outcome == "AMBIGUOUS"
    none = _identify(names, [], [])
    assert isinstance(none, Decision)
    assert none.reason == "No MatchForge fixture on 2030-03-01"


SNAPSHOT = {"sha256": "a" * 64, "url": "https://example.test/results"}


def _claim(**change: Any) -> dict[str, Any]:
    claim = {
        "claim_id": "c1",
        "authority": "OFFICIAL",
        "home": 2,
        "away": 0,
        "score_basis": "REGULATION_90",
        "finality": "FINAL",
        "citations": [SNAPSHOT],
    }
    return claim | change


def _document(*claims: dict[str, Any], conflict: str = "OFFICIAL_RECORD_CONFLICT") -> tuple[Any]:
    return ({"conflict": conflict, "claims": list(claims)},)


def test_registered_disagreement_resolves_only_with_a_matching_cited_official_claim() -> None:
    claim = module._corroborating_claim([_document(_claim())], _result(), SNAPSHOT)
    assert claim == "c1"
    uncited = _claim(citations=[{"sha256": "b" * 64, "url": SNAPSHOT["url"]}])
    assert module._corroborating_claim([_document(uncited)], _result(), SNAPSHOT) is None


@pytest.mark.parametrize(
    "document",
    [
        _document(_claim(), conflict="SECONDARY_SCORE_CONFLICT"),
        _document(_claim(authority="SECONDARY")),
        _document(_claim(home=1)),
        _document(_claim(finality="PROVISIONAL")),
    ],
)
def test_other_conflicts_or_differing_official_claims_stay_unresolved(
    document: tuple[Any],
) -> None:
    assert module._corroborating_claim([document], _result(), SNAPSHOT) is None


def test_targeted_reconciliation_requires_one_final_and_the_requested_fixture() -> None:
    results = [_result(), _result(native_id="10"), _result(native_id="10", key="native:10b")]
    assert module._requested_result(results, "9") is results[0]
    with pytest.raises(ValueError, match="exactly one official final"):
        module._requested_result(results, "10")
    with pytest.raises(ValueError, match="exactly one official final"):
        module._requested_result(results, "11")
    module._checked_target(FIXTURE, None)
    module._checked_target(FIXTURE, (FIXTURE, "9"))
    with pytest.raises(ValueError, match="uniquely identify"):
        module._checked_target(Decision("AMBIGUOUS", None, "two"), (FIXTURE, "9"))


def test_native_keys_are_scoped_because_organizers_reuse_ids() -> None:
    assert module._native_key({"scope_code": "league-2030"}, _result()) == "league-2030:9"


def test_official_coverage_aggregates_inventory_unreadable_and_seasons(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    import hashlib
    from datetime import date
    from unittest.mock import MagicMock

    from football.product import official_coverage as cov

    comp_id = uuid4()
    good_file = tmp_path / "good.json"
    good_bytes = b"good"
    good_file.write_bytes(good_bytes)
    bad_hash_file = tmp_path / "bad_hash.json"
    bad_hash_file.write_bytes(b"corrupt")
    bad_parse_file = tmp_path / "bad_parse.json"
    bad_parse_file.write_bytes(b"badparse")

    snapshots = [
        {
            "snapshot_id": uuid4(),
            "url": "https://example.com/missing",
            "sha256": "0" * 64,
            "raw_path": "missing.json",
        },
        {
            "snapshot_id": uuid4(),
            "url": "https://example.com/badhash",
            "sha256": "f" * 64,
            "raw_path": "bad_hash.json",
        },
        {
            "snapshot_id": uuid4(),
            "url": "https://example.com/badparse",
            "sha256": hashlib.sha256(b"badparse").hexdigest(),
            "raw_path": "bad_parse.json",
        },
        {
            "snapshot_id": uuid4(),
            "url": "https://example.com/good",
            "sha256": hashlib.sha256(good_bytes).hexdigest(),
            "raw_path": "good.json",
        },
    ]

    conn = MagicMock()
    dict_cursor = MagicMock()
    dict_cursor.execute.return_value.fetchall.side_effect = [
        [{"publisher_code": "pub", "scope_code": "sc1", "competition_id": comp_id}],
        snapshots,
    ]
    conn.cursor.return_value.__enter__.return_value = dict_cursor
    conn.execute.return_value.fetchall.side_effect = [
        [("k1", "MATCHED"), ("k2", "AMBIGUOUS")],
        [(date(2026, 8, 1), date(2027, 5, 31))],
    ]
    conn.execute.return_value.fetchone.side_effect = [(1,), (0,), (2,)]

    def fake_parse(_scope: dict[str, Any], raw: bytes, _snap: dict[str, Any]) -> list[object]:
        if raw == b"badparse":
            raise ValueError("bad payload")
        return [_result(key="k1"), _result(key="k2", day=date(2025, 1, 15))]

    monkeypatch.setattr(cov, "official_results", lambda items: list(items))
    report = cov.official_coverage(conn, tmp_path, parse=fake_parse)
    assert report["denominator"] == cov.DENOMINATOR
    assert report["competitions_measured"] == 1
    assert report["competitions_with_unknown_denominator"] == 2
    assert report["totals"]["expected"] == 2
    assert report["totals"]["matched"] == 1
    assert report["totals"]["ambiguous"] == 1
    assert len(report["scopes"][0]["unreadable_snapshots"]) == 3
