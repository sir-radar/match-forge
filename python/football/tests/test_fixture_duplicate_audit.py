from datetime import UTC, datetime, timedelta
from uuid import UUID

from football.product.fixture_duplicate_audit import _clusters, _possible_pair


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
