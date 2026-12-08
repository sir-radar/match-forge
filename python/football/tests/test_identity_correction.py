"""Team identity corrections: which retained facts may reconstruct a replaced mapping.

A replaced FotMob mapping is corrected only from adjacent, full-confidence mapping
versions of one native ID, and only from one uncontradicted retained fixture context.
The database-backed correction flow is covered by the integration suite.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from football.product import identity_correction as correction

CLOSED = (datetime.now(UTC) - timedelta(days=1)).isoformat()


def versions(**source: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    old = {"provider": "fotmob", "provider_team_id": "9", "team_id": "old",
           "mapping_method": "deterministic", "mapping_confidence": 1,
           "valid_to": CLOSED} | source  # fmt: skip
    new = {"provider": "fotmob", "provider_team_id": "9", "team_id": "new",
           "valid_from": CLOSED, "valid_to": None}  # fmt: skip
    return old, new


def test_adjacent_full_confidence_versions_of_one_native_may_be_replaced() -> None:
    correction._replacement_versions(*versions())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"provider": "espn"}, "same FotMob provider"),
        ({"provider_team_id": "10"}, "same native ID and a different projection"),
        ({"team_id": "new"}, "same native ID and a different projection"),
        ({"mapping_method": "fuzzy"}, "full-confidence legacy projection"),
        ({"mapping_confidence": 0.9}, "full-confidence legacy projection"),
        ({"valid_to": None}, "adjacent and the target current"),
        ({"valid_to": "2030-01-01T00:00:00+00:00"}, "adjacent and the target current"),
    ],
)
def test_replacement_refuses_versions_that_are_not_one_native_handover(
    change: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        correction._replacement_versions(*versions(**change))


def test_replacement_waits_until_the_closure_is_effective() -> None:
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    old, new = versions(valid_to=future)
    new["valid_from"] = future
    with pytest.raises(ValueError, match="not yet known to be effective"):
        correction._replacement_versions(old, new)


def match(identifier: str = "77", kickoff: str = "2030-03-01T15:00:00+00:00") -> dict[str, Any]:
    return {
        "id": identifier,
        "homeTeam": {"id": 1},
        "awayTeam": {"id": 2},
        "utcDate": kickoff,
        "area": {"name": "France"},
        "competition": {"code": "FL1"},
        "season": {"startDate": "2029-08-01", "endDate": "2030-05-31"},
    }


def test_retained_fixture_context_must_be_present_and_uncontradicted() -> None:
    page = {"matches": [match(), match("78")]}
    context, proof, row = correction._fixture([(page, {"sha256": "p"})], "football_data_org", "77")
    assert (context["home"], context["away"], context["league"]) == ("1", "2", "FL1")
    assert context["kickoff"] == datetime(2030, 3, 1, 15, tzinfo=UTC)
    assert proof == {"sha256": "p"} and row["id"] == "77"
    # The same match retained twice with one context is still one answer.
    again = [(page, {"sha256": "p"}), ({"matches": [match()]}, {"sha256": "q"})]
    assert correction._fixture(again, "football_data_org", "77")[0] == context
    moved = ({"matches": [match(kickoff="2030-03-02T15:00:00+00:00")]}, {"sha256": "r"})
    with pytest.raises(ValueError, match="missing or contradictory"):
        correction._fixture([*again, moved], "football_data_org", "77")
    with pytest.raises(ValueError, match="missing or contradictory"):
        correction._fixture([(page, {})], "football_data_org", "99")
    # Another provider's record shape is never read as this provider's.
    with pytest.raises(ValueError, match="missing or contradictory"):
        correction._fixture([(page, {})], "fotmob", "77")
