"""What recovery may admit and how it groups work, without a database (#1207)."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from football.product.competition_identity import competition_name_variants, names_agree
from football.product.competition_identity_aliases import CURATED_COMPETITION_ALIASES
from football.product.competition_redirects import _cup_beside_league
from football.product.external_match_investigation import (
    _candidate_contradictions,
    _match_api_football_league,
    build_investigation_detail,
)
from football.product.external_match_recovery import (
    _agreed,
    _cases,
    _held_candidate,
    _near_miss,
)
from football.product.external_prediction_matching import SourcePrediction, decide

KICKOFF = datetime(2026, 12, 12, 15, tzinfo=UTC)
COUNTRIES = frozenset({"spain", "portugal", "england"})


def _held(**changes: Any) -> dict[str, Any]:
    return {
        "provider_code": "soccerway", "provider_match_id": "1",
        "provider_home_team_name": "Pamplona", "provider_away_team_name": "Eibar",
        "provider_competition_name": "Segunda Division", "kickoff_at": KICKOFF,
        "competition_id": None, "competition_name": None, "country": None,
        "competition_type": None, "division": None, "home_team_id": None, "away_team_id": None,
        "home_names": None, "away_names": None, "home_aliases": None, "away_aliases": None,
    } | changes  # fmt: skip


def _matched(source: SourcePrediction, **changes: Any) -> bool:
    key = uuid4()
    return decide(source, [_held_candidate(key, _held(**changes))], COUNTRIES).fixture_id == key


def _source(**changes: Any) -> SourcePrediction:
    values: dict[str, Any] = {
        "source_code": "soccervital", "prediction_date": KICKOFF.date(),
        "competition": "Spain Segunda Division", "home_team": "Pamplona", "away_team": "Eibar",
    } | changes  # fmt: skip
    return SourcePrediction(**values)


@pytest.mark.parametrize(
    ("source", "observation", "matched"),
    [
        ({}, {}, True),
        ({}, {"country": "Spain", "competition_name": "Segunda División"}, True),
        # The provider's competition is mapped to another country.
        ({}, {"country": "Portugal", "competition_name": "Segunda Liga"}, False),
        # A name the provider's mapped team holds, not the one it printed.
        ({"home_team": "Osasuna"}, {}, False),
        ({"home_team": "Osasuna"}, {"home_names": ["Osasuna"]}, True),
        # Two days out, and within the neighbouring midnight.
        ({}, {"kickoff_at": KICKOFF + timedelta(days=2)}, False),
        (
            {"prediction_date": date(2026, 12, 11)},
            {"kickoff_at": datetime(2026, 12, 12, 0, 30, tzinfo=UTC)},
            True,
        ),
        # The source's own kickoff contradicts the provider's.
        ({"source_kickoff_at": KICKOFF + timedelta(hours=3)}, {}, False),
        ({"competition": "Spain Segunda Division 2026/2027"}, {}, True),
        ({"competition": "Spain Segunda Division 2024/2025"}, {}, False),
        # The other way round is another match.
        ({"home_team": "Eibar", "away_team": "Pamplona"}, {}, False),
    ],
)
def test_a_held_observation_needs_the_matchers_own_agreement(
    source: dict[str, Any], observation: dict[str, Any], matched: bool
) -> None:
    assert _matched(_source(**source), **observation) is matched


def test_providers_must_agree_on_the_kickoff_and_the_strongest_is_replayed() -> None:
    soccerway = _held()
    fotmob = _held(provider_code="fotmob", kickoff_at=KICKOFF + timedelta(minutes=30))
    order = ["soccerway", "fotmob"]
    assert _agreed([fotmob, soccerway], order) is soccerway
    assert _agreed([fotmob], order) is fotmob
    late = _held(provider_code="fotmob", kickoff_at=KICKOFF + timedelta(hours=5))
    assert _agreed([soccerway, late], order) is None


def test_predictions_of_one_match_share_one_repair() -> None:
    candidates = [UUID(int=1), UUID(int=2)]
    base = {"source_code": "a", "prediction_date": KICKOFF.date(), "competition_text": "X",
            "home_team_text": "H", "away_team_text": "A"}  # fmt: skip
    rows = [
        base | {"category": "AMBIGUOUS", "candidate_fixture_ids": candidates},
        base | {"category": "AMBIGUOUS", "candidate_fixture_ids": candidates[::-1],
                "source_code": "b"},
        base | {"category": "AMBIGUOUS", "candidate_fixture_ids": candidates[:1]},
        base | {"category": "MISSING", "candidate_fixture_ids": []},
        base | {"category": "MISSING", "candidate_fixture_ids": []},
        base | {"category": "MISSING", "candidate_fixture_ids": [], "away_team_text": "B"},
    ]  # fmt: skip
    assert [len(case) for case in _cases(rows)] == [2, 1, 2, 1]


def test_a_near_miss_is_one_exact_team_on_the_sources_day() -> None:
    candidate = {"fixture_id": "f", "home_rule": "EXACT", "away_rule": None,
                 "date_relation": "SAME_DAY", "competition_relation": "COMPATIBLE",
                 "home_team": "Arsenal", "away_team": "Spurs"}  # fmt: skip
    assert _near_miss({"candidates": [candidate]}) == {
        "near_fixture_id": "f", "unmatched_side": "away", "catalogue_teams": ["Arsenal", "Spurs"]
    }  # fmt: skip
    for change in ({"date_relation": "ADJACENT_DAY"}, {"home_rule": "VARIANT"},
                   {"competition_relation": "CONFLICT"}):  # fmt: skip
        assert _near_miss({"candidates": [candidate | change]}) is None
    assert _near_miss({}) is None


@pytest.mark.parametrize(
    ("copy", "alias", "root", "refused"),
    [
        ("QSL Cup", "QSL", "Stars League", True),
        ("LaLiga", "La Liga", "La Liga", False),
        ("League Cup", "J-League Cup", "J-League Cup", False),
        ("Copa Libertadores", "Libertadores", "Libertadores", False),
    ],
)
def test_a_cup_is_not_a_copy_of_the_league_it_is_named_after(
    copy: str, alias: str, root: str, refused: bool
) -> None:
    pairs = [
        (a, b)
        for a in competition_name_variants(copy)
        for b in competition_name_variants(alias)
        if names_agree(a, b)
    ]
    assert all(_cup_beside_league(a, b, root) is refused for a, b in pairs)
    assert pairs or not refused


def test_candidate_contradictions_and_investigation_detail() -> None:
    clean = {"conflicting_evidence": ["COMPETITION_UNCONFIRMED"], "category_unconfirmed": False}
    assert _candidate_contradictions(clean) == []

    contradicted = {
        "conflicting_evidence": ["COMPETITION_CONFLICT", "KICKOFF_MISMATCH"],
        "category_unconfirmed": True,
        "orientation": "REVERSED",
    }
    assert _candidate_contradictions(contradicted) == [
        "CATEGORY_UNCONFIRMED",
        "COMPETITION_CONFLICT",
        "KICKOFF_MISMATCH",
        "ORIENTATION_REVERSED",
    ]

    detail = build_investigation_detail(
        source=_source(),
        evidence={"reason": "MULTIPLE_CANDIDATES", "candidates": [{"fixture_id": "f1"}]},
        providers_consulted=[{"provider": "api_football", "status": "OK"}],
        contradictions=["COMPETITION_CONFLICT"],
    )
    assert detail["candidates_examined"][0]["fixture_id"] == "f1"
    assert detail["providers_consulted"][0]["provider"] == "api_football"
    assert detail["contradictions"] == ["COMPETITION_CONFLICT"]
    assert detail["missing_evidence"] == "MULTIPLE_CANDIDATES"


def test_api_football_league_matching_for_range_batching() -> None:
    rows = [("La Liga", "Spain", "140", date(2026, 8, 1))]
    req = _source(competition="LaLiga", prediction_date=date(2026, 12, 12))
    assert _match_api_football_league(req, rows) == (140, 2026)


def test_curated_competition_aliases_cover_required_variations() -> None:
    all_names = {
        name
        for item in CURATED_COMPETITION_ALIASES
        for name in (*item.names, *(n for vals in item.aliases.values() for n in vals))
    }
    for expected in (
        "LaLiga",
        "La Liga",
        "FAW Welsh Cup",
        "Welsh Cup",
        "Bulgarian Cup",
        "David Kipiani Cup",
        "Georgian Cup",
        "Liga III - Serie 4",
        "Liga 3 - Seria 4",
    ):
        assert expected in all_names


def test_multiple_candidates_same_fixture_resolve_and_reassociate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from football.product import external_match_recovery as rec
    from football.product import fixture_matchday_duplicates as dup

    ids = [uuid4(), uuid4(), uuid4()]
    captured: list[list[UUID]] = []

    def fake_resolve(_conn: Any, fixture_ids: list[UUID]) -> dict[str, Any]:
        captured.append(list(fixture_ids))
        return {
            "resolved": 1,
            "competition_redirects": 0,
            "served": 1,
            "remaining": [],
            "dismissed": [],
            "failures": [],
        }

    monkeypatch.setattr(dup, "resolve_fixtures", fake_resolve)
    summary = rec._empty_summary()
    outcome = rec._resolve_candidates(object(), {"candidate_fixture_ids": ids}, summary)
    assert captured == [ids]
    assert outcome.repaired is True
    assert summary["duplicate_groups_resolved"] == 1

    monkeypatch.setattr(
        rec,
        "auto_associate_single_recommendation",
        lambda _c, _pid: (False, "AMBIGUOUS_CANDIDATES", {"contradictions": []}),
    )
    state, cause, detail = rec._resolve_rematch_state(
        object(),
        uuid4(),
        {"effective_match_status": "UNMATCHED", "conflicting": False, "finalized": False},
        {"classification": "CONTEXTUAL_MATCH", "basis": "POLICY", "policy_version": "V8"},
        _source(),
        outcome,
        summary,
        None,
    )
    assert (state, cause) == ("RESOLVED", "MATCHED")
    assert detail["after"] == outcome.cause
    assert summary["matched"] == 1
    assert summary["matched_after_recovery"] == 1


def test_multiple_candidates_distinct_fixtures_preserve_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from football.product import external_match_recovery as rec
    from football.product import fixture_matchday_duplicates as dup

    ids = [uuid4(), uuid4()]
    monkeypatch.setattr(
        dup,
        "resolve_fixtures",
        lambda _c, _ids: {
            "resolved": 0,
            "competition_redirects": 0,
            "served": 2,
            "remaining": [],
            "dismissed": [
                {
                    "fixture_ids": [str(i) for i in ids],
                    "blockers": ["PROVIDER_LISTS_SEPARATE_MATCHES"],
                }
            ],
            "failures": [],
        },
    )
    summary = rec._empty_summary()
    outcome = rec._resolve_candidates(object(), {"candidate_fixture_ids": ids}, summary)
    assert outcome.repaired is False
    assert outcome.state == "NEEDS_REVIEW"
    assert outcome.cause == "DISTINCT_FIXTURES"
    assert summary["duplicate_groups_resolved"] == 0

    monkeypatch.setattr(
        rec,
        "auto_associate_single_recommendation",
        lambda _c, _pid: (False, "AMBIGUOUS_CANDIDATES", {"contradictions": []}),
    )
    state, cause, detail = rec._resolve_rematch_state(
        object(),
        uuid4(),
        {"effective_match_status": "UNMATCHED", "conflicting": False, "finalized": False},
        {
            "classification": "NEEDS_REVIEW",
            "basis": "POLICY",
            "policy_version": "V8",
            "evidence": {
                "reason": "MULTIPLE_CANDIDATES",
                "candidates": [{"fixture_id": str(ids[0])}, {"fixture_id": str(ids[1])}],
            },
        },
        _source(),
        outcome,
        summary,
        None,
    )
    assert (state, cause) == ("NEEDS_REVIEW", "DISTINCT_FIXTURES")
    assert len(detail["investigation"]["candidates_examined"]) == 2
    assert detail["investigation"]["duplicate_checks"]["clusters"][0]["disposition"] == "DISMISSED"
    assert summary["owner_decision_required"] == 1


def test_unresolved_duplicate_owner_and_awaiting_evidence_never_force_matched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from football.product import external_match_recovery as rec
    from football.product import fixture_matchday_duplicates as dup

    ids = [uuid4(), uuid4()]
    for disposition, expected_state, expected_cause in (
        ("OWNER_DECISION", "NEEDS_REVIEW", "DUPLICATE_NEEDS_OWNER"),
        ("AWAITING_EVIDENCE", "WAITING", "DUPLICATE_AWAITING_EVIDENCE"),
    ):
        monkeypatch.setattr(
            dup,
            "resolve_fixtures",
            lambda _c, _ids, d=disposition: {
                "resolved": 0,
                "competition_redirects": 0,
                "served": 2,
                "remaining": [{"disposition": d, "fixture_ids": [str(i) for i in ids]}],
                "dismissed": [],
                "failures": [],
            },
        )
        outcome = rec._resolve_candidates(object(), {"candidate_fixture_ids": ids})
        assert outcome.state == expected_state
        assert outcome.cause == expected_cause
        assert outcome.repaired is False


def test_team_alias_repair_and_category_protection(monkeypatch: pytest.MonkeyPatch) -> None:
    from football.product import external_match_investigation as inv

    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        inv, "register_canonical_team_alias", lambda _cur, **kw: recorded.append(kw)
    )
    team_id = uuid4()
    comp_id = uuid4()
    base_candidate = {
        "fixture_id": str(uuid4()),
        "orientation": "HOME_AWAY",
        "competition_relation": "MATCH",
        "season_relation": "MATCH",
        "date_relation": "SAME_DAY",
        "identity_status": "VERIFIED",
        "home_rule": "EXACT",
        "away_rule": None,
        "home_team": "Cagliari",
        "away_team": "Venezia FC",
        "home_team_id": str(uuid4()),
        "away_team_id": str(team_id),
        "competition_id": str(comp_id),
        "competition_country": "Italy",
    }

    # Corroborated senior alias -> persisted
    assert (
        inv._repair_candidate_team_alias(
            object(), _source(home_team="Cagliari", away_team="Venezia"), base_candidate, {}
        )
        == 1
    )
    assert len(recorded) == 1
    assert recorded[0]["confidence"] == "CORROBORATED"

    # Women's, youth, reserve, and rival-club names -> strictly refused
    for bad_away, cat_away, known in (
        ("Arsenal Women", "Arsenal", {}),
        ("Arsenal U21", "Arsenal", {}),
        ("Arsenal B", "Arsenal", {}),
        ("Venezia", "Venezia FC", {"venezia": (uuid4(),)}),
    ):
        assert (
            inv._repair_candidate_team_alias(
                object(),
                _source(home_team="Cagliari", away_team=bad_away),
                {**base_candidate, "away_team": cat_away},
                known,
            )
            == 0
        )
    assert len(recorded) == 1


def test_provider_outage_and_concurrent_lock_safety(tmp_path: Path) -> None:
    from football.product.api_football import ApiFootballError
    from football.product.external_match_investigation import (
        DefaultLiveFixtureRetriever,
        LiveRetrievalResult,
    )
    from football.product.external_match_recovery import recover

    class FailingClient:
        def fixtures_for_range(self, *_a: Any, **_kw: Any) -> Any:
            raise ApiFootballError("API-Football quota or cooldown active")

    retriever = DefaultLiveFixtureRetriever(client=FailingClient())  # type: ignore[arg-type]
    result = LiveRetrievalResult()
    retriever._fetch_range(
        object(),
        object(),
        FailingClient(),
        140,
        2026,
        [date(2026, 12, 12)],
        result,  # type: ignore[arg-type]
    )
    assert result.provider_lookup_failures == 1
    assert result.providers_consulted[0]["status"] == "FAILED"

    class BusyConn:
        closed = False

        class info:
            transaction_status = 0

        def transaction(self) -> Any:
            class Tx:
                def __enter__(self) -> None:
                    return None

                def __exit__(self, *_a: Any) -> None:
                    return None

            return Tx()

        def execute(self, *_a: Any) -> Any:
            class Res:
                def fetchone(self) -> tuple[bool]:
                    return (False,)

            return Res()

    busy = recover(BusyConn(), tmp_path)  # type: ignore[arg-type]
    assert busy["status"] == "BUSY"


def test_append_auto_match_enqueues_settlement_refresh() -> None:
    from football.product.external_match_investigation import _append_auto_match

    executed: list[str] = []

    class FakeCursor:
        def execute(self, sql: str, _params: Any = None) -> None:
            executed.append(sql)

    _append_auto_match(
        FakeCursor(),
        uuid4(),
        {"context_match_id": uuid4()},
        {
            "fixture_id": str(uuid4()),
            "candidates": [{"fixture_id": str(uuid4()), "effective_fixture_id": str(uuid4())}],
        },
    )
    assert any("INSERT INTO football.external_prediction_context_matches" in s for s in executed)
    assert any("enqueue_external_prediction_refresh" in s for s in executed)


class _InerrorTx:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def __enter__(self) -> None:
        from psycopg.pq import TransactionStatus

        if self._conn.info.transaction_status == TransactionStatus.INERROR:
            raise RuntimeError("InFailedSqlTransaction")
        self._conn.events.append("tx_enter")

    def __exit__(self, *_a: Any) -> None:
        self._conn.events.append("tx_exit")


class _InerrorCursor:
    def __enter__(self) -> Any:
        return self

    def __exit__(self, *_a: Any) -> None:
        return None

    def execute(self, _sql: str, _params: Any = None) -> Any:
        return self

    def fetchone(self) -> dict[str, Any]:
        return {
            "effective_match_status": "UNMATCHED",
            "conflicting": False,
            "finalized": False,
            "classification": "UNMATCHED",
            "basis": "POLICY",
            "reason": "NO_MATCH",
            "evidence": {},
        }


class _InerrorConn:
    closed = False
    broken = False

    def __init__(self) -> None:
        from psycopg.pq import TransactionStatus

        self.events: list[str] = []
        self.info = type("_Info", (), {"transaction_status": TransactionStatus.IDLE})()

    def rollback(self) -> None:
        from psycopg.pq import TransactionStatus

        self.events.append("rollback")
        self.info.transaction_status = TransactionStatus.IDLE

    def commit(self) -> None:
        from psycopg.pq import TransactionStatus

        self.info.transaction_status = TransactionStatus.IDLE

    def transaction(self) -> _InerrorTx:
        return _InerrorTx(self)

    def cursor(self, **_kw: Any) -> _InerrorCursor:
        return _InerrorCursor()

    def execute(self, _sql: str, _params: Any = None) -> None:
        return None


def test_rematch_rolls_back_inerror_transaction_on_non_fatal_sql_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg
    from football.product import external_match_recovery, pair_failures
    from football.product.external_match_recovery import _Outcome, _rematch
    from psycopg.pq import TransactionStatus

    conn = _InerrorConn()

    def fail_rematch(*_a: Any, **_kw: Any) -> None:
        conn.info.transaction_status = TransactionStatus.INERROR
        raise psycopg.errors.ReadOnlySqlTransaction("read-only")

    monkeypatch.setattr(external_match_recovery, "reconcile_pending_prediction", fail_rematch)
    monkeypatch.setattr(pair_failures, "fatal", lambda *_a: False)
    monkeypatch.setattr(external_match_recovery, "source_facts", lambda *_a: object())
    monkeypatch.setattr(
        external_match_recovery,
        "_resolve_rematch_state",
        lambda *_a: ("WAITING", "REMATCH_FAILED", {}),
    )
    summary: dict[str, Any] = {"failed": 0, "open": {}, "unresolved_reasons": {}}
    _rematch(
        conn,  # type: ignore[arg-type]
        uuid4(),
        _Outcome("WAITING", "TEST", {}),
        object(),  # type: ignore[arg-type]
        summary,
    )
    assert summary["failed"] == 1
    assert conn.events[0] == "rollback"
    assert "tx_enter" in conn.events
