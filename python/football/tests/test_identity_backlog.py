from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid5

from football.product.identity_backlog import (
    BindingContext,
    anchor_for,
    check_bindings,
    competition_requests,
    hold_multi_way,
    multi_way_candidates,
    tier1_requests,
)
from football.product.identity_evidence import ProviderMapping
from football.product.identity_worklist import (
    FixtureRow,
    ProviderMatch,
    TrustedIdentities,
    build_worklist,
    names_match,
    summarize,
    tier_of,
)

NS = UUID("7b2d2f2e-0000-4000-8000-000000000000")
KICKOFF = datetime(2026, 10, 20, 15, tzinfo=UTC)


def uid(name: str) -> UUID:
    return uuid5(NS, name)


def row(name: str, home: str, away: str, **changes: Any) -> FixtureRow:
    base = FixtureRow(
        uid(name),
        uid("league"),
        uid(home),
        uid(away),
        home,
        away,
        KICKOFF,
        "FINISHED",
        1,
        0,
        "VERIFIED",
        ("api_football",),
        False,
    )
    return dataclasses.replace(base, **changes)


def match(twin: str) -> ProviderMatch:
    return ProviderMatch(
        "fotmob",
        "5970163",
        uid(twin),
        "536",
        "1787233",
        "582739",
        KICKOFF,
        uid("snapshot"),
        "FINISHED",
        1,
        0,
    )


NO_TRUST = TrustedIdentities({}, {})


def test_tiers() -> None:
    assert tier_of(True, True, True) == 1
    assert tier_of(True, False, True) == 2
    assert tier_of(True, True, False) == 3
    assert tier_of(False, True, True) == 3


def test_names_only_discover_twins() -> None:
    candidate = row("c", "Al Diriyah", "Al-Nassr")
    twin = row("t", "Al Diriyah", "Al Nassr FC", identity_status="PROVISIONAL")
    assert names_match(candidate, twin)
    cases = build_worklist(
        {candidate.fixture_id: "HISTORY_UNQUALIFIED"},
        {r.fixture_id: r for r in (candidate, twin)},
        {},
        NO_TRUST,
    )
    assert len(cases) == 1
    # Same names but different canonical teams and no trusted mapping: never tier 1.
    assert cases[0]["tier"] == 3 and cases[0]["same_teams"] is False


def test_trusted_provider_mappings_lift_a_twin_to_tier_one() -> None:
    candidate = row("c", "Al Diriyah", "Al Riyadh")
    twin = row(
        "t",
        "Al Diriyah fotmob",
        "Al Riyadh",
        home_name="Al Diriyah",
        providers=("fotmob",),
        identity_status="PROVISIONAL",
    )
    trusted = TrustedIdentities(
        {("fotmob", "1787233"): candidate.home, ("fotmob", "582739"): candidate.away},
        {("fotmob", "536"): candidate.competition_id},
    )
    fixtures = {r.fixture_id: r for r in (candidate, twin)}
    before = build_worklist(
        {candidate.fixture_id: "X"}, fixtures, {twin.fixture_id: [match("t")]}, NO_TRUST
    )
    after = build_worklist(
        {candidate.fixture_id: "X"}, fixtures, {twin.fixture_id: [match("t")]}, trusted
    )
    assert (before[0]["tier"], after[0]["tier"]) == (3, 1)
    assert after[0]["tier_fixture_rows"] == 3
    assert after[0]["provider_case"]["case_key"] == "fixture:fotmob:5970163"
    requests = tier1_requests(after)
    assert requests[0]["candidate"]["fixture_id"] == str(candidate.fixture_id)
    assert "trusted mappings" in requests[0]["reason"]


