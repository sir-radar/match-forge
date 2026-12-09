from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock
from uuid import uuid4

from football.product.coach_enrichment import (
    ManagerProfile,
    ManagerTenure,
    audit_coach_identity_integrity,
    detect_overlapping_tenures,
    extract_soccerway_manager_profile,
    reconcile_manager_identities,
)
from football.product.soccerway_details import canonical_coach_id, normalize_coach_name


def test_extract_soccerway_manager_profile_preserves_unknown_as_none() -> None:
    html = (
        '<html><head><link rel="canonical" href="https://www.soccerway.com/coach/arteta/123/">'
        '<meta property="og:image" content="https://cdn.example.com/arteta.jpg"></head>'
        "<body><h1>Mikel Arteta</h1><p>Nationality: Spain</p><p>1982-03-26</p></body></html>"
    )
    prof = extract_soccerway_manager_profile(html, "https://www.soccerway.com/coach/123/", "123")
    assert prof.name == "Mikel Arteta"
    assert prof.normalized_name == "mikel arteta"
    assert prof.nationality == "Spain"
    assert prof.date_of_birth == date(1982, 3, 26)
    assert prof.photo_url == "https://cdn.example.com/arteta.jpg"
    assert prof.profile_url == "https://www.soccerway.com/coach/arteta/123/"


def test_reconcile_manager_identities_never_merges_name_only() -> None:
    sw = ManagerProfile(
        canonical_coach_id=canonical_coach_id("soccerway", "sw1"),  # type: ignore[arg-type]
        primary_provider="soccerway",
        provider_coach_ids={"soccerway": "sw1"},
        name="John Smith",
        normalized_name=normalize_coach_name("John Smith"),
        date_of_birth=date(1970, 1, 1),
    )
    fm_same_dob = ManagerProfile(
        canonical_coach_id=canonical_coach_id("fotmob", "fm1"),  # type: ignore[arg-type]
        primary_provider="fotmob",
        provider_coach_ids={"fotmob": "fm1"},
        name="John Smith",
        normalized_name=normalize_coach_name("John Smith"),
        date_of_birth=date(1970, 1, 1),
        nationality="England",
    )
    fm_diff_dob = ManagerProfile(
        canonical_coach_id=canonical_coach_id("fotmob", "fm2"),  # type: ignore[arg-type]
        primary_provider="fotmob",
        provider_coach_ids={"fotmob": "fm2"},
        name="John Smith",
        normalized_name=normalize_coach_name("John Smith"),
    )
    resolved, conflicts = reconcile_manager_identities([fm_same_dob, sw, fm_diff_dob])
    assert len(resolved) == 2
    assert resolved[0].provider_coach_ids == {"soccerway": "sw1", "fotmob": "fm1"}
    assert resolved[0].nationality == "England"
    assert len(conflicts) == 1
    assert conflicts[0]["reason"] == "NAME_ONLY_COLLISION_UNCORROBORATED"


def test_detect_overlapping_tenures_and_audit() -> None:
    tid = uuid4()
    overlaps = detect_overlapping_tenures(
        [
            ManagerTenure(
                "Arsenal", team_id=tid, start_date=date(2020, 1, 1), end_date=date(2022, 6, 30)
            ),
            ManagerTenure(
                "Arsenal", team_id=tid, start_date=date(2022, 1, 1), end_date=date(2023, 6, 30)
            ),
        ]
    )
    assert len(overlaps) == 1

    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [(10, 5, 4), (0,), (2,)]
    audit = audit_coach_identity_integrity(conn)
    assert audit == {
        "total_observations": 10,
        "distinct_coaches": 5,
        "teams_with_coach": 4,
        "conflicting_team_kickoffs": 0,
        "unbackfilled_soccerway_lineups": 2,
    }
