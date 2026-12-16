"""Unit tests for canonical-team merge evidence, gate and apply decisions.

The database behaviour (guards, resolver, readers) is covered by
tests/integration/test_team_merge*.py; these tests pin the Python decisions
against a scripted connection.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from football.product import team_merge
from football.product.team_merge import (
    _classify_pair,
    _season_report,
    apply_merge,
    census,
    football_season,
    preview,
    reverse_merge,
)
from psycopg import Connection

SURVIVOR = UUID(int=1)
ABSORBED = UUID(int=2)
COMPETITION = UUID(int=3)
SEASON = UUID(int=4)
OPP_S = UUID(int=4)
OPP_A = UUID(int=5)
KICKOFF = datetime(2024, 9, 14, 13, 30, tzinfo=UTC)


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def fetchall(self) -> list[Any]:
        return self.rows

    def fetchone(self) -> Any:
        return self.rows[0] if self.rows else None

    def __iter__(self) -> Iterator[Any]:
        return iter(self.rows)

    @property
    def rowcount(self) -> int:
        return len(self.rows)


class _Transaction:
    force_rollback = False


class FakeConnection:
    """Answers each statement from the first rule whose marker it contains."""

    def __init__(self, rules: list[tuple[str, Any]]) -> None:
        self.rules = rules
        self.statements: list[str] = []
        self.transactions: list[_Transaction] = []
        self.read_only = False

    def execute(self, query: str, params: Any = None) -> _Result:
        self.statements.append(query)
        for marker, answer in self.rules:
            if marker in query:
                rows = answer(params) if callable(answer) else answer
                return _Result(list(rows))
        return _Result([])

    @contextmanager
    def cursor(self, row_factory: Any = None) -> Iterator[FakeConnection]:
        yield self

    @contextmanager
    def transaction(self) -> Iterator[_Transaction]:
        transaction = _Transaction()
        self.transactions.append(transaction)
        yield transaction

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def written(self, marker: str) -> int:
        return sum(marker in statement for statement in self.statements)


def _c(fake: FakeConnection) -> Connection[Any]:
    """The scripted connection, typed as the real one the code under test takes."""
    return cast("Connection[Any]", fake)


def _pair(**changes: Any) -> dict[str, Any]:
    pair = {
        "absorbed_fixture": UUID(int=100),
        "survivor_fixture": UUID(int=200),
        "competition_id": COMPETITION,
        "kickoff_at": KICKOFF,
        "absorbed_status": "FINISHED",
        "survivor_status": "FINISHED",
        "absorbed_home": 2,
        "absorbed_away": 1,
        "survivor_home": 2,
        "survivor_away": 1,
        "same_side": True,
        "absorbed_opponent": OPP_A,
        "survivor_opponent": OPP_S,
        "absorbed_in_history": True,
        "survivor_in_history": True,
    }
    return pair | changes


def test_football_season_buckets_july_to_june() -> None:
    assert football_season(datetime(2024, 7, 1, tzinfo=UTC)) == "2024-25"
    assert football_season(datetime(2025, 6, 30, tzinfo=UTC)) == "2024-25"


def test_classify_pair_keeps_the_survivor_copy_and_retires_the_absorbed_one() -> None:
    outcome = _classify_pair(_pair())
    assert outcome.failures == () and outcome.exact
    assert outcome.ineligible == {
        "fixture_id": str(UUID(int=100)),
        "representative_fixture_id": str(UUID(int=200)),
    }
    assert outcome.record["season"] == "2024-25"


def test_classify_pair_never_retires_the_only_eligible_copy() -> None:
    outcome = _classify_pair(_pair(survivor_in_history=False))
    assert outcome.record["representative_fixture_id"] == str(UUID(int=100))
    assert outcome.ineligible is None


def test_classify_pair_reports_side_and_score_conflicts() -> None:
    outcome = _classify_pair(_pair(same_side=False, survivor_home=0))
    assert outcome.failures == (
        f"SIDE_CONFLICT:{UUID(int=100)}",
        f"SCORE_CONFLICT:{UUID(int=100)}",
    )
    assert not outcome.exact


def test_unscored_pair_does_not_count_as_an_exact_match() -> None:
    result = _classify_pair(_pair(absorbed_home=None, absorbed_away=None))
    assert not result.exact
    assert result.failures == (f"UNSCORED_PAIR:{UUID(int=100)}",)


def test_season_report_requires_the_threshold_or_every_fixture_of_a_short_side() -> None:
    seasons = [
        {
            "competition_id": "c",
            "season": "2024-25",
            "survivor_fixtures": 10,
            "absorbed_fixtures": 9,
        },
        {
            "competition_id": "cup",
            "season": "2024-25",
            "survivor_fixtures": 2,
            "absorbed_fixtures": 5,
        },
    ]
    from collections import Counter

    report, failures = _season_report(
        seasons, Counter({("c", "2024-25"): 2, ("cup", "2024-25"): 2}), 3
    )
    assert [row["required_pairs"] for row in report] == [3, 2]
    assert failures == ["SEASON_BELOW_THRESHOLD:c:2024-25:2"]


def _census_rows() -> list[tuple[Any, ...]]:
    rows = []
    for n in range(3):
        rows.append(
            (
                UUID(int=10 + n),
                UUID(int=20 + n),
                COMPETITION,
                SURVIVOR,
                ABSORBED,
                OPP_S,
                OPP_A,
                KICKOFF + timedelta(days=n * 7),
            )
        )
    # A coincidence: two unrelated matches with the same kickoff and score.
    rows.append(
        (
            UUID(int=30),
            UUID(int=31),
            COMPETITION,
            UUID(int=40),
            UUID(int=41),
            UUID(int=42),
            UUID(int=43),
            KICKOFF,
        )
    )
    return rows


def test_census_separates_consistent_duplicates_from_coincidences() -> None:
    connection = FakeConnection(
        [
            ("FROM football.product_eligible_history_at", _census_rows()),
            ("FROM football.product_teams", [(SURVIVOR, "Club"), (ABSORBED, "Club FC")]),
        ]
    )
    result = census(_c(connection), 3)
    assert result["same_match_pairs"] == 4
    assert result["consistent_fixture_pairs"] == 3
    assert result["unexplained_fixture_pairs"] == 1
    assert result["candidate_team_pairs"] == 2  # the club and its opponent
    assert result["teams_in_several_candidate_pairs"] == 0
    assert result["consistent_pairs_by_competition"] == {str(COMPETITION): 3}
    with pytest.raises(ValueError):
        census(_c(connection), 1)


def test_census_counts_distinct_kickoffs_and_supports_an_already_shared_side() -> None:
    rows = [
        (
            UUID(int=10 + n),
            UUID(int=20 + n),
            COMPETITION,
            SURVIVOR,
            ABSORBED,
            OPP_S,
            OPP_S,
            KICKOFF + timedelta(days=n // 2),
        )
        for n in range(6)
    ]
    connection = FakeConnection([("FROM football.product_eligible_history_at", rows)])
    assert census(_c(connection), 4)["candidate_team_pairs"] == 0
    result = census(_c(connection), 3)
    assert result["candidates"][0]["shared_pairs"] == 3
    assert result["consistent_fixture_pairs"] == 6


def test_validation_keeps_multi_id_groups_and_held_resolutions_in_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    census_result = {
        "candidates": [
            {"teams": [str(SURVIVOR), str(ABSORBED)]},
            {"teams": [str(ABSORBED), str(UUID(int=6))]},
            {"teams": [str(OPP_S), str(OPP_A)]},
        ],
        "thresholds": {"min_shared_pairs": 5},
    }
    monkeypatch.setattr(
        team_merge,
        "preview",
        lambda *_: {
            "evidence": {"pairs": PLANNED_PAIRS, "gate": {"passed": True}},
            "evidence_sha256": "a" * 64,
        },
    )
    fake = _apply_connection(
        [], [(PLANNED_PAIRS[0]["absorbed_fixture_id"], "x", "AMBIGUOUS_QUARANTINED")]
    )
    team_merge._validate_candidates(_c(fake), census_result, 3)
    assert census_result["validation_counts"] == {
        "MULTI_ID_REVIEW": 2,
        "FIXTURE_RESOLUTION_HELD": 1,
    }
    assert fake.written("INSERT INTO") == 0


def _preview_connection(
    *, meetings: int = 0, survivor_ids: list[str] | None = None
) -> FakeConnection:
    def copies(params: dict[str, Any]) -> list[tuple[Any, ...]]:
        team, opponent, base = (
            (SURVIVOR, OPP_S, 200) if params["team"] == SURVIVOR else (ABSORBED, OPP_A, 100)
        )
        return [
            (UUID(int=base + n), COMPETITION, KICKOFF + timedelta(days=n), "FINISHED", 2, 1)
            + (team, opponent)
            for n in range(3)
        ]

    def flags(params: tuple[list[UUID]]) -> list[tuple[Any, ...]]:
        return [(fixture, True, False, SEASON, True, True) for fixture in params[0]]

    def season_fixtures(params: dict[str, Any]) -> list[tuple[Any, ...]]:
        return [(COMPETITION, KICKOFF)] * 3

    def providers(params: tuple[UUID]) -> list[tuple[str, str]]:
        if params[0] == SURVIVOR:
            return [(code, value) for code, value in (("api", "1"),)] + [
                ("hist", value) for value in (survivor_ids or [])
            ]
        return [("hist", "h1")]

    return FakeConnection(
        [
            ("SELECT count(*),", [(3, 3, 1)]),
            ("WHERE f.home_team_id = %(team)s", copies),
            ("pf.fixture_id=f.id", flags),
            ("SELECT competition_id,kickoff_at FROM football.product_fixtures", season_fixtures),
            ("(home_team_id,away_team_id) IN", [(meetings,)]),
            ("FROM football.team_provider_mappings m", providers),
            ("FROM football.product_teams", [(SURVIVOR, "Club"), (ABSORBED, "Club FC")]),
        ]
    )


def test_preview_builds_reproducible_evidence_and_passes_the_gate() -> None:
    result = preview(_c(_preview_connection()), SURVIVOR, ABSORBED, 3)
    evidence = result["evidence"]
    assert evidence["gate"] == {"passed": True, "failures": []}
    assert evidence["contract"] == "ProductTeamMergeV1"
    assert len(evidence["pairs"]) == 3
    assert len(result["impact"]["history_rows_becoming_ineligible"]) == 3
    assert result["impact"]["split_opponents"][0]["pairs"] == 3
    again = preview(_c(_preview_connection()), SURVIVOR, ABSORBED, 3)
    assert again["evidence_sha256"] == result["evidence_sha256"]


def test_preview_fails_on_meetings_provider_conflicts_and_bad_arguments() -> None:
    failures = preview(
        _c(_preview_connection(meetings=1, survivor_ids=["h9"])),
        SURVIVOR,
        ABSORBED,
        3,
    )["evidence"]["gate"]["failures"]
    assert "TEAMS_MEET:1" in failures and "PROVIDER_ID_CONFLICT:hist" in failures
    with pytest.raises(ValueError):
        preview(_c(_preview_connection()), SURVIVOR, SURVIVOR, 3)
    with pytest.raises(ValueError):
        preview(_c(_preview_connection()), SURVIVOR, ABSORBED, 0)


PLANNED_PAIRS = [
    {
        "absorbed_fixture_id": str(UUID(int=100 + n)),
        "survivor_fixture_id": str(UUID(int=200 + n)),
        "representative_fixture_id": str(UUID(int=200 + n)),
        "competition_id": str(COMPETITION),
    }
    for n in range(2)
]


@pytest.fixture
def planned(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "evidence": {"gate": {"passed": True, "failures": []}, "pairs": PLANNED_PAIRS},
        "evidence_sha256": "a" * 64,
    }
    monkeypatch.setattr(team_merge, "preview", lambda *_args: plan)
    monkeypatch.setattr(team_merge, "acquire_locks", lambda *_args: None)
    return plan


def _apply_connection(current: list[Any], resolutions: list[Any]) -> FakeConnection:
    return FakeConnection(
        [
            ("product_team_merge_current", current),
            # Only the resolutions of the fixtures asked about, as the query does.
            (
                "SELECT member_fixture_id::text",
                lambda params: [row for row in resolutions if row[0] in params[0]],
            ),
            ("INSERT INTO football.product_team_merge_decisions", [(UUID(int=900),)]),
        ]
    )


def test_apply_plans_without_writing(planned: dict[str, Any]) -> None:
    connection = _apply_connection([], [])
    result = apply_merge(_c(connection), SURVIVOR, ABSORBED, 3, "ref", confirm=False)
    assert result["status"] == "PLANNED"
    assert connection.transactions[0].force_rollback
    assert connection.written("INSERT INTO") == 0


def test_apply_records_the_decision_and_one_resolution_per_pair(planned: dict[str, Any]) -> None:
    connection = _apply_connection([], [])
    result = apply_merge(_c(connection), SURVIVOR, ABSORBED, 3, "ref", confirm=True)
    assert result["status"] == "APPLIED" and result["resolved_pairs"] == 2
    assert result["decision_id"] == str(UUID(int=900))
    assert connection.written("INSERT INTO football.product_team_merge_decisions") == 1
    assert connection.written("'DUPLICATE_RESOLVED'") == 2
    assert not connection.transactions[0].force_rollback


def test_apply_is_idempotent_and_refuses_conflicting_states(planned: dict[str, Any]) -> None:
    resolved = [
        (pair["absorbed_fixture_id"], pair["representative_fixture_id"], "DUPLICATE_RESOLVED")
        for pair in PLANNED_PAIRS
    ]
    merged = [(UUID(int=900), "MERGED", SURVIVOR, "a" * 64)]
    connection = _apply_connection(merged, resolved)
    again = apply_merge(_c(connection), SURVIVOR, ABSORBED, 3, "ref", confirm=True)
    assert again["status"] == "ALREADY_APPLIED" and connection.written("INSERT INTO") == 0

    incomplete = apply_merge(
        _c(_apply_connection(merged, [])),
        SURVIVOR,
        ABSORBED,
        3,
        "ref",
        confirm=True,
    )
    assert incomplete["status"] == "REFUSED_INCOMPLETE_EARLIER_APPLY"
    elsewhere = apply_merge(
        _c(_apply_connection([(UUID(int=901), "MERGED", UUID(int=77), "b" * 64)], [])),
        SURVIVOR,
        ABSORBED,
        3,
        "ref",
        confirm=True,
    )
    assert elsewhere["status"] == "REFUSED_MERGED_ELSEWHERE"
    held = apply_merge(
        _c(
            _apply_connection(
                [], [(PLANNED_PAIRS[0]["absorbed_fixture_id"], "x", "AMBIGUOUS_QUARANTINED")]
            )
        ),
        SURVIVOR,
        ABSORBED,
        3,
        "ref",
        confirm=True,
    )
    assert held["status"] == "REFUSED_HELD"
    assert held["blocked"] == [
        f"RESOLUTION_HELD:{PLANNED_PAIRS[0]['absorbed_fixture_id']}:AMBIGUOUS_QUARANTINED"
    ]
    planned["evidence"]["gate"] = {"passed": False, "failures": ["TEAMS_MEET:1"]}
    gate = apply_merge(_c(_apply_connection([], [])), SURVIVOR, ABSORBED, 3, "ref", confirm=True)
    assert gate["status"] == "REFUSED_GATE"
    with pytest.raises(ValueError):
        apply_merge(_c(_apply_connection([], [])), SURVIVOR, ABSORBED, 3, " ", confirm=True)


def test_reverse_plans_records_and_refuses_without_a_merge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(team_merge, "acquire_locks", lambda *_args: None)

    def connection(current: list[Any]) -> FakeConnection:
        return FakeConnection(
            [
                ("product_team_merge_current", current),
                ("SELECT count(*) FROM football.fixture_identity_resolutions", [(2,)]),
                ("INSERT INTO football.product_team_merge_decisions", [(UUID(int=901),)]),
            ]
        )

    merged = [(UUID(int=900), "MERGED", SURVIVOR)]
    plan = reverse_merge(_c(connection(merged)), ABSORBED, "ref", confirm=False)
    assert plan["status"] == "PLANNED" and plan["resolutions_to_deactivate"] == 2
    recording = connection(merged)
    done = reverse_merge(_c(recording), ABSORBED, "ref", confirm=True)
    assert done["status"] == "REVERSED" and done["decision_id"] == str(UUID(int=901))
    assert recording.written("SET active=false") == 1
    assert (
        reverse_merge(_c(connection([])), ABSORBED, "ref", confirm=True)["status"] == "NOT_MERGED"
    )
    with pytest.raises(ValueError):
        reverse_merge(_c(connection(merged)), ABSORBED, "", confirm=True)


def test_cli_entry_points_print_and_return_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[FakeConnection] = []

    def connect(_url: str) -> FakeConnection:
        opened.append(FakeConnection([]))
        return opened[-1]

    monkeypatch.setattr("football.product.team_merge.psycopg.connect", connect)
    monkeypatch.setattr(
        team_merge, "census", lambda *_, **_kw: {"candidates": [], "same_match_pairs": 0}
    )
    evidence = {
        "names": {},
        "gate": {"passed": False, "failures": ["X"]},
        "pairs": [],
        "seasons": [],
    }
    monkeypatch.setattr(
        team_merge,
        "preview",
        lambda *_: {
            "evidence": evidence,
            "evidence_sha256": "s",
            "impact": {"teams": {}, "history_rows_becoming_ineligible": [], "split_opponents": []},
        },
    )
    monkeypatch.setattr(team_merge, "apply_merge", lambda *_a, **_k: {"status": "APPLIED"})
    monkeypatch.setattr(team_merge, "reverse_merge", lambda *_a, **_k: {"status": "NOT_MERGED"})

    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command")
    team_merge.add_census_arguments(commands.add_parser("census"))
    team_merge.add_preview_arguments(commands.add_parser("preview"))
    team_merge.add_apply_arguments(commands.add_parser("apply"))
    team_merge.add_reverse_arguments(commands.add_parser("reverse"))
    ids = ["--survivor", str(SURVIVOR), "--absorbed", str(ABSORBED), "--min-pairs-per-season", "3"]

    def run(argv: list[str]) -> argparse.Namespace:
        args = parser.parse_args(argv)
        args.database_url = "postgresql://unused"
        return args

    output = tmp_path / "census.json"
    assert team_merge.run_census(run(["census", "--min-shared", "5", "--output", str(output)])) == 0
    assert json.loads(output.read_text())["same_match_pairs"] == 0
    assert opened[-1].read_only
    assert team_merge.run_preview(run(["preview", *ids, "--output", str(tmp_path / "p.json")])) == 3
    assert team_merge.run_apply(run(["apply", *ids, "--approval-reference", "ref"])) == 0
    assert (
        team_merge.run_reverse(
            run(["reverse", "--absorbed", str(ABSORBED), "--approval-reference", "r"])
        )
        == 3
    )
    assert '"status": "APPLIED"' in capsys.readouterr().out


def test_a_finished_copy_may_be_served_by_an_awarded_one_but_not_by_an_unfinished_one() -> None:
    """#1163, 30 April 2023: a FINISHED 3-0 (not eligible history) and the served
    AWARDED 3-0 state the same result. The merge goes ahead and keeps both claims; a
    served copy that states no final would hide the result, so that pair is held."""
    finished_into_awarded = _classify_pair(
        _pair(
            absorbed_in_history=False,
            survivor_status="AWARDED",
            absorbed_home=3,
            absorbed_away=0,
            survivor_home=3,
            survivor_away=0,
        )  # fmt: skip
    )
    assert finished_into_awarded.record["representative_fixture_id"] == str(UUID(int=200))
    assert finished_into_awarded.failures == ()
    awarded_into_finished = _classify_pair(
        _pair(survivor_in_history=False, survivor_status="AWARDED")
    )
    assert awarded_into_finished.record["representative_fixture_id"] == str(UUID(int=100))
    assert awarded_into_finished.failures == ()
    unserved = _classify_pair(_pair(absorbed_in_history=False, survivor_status="ABANDONED"))
    assert unserved.failures == (f"FINAL_RESULT_UNSERVED:{UUID(int=100)}",)
    # A status difference never excuses a score conflict.
    scores = _classify_pair(_pair(absorbed_in_history=False, survivor_status="AWARDED",
                                  survivor_home=0))  # fmt: skip
    assert scores.failures == (f"SCORE_CONFLICT:{UUID(int=100)}",)


def test_prefer_served_final_keeps_finished_copy_over_stale_scheduled_copy() -> None:
    outcome = _classify_pair(
        _pair(
            absorbed_in_history=False,
            survivor_in_history=False,
            survivor_status="SCHEDULED",
            survivor_home=None,
            survivor_away=None,
            absorbed_status="FINISHED",
            absorbed_home=3,
            absorbed_away=1,
            absorbed_lineage=(UUID(int=300), True, True),
            survivor_lineage=(UUID(int=300), True, True),
        )
    )
    assert outcome.record["representative_fixture_id"] == str(UUID(int=100))
    assert outcome.record["member_fixture_id"] == str(UUID(int=200))
    assert outcome.failures == (f"UNSCORED_PAIR:{UUID(int=100)}",)


def test_preview_excuses_unscored_pair_when_seasons_are_proven(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    season_dt = datetime(2025, 10, 1, 15, 0, tzinfo=UTC)
    pairs = [
        _pair(
            absorbed_fixture=UUID(int=100 + n),
            survivor_fixture=UUID(int=200 + n),
            kickoff_at=season_dt + timedelta(days=n * 7),
            same_kickoff=True,
        )
        for n in range(5)
    ]
    pairs.append(
        _pair(
            absorbed_fixture=UUID(int=199),
            survivor_fixture=UUID(int=299),
            kickoff_at=datetime(2026, 12, 5, 15, 0, tzinfo=UTC),
            same_kickoff=True,
            absorbed_in_history=False,
            survivor_in_history=False,
            survivor_status="SCHEDULED",
            survivor_home=None,
            survivor_away=None,
            absorbed_status="FINISHED",
            absorbed_home=3,
            absorbed_away=1,
            absorbed_lineage=(UUID(int=300), True, True),
            survivor_lineage=(UUID(int=300), True, True),
        )
    )
    monkeypatch.setattr(team_merge, "_pair_fixtures", lambda *_args: pairs)
    monkeypatch.setattr(
        team_merge,
        "_season_rows",
        lambda *_args: [
            {
                "competition_id": str(COMPETITION),
                "season": "2025-26",
                "survivor_fixtures": 6,
                "absorbed_fixtures": 6,
            }
        ],
    )
    monkeypatch.setattr(team_merge, "_providers", lambda *_args: {})
    monkeypatch.setattr(team_merge, "_settled_representatives", lambda *_args: {})
    monkeypatch.setattr(team_merge, "_unpaired_same_date", lambda *_args: [])
    monkeypatch.setattr(team_merge, "_impact", lambda *_args: {})
    monkeypatch.setattr(team_merge, "_team_names", lambda *_args: {})
    connection = FakeConnection(
        [
            ("product_fixtures", [(0,)]),
            ("product_result_quarantines", []),
        ]
    )
    result = team_merge.preview(_c(connection), SURVIVOR, ABSORBED, 5)
    assert result["evidence"]["gate"]["passed"] is True
    assert result["evidence"]["gate"]["failures"] == []
