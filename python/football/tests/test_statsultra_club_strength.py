from __future__ import annotations

import json
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from football.contracts.observations import ObservationProvenance
from football.providers.statsultra import (
    StatsUltraIncompleteError,
    StatsUltraParseError,
    parse_statsultra_club_strength,
    to_team_rating_observations,
)


def _statsultra_html(
    *,
    clubs: list[list[object]] | None = None,
    expected_count: int = 2,
    expected_leagues: int = 2,
    date_modified: str = "2026-12-16T01:35:06Z",
) -> str:
    default_clubs: list[list[object]] = [
        [
            "barcelona",
            "Barcelona",
            "BAR",
            "#A4234B",
            "#FFFFFF",
            "",
            0,
            90.8,
            91.8,
            89.6,
            1,
            1,
            1,
            1,
            0,
            0.3,
            [895, 901, 908],
            "#A4234B",
            "#A4234B",
        ],
        [
            "arsenal",
            "Arsenal",
            "ARS",
            "#EF0107",
            "#FFFFFF",
            "",
            1,
            87.3,
            86.9,
            87.8,
            2,
            2,
            2,
            1,
            1,
            0.1,
            [908, 880, 873],
            "#EF0107",
            "#EF0107",
        ],
    ]
    payload = {
        "analytics": {"site": "7"},
        "clubs": default_clubs if clubs is None else clubs,
        "leagues": [
            [
                "La Liga",
                "La Liga",
                "Spain",
                "esp",
                "https://statsultra.com/forecasts/la-liga/",
                20,
            ],
            [
                "Premier League",
                "Premier League",
                "England",
                "eng",
                "https://statsultra.com/forecasts/premier-league/",
                20,
            ],
        ],
        "pages": {
            "barcelona": "https://statsultra.com/forecasts/clubs/barcelona/",
            "arsenal": "https://statsultra.com/forecasts/clubs/arsenal/",
        },
        "st": {"scale": [10, 100]},
    }
    dataset = {
        "@context": "https://schema.org",
        "@type": "Dataset",
        "name": "Global Football Club Strength Ratings",
        "description": (
            f"Live, data-driven strength ratings for {expected_count} football clubs "
            f"in {expected_leagues} leagues, with attacking and defensive ratings, updated daily."
        ),
        "dateModified": date_modified,
    }
    return f"""<!doctype html>
<html>
<head>
<script type="application/ld+json">{json.dumps(dataset)}</script>
</head>
<body>
<script type="application/json">{json.dumps(payload)}</script>
</body>
</html>"""


def test_parse_statsultra_club_strength_and_team_rating_observations() -> None:
    snap = parse_statsultra_club_strength(_statsultra_html())
    assert snap.observed_date == date(2026, 12, 16)
    assert snap.source_updated_at == datetime(2026, 12, 16, 1, 35, 6, tzinfo=UTC)
    assert snap.expected_club_count == 2
    assert len(snap.clubs) == 2

    barca = snap.clubs[0]
    assert barca.club_key == "barcelona"
    assert barca.league_name == "La Liga"
    assert barca.country_name == "Spain"
    assert barca.overall_rating == 90.8
    assert barca.attack_rating == 91.8
    assert barca.defence_rating == 89.6
    assert barca.global_rank == 1
    assert barca.rating_90d_delta == 1.3
    assert barca.club_url == "https://statsultra.com/forecasts/clubs/barcelona/"

    arsenal = snap.clubs[1]
    assert arsenal.rating_90d_delta == -3.5

    uid = UUID(int=1)
    obs = to_team_rating_observations(
        snap,
        provenance=ObservationProvenance("statsultra", None, uid, uid, snap.raw_payload_sha256),
        acquired_at=datetime(2026, 12, 16, 2, 0, tzinfo=UTC),
    )
    assert len(obs) == 2
    assert obs[0].rating_system == "StatsUltra"
    assert obs[0].rating == 90.8
    assert obs[0].team.provider_native_id == "barcelona"


def test_parse_statsultra_rejects_truncated_duplicate_and_missing_payloads() -> None:
    with pytest.raises(StatsUltraIncompleteError, match="truncated"):
        parse_statsultra_club_strength(_statsultra_html(expected_count=526))

    dup_club = [
        "barcelona",
        "Barcelona",
        "BAR",
        "#A4234B",
        "#FFFFFF",
        "",
        0,
        90.8,
        91.8,
        89.6,
        1,
        1,
        1,
        1,
        0,
        0.3,
        [895, 908],
    ]
    with pytest.raises(StatsUltraIncompleteError, match="Duplicate"):
        parse_statsultra_club_strength(
            _statsultra_html(clubs=[dup_club, dup_club], expected_count=2)
        )

    with pytest.raises(StatsUltraParseError):
        parse_statsultra_club_strength("<html><body>no json</body></html>")