def test_duplicate_worklist_requires_the_matching_competition_scope() -> None:
    candidate = row("scoped-candidate", "Home", "Away")
    twin = row("scoped-twin", "Home", "Away", identity_status="PROVISIONAL")
    trusted = TrustedIdentities(
        {("fotmob", "1787233"): candidate.home, ("fotmob", "582739"): candidate.away},
        {},
        {
            ("fotmob", "147"): {
                "serie c grp a": candidate.competition_id,
                "serie c grp b": uid("group-b"),
            },
        },
    )
    for label, tier, blocker in [
        ("Serie C Grp. A", 1, None),
        ("Serie C Grp. B", 3, "TRUSTED_COMPETITION_SCOPE_CONFLICT"),
        ("Serie C Grp. A Women", 3, "UNVERIFIED_COMPETITION_SCOPE"),
        (None, 3, "UNVERIFIED_COMPETITION_SCOPE"),
    ]:
        observation = dataclasses.replace(
            match("scoped-twin"), provider_competition_id="147", provider_competition_name=label
        )
        (case,) = build_worklist(
            {candidate.fixture_id: "HISTORY_UNQUALIFIED"},
            {fixture.fixture_id: fixture for fixture in (candidate, twin)},
            {twin.fixture_id: [observation]},
            trusted,
        )
        assert case["tier"] == tier
        assert case["competition_scope_blocker"] == blocker
        assert bool(tier1_requests([case])) == (blocker is None)
        request: dict[str, Any] = {}
        # A legacy whole-ID recommendation cannot override a scoped decision.
        context = BindingContext({}, {}, {}, {"147": str(candidate.competition_id)})
        problems = check_bindings(
            request,
            [("competition", "147", str(candidate.competition_id))],
            context,
            scoped=(
                label,
                {
                    name: str(target)
                    for name, target in trusted.scoped_competitions["fotmob", "147"].items()
                },
            ),
        )
        assert problems == ([blocker] if blocker else [])


def test_provisional_overdue_twin_is_reviewed_from_its_finished_verified_fixture() -> None:
    """8 November: FotMob provisional copies of finished API-Football fixtures were
    served as unplayed matches and never reached the duplicate worklist."""
    verified = row("v", "Celta Vigo", "Levante")  # 1-0, as the provider match reports
    provisional = row(
        "p",
        "Celta Vigo",
        "Levante",
        status="SCHEDULED",
        home_score=None,
        away_score=None,
        identity_status="PROVISIONAL",
        providers=("fotmob",),
    )
    trusted = TrustedIdentities(
        {("fotmob", "1787233"): verified.home, ("fotmob", "582739"): verified.away},
        {("fotmob", "536"): verified.competition_id},
    )
    cases = build_worklist(
        {provisional.fixture_id: "OVERDUE_UNFINISHED"},
        {r.fixture_id: r for r in (verified, provisional)},
        {provisional.fixture_id: [match("p")]},
        trusted,
    )
    assert len(cases) == 1
    case = cases[0]
    assert case["candidate"] == str(verified.fixture_id)
    assert case["case_key"] == f"fixture_record:{provisional.fixture_id}"
    assert case["reason"] == "PROVISIONAL_TWIN_OVERDUE_UNFINISHED" and case["tier"] == 1
    assert tier1_requests(cases)[0]["case_key"] == "fixture:fotmob:5970163"
    # An unfinished verified twin gives the provisional fixture nothing to resolve to.
    unfinished = dataclasses.replace(verified, status="SCHEDULED", home_score=None, away_score=None)
    assert (
        build_worklist(
            {provisional.fixture_id: "OVERDUE_UNFINISHED"},
            {r.fixture_id: r for r in (unfinished, provisional)},
            {},
            trusted,
        )
        == []
    )


def test_a_provider_kickoff_revision_finds_the_twin_at_the_new_kickoff() -> None:
    moved = KICKOFF - timedelta(days=1)
    candidate = row("c", "Spaeri", "Dinamo", status="SCHEDULED", home_score=None, away_score=None)
    twin = row("t", "Spaeri", "Dinamo", kickoff_at=moved)
    fixtures = {r.fixture_id: r for r in (candidate, twin)}
    assert build_worklist({candidate.fixture_id: "X"}, fixtures, {}, NO_TRUST) == []
    fixtures[candidate.fixture_id] = dataclasses.replace(candidate, revised_kickoff=moved)
    cases = build_worklist({candidate.fixture_id: "X"}, fixtures, {}, NO_TRUST)
    assert [(c["twin"], c["kickoff_revised"], c["tier"]) for c in cases] == [
        (str(twin.fixture_id), True, 1)
    ]
    # A revision to another time is not a twin.
    fixtures[candidate.fixture_id] = dataclasses.replace(
        candidate, revised_kickoff=moved + timedelta(hours=1)
    )
    assert build_worklist({candidate.fixture_id: "X"}, fixtures, {}, NO_TRUST) == []


def test_twin_window_and_score_contradiction() -> None:
    candidate = row("c", "A", "B")
    far = row("far", "A", "B", kickoff_at=KICKOFF + timedelta(hours=3))
    moved = row("moved", "A", "B", kickoff_at=KICKOFF + timedelta(minutes=90), home_score=2)
    cases = build_worklist(
        {candidate.fixture_id: "X"},
        {r.fixture_id: r for r in (candidate, far, moved)},
        {},
        NO_TRUST,
    )
    assert [c["twin"] for c in cases] == [str(moved.fixture_id)]
    assert cases[0]["tier"] == 3 and cases[0]["score_agrees"] is False
    assert summarize(cases)["kickoff_moved"] == 1
    assert tier1_requests(cases) == []


