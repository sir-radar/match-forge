"""R09_STATS coverage: missing stays missing and corroborated values are reported apart."""

from __future__ import annotations

from football.product.statistics_coverage import RESOURCES, summarize_verified


def test_classes_are_counted_per_competition_season_and_resource() -> None:
    rows = []
    for metric in RESOURCES:
        missing = 6 if metric == "corners" else 8
        rows.append(("c1", "League", "s1", "2024/25", metric, "NO_FINAL_EVIDENCE", missing))
        rows.append(("c1", "League", "s1", "2024/25", metric, "ACCEPTED", 2))
    rows.append(("c1", "League", "s1", "2024/25", "corners", "SINGLE_SOURCE", 1))
    rows.append(("c1", "League", "s1", "2024/25", "corners", "DISPUTED", 1))
    report = summarize_verified(rows)
    (scope,) = report["competition_seasons"]
    assert scope["season_id"] == "s1"
    assert scope["verified_fixtures"] == 10
    corners = scope["resources"]["corners"]
    assert (corners["accepted"], corners["single_source"], corners["disputed"]) == (2, 1, 1)
    assert corners["with_value"] == 3 and corners["share_with_value"] == 0.3
    assert corners["share_accepted"] == 0.2
    assert scope["resources"]["red_cards"]["no_final_evidence"] == 8
    assert report["totals"]["corners"]["with_value"] == 3


def test_an_empty_report_has_no_shares() -> None:
    report = summarize_verified([])
    assert report["verified_fixtures"] == 0
    assert report["totals"]["corners"]["share_with_value"] is None
