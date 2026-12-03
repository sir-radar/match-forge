import io
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest
from football.product import fixture_duplicate_audit
from football.product.competition_structure import RoundStructure, normalize_round
from football.product.fixture_duplicate_audit import (
    _clusters,
    _possible_pair,
    _structured_round_pair,
)
from psycopg import Connection


def test_audit_keeps_candidate_links_in_one_cluster_without_pairwise_assumptions() -> None:
    first, second, third, fourth, fifth = (UUID(int=value) for value in range(1, 6))
    assert list(_clusters({(first, second), (third, second), (fourth, fifth)})) == [
        [first, second, third],
        [fourth, fifth],
    ]


def test_candidate_discovery_includes_season_mismatch_and_distant_same_round() -> None:
    start = datetime(2026, 11, 15, tzinfo=UTC)
    left = {
        "competition_id": UUID(int=1),
        "season_id": UUID(int=2),
        "kickoff_at": start,
        "round_name": "11",
    }
    right = {
        **left,
        "season_id": UUID(int=3),
        "kickoff_at": start + timedelta(hours=25),
    }
    window = timedelta(days=7)
    assert _possible_pair(left, right, window)
    right.update(kickoff_at=start + timedelta(days=50), season_id=left["season_id"])
    right["round_name"] = "Regular Season - 11"
    assert _possible_pair(left, right, window)
    right["round_name"] = "Regular Season - 12"
    assert not _possible_pair(left, right, window)


def _semantic_pair(left: dict[str, object], right: dict[str, object]) -> bool:
    labels = [left["round_name"], right["round_name"]]
    rounds: dict[str | None, RoundStructure] = {
        label: normalize_round(label) for label in labels if isinstance(label, str)
    }
    return _structured_round_pair(left, right, rounds)


def test_semantic_round_pairs_preserve_edition_stage_leg_and_group() -> None:
    left: dict[str, object] = {
        "competition_id": UUID(int=1),
        "season_id": UUID(int=2),
        "round_name": "Clausura - Round 21",
    }
    right = {**left, "round_name": "Clausura Jornada 21"}
    assert _semantic_pair(left, right)
    assert not _semantic_pair(left, dict(right, season_id=UUID(int=3)))
    assert not _semantic_pair(left, dict(right, competition_id=UUID(int=3)))
    for different_round in ("Apertura - 21", "Jornada 21", "Clausura Round 22"):
        assert not _semantic_pair(left, dict(right, round_name=different_round))
    assert _semantic_pair(
        dict(left, round_name="Quarterfinals - First Leg"),
        dict(right, round_name="1/4 Finals Leg 1"),
    )
    assert not _semantic_pair(
        dict(left, round_name="Quarterfinals - First Leg"),
        dict(right, round_name="1/4 Finals Leg 2"),
    )
    assert not _semantic_pair(
        dict(left, round_name="Group A - Round 21"), dict(right, round_name="Group B - Jornada 21")
    )


def test_structured_only_links_keep_existing_proof_clusters_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = datetime(2026, 9, 1, tzinfo=UTC)
    context = {
        "competition_id": UUID(int=1),
        "season_id": UUID(int=2),
        "home_team_id": UUID(int=3),
        "away_team_id": UUID(int=4),
    }
    first, second, third = (UUID(int=value) for value in range(5, 8))
    rows = [
        dict(context, fixture_id=first, kickoff_at=start, round_name="Round 20"),
        dict(
            context,
            fixture_id=second,
            kickoff_at=start + timedelta(days=1),
            round_name="Clausura - Round 21",
        ),
        dict(
            context,
            fixture_id=third,
            kickoff_at=start + timedelta(days=50),
            round_name="Clausura Jornada 21",
        ),
    ]
    monkeypatch.setattr(fixture_duplicate_audit, "_fixture_rows", lambda *_: iter(rows))
    output = io.StringIO()
    counts: Counter[str] = Counter()
    edges = set(
        fixture_duplicate_audit._occurrence_pairs(
            Mock(spec=Connection), 500, timedelta(days=7), counts, output
        )
    )
    assert list(_clusters(edges)) == [[first, second]]
    assert counts["structured_round_candidates"] == 1
    record = json.loads(output.getvalue())
    assert record["kind"] == "round_candidate"
    assert [member["fixture_id"] for member in record["members"]] == [str(second), str(third)]
    assert record["members"][0]["round_structure"]["raw"] == "Clausura - Round 21"