def test_tier1_with_score_contradiction_is_not_planned() -> None:
    case = {
        "tier": 1,
        "tier_fixture_rows": 1,
        "score_agrees": False,
        "candidate": "c",
        "score": "1-0",
        "twin_score": "2-0",
        "provider_case": {"case_key": "fixture:fotmob:1", "source_snapshot_id": "s"},
    }
    assert tier1_requests([case]) == []


def evidence_item(**changes: Any) -> dict[str, Any]:
    item = {
        "provider_match_id": "1",
        "fixture_id": "f1",
        "anchored": True,
        "competition_consistent": True,
        "target": "T",
        "score_agrees": True,
    }
    item.update(changes)
    return item


def test_anchor_prefers_confirmed_scores_and_skips_held_fixtures() -> None:
    record = {
        "target_canonical_id": "T",
        "evidence": [
            evidence_item(provider_match_id="0", fixture_id="held"),
            evidence_item(provider_match_id="1", score_agrees=None),
            evidence_item(provider_match_id="2"),
            evidence_item(provider_match_id="3", anchored=False),
            evidence_item(provider_match_id="4", competition_consistent=False),
            evidence_item(provider_match_id="5", score_agrees=False),
        ],
    }
    anchor = anchor_for(record, {"held"})
    assert anchor is not None and anchor["provider_match_id"] == "2"
    assert anchor_for({"target_canonical_id": "T", "evidence": []}) is None


def provider_mapping(identifier: str, canonical: str, trusted: bool = False) -> ProviderMapping:
    return ProviderMapping(identifier, uid("m" + identifier), uid(canonical), trusted, True, "x")


def test_bindings_must_be_unchanged_or_admitted() -> None:
    context = BindingContext(
        {"1": provider_mapping("1", "home"), "2": provider_mapping("2", "away-orphan")},
        {"47": provider_mapping("47", "league")},
        {"2": str(uid("away"))},
        {},
    )
    request: dict[str, Any] = {}
    safe = [
        ("competition", "47", str(uid("league"))),
        ("team", "1", str(uid("home"))),
        ("team", "2", str(uid("away"))),
    ]
    assert check_bindings(request, safe, context) == []
    assert [b["change"] for b in request["binds"]] == ["UNCHANGED", "UNCHANGED", "ADMITTED_REPOINT"]
    unsafe = [
        ("competition", "47", str(uid("cup"))),
        ("team", "3", str(uid("x"))),
        ("team", "2", str(uid("someone-else"))),
    ]
    problems = check_bindings({}, unsafe, context)
    assert len(problems) == 3
    assert "ADMIT target" in problems[2]


def test_multi_way_duplicates_are_held() -> None:
    cases = [
        {"candidate": "c", "tier": 1},
        {"candidate": "c", "tier": 2},
        {"candidate": "d", "tier": 1},
        {"candidate": "d", "tier": 3},
    ]
    assert multi_way_candidates(cases) == {"c"}
    ready, held = hold_multi_way(
        [{"candidate": {"fixture_id": "c"}}, {"candidate": {"fixture_id": "d"}}], cases
    )
    assert [r["candidate"]["fixture_id"] for r in ready] == ["d"]
    assert held[0]["problems"] == ["MULTI_WAY_DUPLICATE_REQUIRES_OWNER_JUDGEMENT"]


def test_competition_admission_uses_one_unheld_tier2_case() -> None:
    record = {
        "decision": "ADMIT",
        "provider_entity_id": "42",
        "case_key": "competition:m",
        "target_canonical_id": "C",
        "supporting_matches": 30,
        "distinct_team_pairs": 30,
    }
    provider = {
        "case_key": "fixture:fotmob:9",
        "provider_code": "fotmob",
        "provider_competition_id": "42",
        "source_snapshot_id": "s",
    }
    cases = [
        {
            "tier": 2,
            "candidate": "held",
            "twin": "a",
            "score_agrees": True,
            "provider_case": provider,
        },
        {
            "tier": 2,
            "candidate": "ok",
            "twin": "b",
            "score_agrees": True,
            "provider_case": provider,
        },
    ]
    requests = competition_requests([record], cases, {"held"})
    assert [r["candidate"]["fixture_id"] for r in requests] == ["ok"]
    assert requests[0]["admits"] == ["competition:m"]
    assert competition_requests([{**record, "decision": "REVIEW"}], cases) == []
