from dataclasses import replace
from datetime import UTC, datetime, timedelta

from football.product.live_resources import LiveUpdate, live_update_order

NOW = datetime(2026, 11, 1, tzinfo=UTC)


def update() -> LiveUpdate:
    return LiveUpdate(
        provider="fotmob",
        status="LIVE",
        home_score=1,
        away_score=0,
        minute=20,
        added_time=None,
        source_updated_at=None,
        known_by=NOW,
    )


def test_later_http_does_not_order_changed_score_at_the_same_football_clock() -> None:
    current = update()
    incoming = replace(current, home_score=0, known_by=NOW + timedelta(minutes=1))
    assert live_update_order(current, incoming) == "CONFLICT"
    assert live_update_order(current, replace(incoming, minute=10)) == "STALE"
    assert live_update_order(current, replace(incoming, minute=21)) == "NEWER"


def test_duplicate_known_state_does_not_gain_new_football_time() -> None:
    current = update()
    assert live_update_order(current, replace(current, known_by=NOW + timedelta(hours=1))) == "SAME"


def test_base_minutes_and_added_time_are_not_summed_across_halves() -> None:
    current = replace(update(), minute=45, added_time=8)
    assert live_update_order(current, replace(current, minute=46, added_time=None)) == "NEWER"
    assert live_update_order(current, replace(current, added_time=7)) == "STALE"
    assert (
        live_update_order(current, replace(current, added_time=None, home_score=2)) == "UNORDERED"
    )


def test_same_provider_update_clock_can_prove_a_correction_and_blocks_older_replays() -> None:
    current = replace(update(), source_updated_at=NOW - timedelta(minutes=1))
    correction = replace(current, minute=19, source_updated_at=NOW, home_score=0)
    assert live_update_order(current, correction) == "NEWER"
    replay = replace(
        current, minute=30, source_updated_at=None, known_by=NOW - timedelta(minutes=2)
    )
    assert live_update_order(current, replay) == "STALE"
    equal_clock = replace(current, home_score=0)
    assert live_update_order(current, equal_clock) == "CONFLICT"


def test_soccerway_same_clock_goal_requires_same_native_match_and_complete_later_score() -> None:
    current = replace(
        update(),
        provider="soccerway",
        provider_match_id="one",
        minute=None,
        home_score=0,
        source_updated_at=NOW,
    )
    goal = replace(
        current, home_score=1, known_by=NOW + timedelta(seconds=30), live_score_pairs_agree=True
    )
    assert live_update_order(current, goal) == "NEWER"
    assert live_update_order(current, replace(goal, live_score_pairs_agree=False)) == "CONFLICT"
    assert live_update_order(current, replace(goal, provider_match_id="another")) == "CONFLICT"
    assert live_update_order(current, replace(goal, known_by=NOW)) == "CONFLICT"
    assert live_update_order(replace(current, corroborated=True), goal) == "CONFLICT"
    replay = replace(goal, home_score=0, known_by=NOW + timedelta(minutes=1))
    assert live_update_order(goal, replay) == "CONFLICT"


def test_completion_is_a_football_milestone_but_unknown_interruption_is_not_ordered() -> None:
    current = update()
    assert live_update_order(current, replace(current, status="FINISHED", minute=None)) == "NEWER"
    assert (
        live_update_order(current, replace(current, status="SUSPENDED", minute=None)) == "UNORDERED"
    )


def test_different_provider_timestamps_do_not_arbitrate_equal_clock_score_disagreement() -> None:
    current = replace(update(), source_updated_at=NOW - timedelta(seconds=30))
    other = replace(current, provider="pitchapi", source_updated_at=NOW, home_score=0)
    assert live_update_order(current, other) == "CONFLICT"


def test_future_source_timestamp_cannot_prove_a_correction() -> None:
    current = update()
    incoming = replace(current, source_updated_at=NOW + timedelta(days=1), home_score=0)
    assert live_update_order(current, incoming) == "CONFLICT"


def test_a_canonical_receipt_bound_can_prove_a_native_timestamp_update() -> None:
    current = replace(
        update(),
        provider="",
        status="SCHEDULED",
        home_score=None,
        away_score=None,
        minute=None,
    )
    incoming = replace(
        current,
        provider="pitchapi",
        status="POSTPONED",
        source_updated_at=NOW + timedelta(seconds=1),
        known_by=NOW + timedelta(seconds=2),
    )
    assert live_update_order(current, incoming) == "NEWER"
    # Acquisition alone still cannot order a reversible lifecycle change.
    assert live_update_order(current, replace(incoming, source_updated_at=None)) == "UNORDERED"


def test_verified_start_is_a_football_milestone_without_an_optional_clock() -> None:
    current = replace(update(), status="SCHEDULED", minute=None, home_score=None, away_score=None)
    for status in ("LIVE", "HALF_TIME"):
        started = replace(current, status=status, home_score=0, away_score=0)
        assert live_update_order(current, started) == "NEWER"


def _null_live(**changes: object) -> LiveUpdate:
    values: dict[str, object] = {
        "provider": "fotmob",
        "status": "LIVE",
        "home_score": None,
        "away_score": None,
        "minute": None,
        "added_time": None,
        "source_updated_at": None,
        "known_by": datetime(2026, 11, 15, 15, 5, tzinfo=UTC),
    }
    values.update(changes)
    return LiveUpdate(**values)  # type: ignore[arg-type]


def test_first_verified_score_fills_a_live_fixture_without_a_clock() -> None:
    # P03 live audit: LIVE with no score, then a score without minute or update time.
    current = _null_live()
    for home, away in ((0, 0), (2, 1)):
        incoming = _null_live(provider="pitchapi", home_score=home, away_score=away)
        assert live_update_order(current, incoming) == "NEWER"
    half_time = _null_live(status="HALF_TIME")
    assert live_update_order(half_time, _null_live(home_score=1, away_score=0)) == "NEWER"


def test_first_score_rule_never_overrides_held_scores_clocks_or_lifecycle() -> None:
    held = _null_live(home_score=1, away_score=0)
    # A different held score still needs a clock to be replaced.
    assert live_update_order(held, _null_live(home_score=0, away_score=0)) == "UNORDERED"
    # A null incoming state is never a score.
    assert live_update_order(_null_live(), _null_live(minute=30)) == "UNORDERED"
    # A provider clock proving the incoming state older still wins.
    timed = _null_live(
        source_updated_at=datetime(2026, 11, 15, 15, 4, tzinfo=UTC),
    )
    older = _null_live(
        home_score=1,
        away_score=0,
        source_updated_at=datetime(2026, 11, 15, 15, 3, tzinfo=UTC),
        known_by=datetime(2026, 11, 15, 15, 3, 30, tzinfo=UTC),
    )
    assert live_update_order(timed, older) == "STALE"
    # A suspended or interrupted fixture is not filled from an unordered score.
    assert (
        live_update_order(_null_live(status="SUSPENDED"), _null_live(home_score=1, away_score=0))
        == "UNORDERED"
    )


def _first_seen(minutes: int) -> datetime:
    return datetime(2026, 11, 14, 17, 0, tzinfo=UTC) + timedelta(minutes=minutes)


def test_explicit_half_time_after_first_half_stoppage_is_newer() -> None:
    # Operating replay 2026-11-16: 51 FotMob HT rows after a 44'-47' LIVE row were UNORDERED.
    stoppage = _null_live(home_score=0, away_score=1, minute=46, known_by=_first_seen(0))
    half_time = _null_live(status="HALF_TIME", home_score=0, away_score=1, known_by=_first_seen(2))
    assert live_update_order(stoppage, half_time) == "NEWER"
    # A late goal reported together with HT is the same provider's later state.
    assert live_update_order(stoppage, replace(half_time, away_score=2)) == "NEWER"


def test_half_time_seen_before_the_held_live_state_is_stale() -> None:
    second_half = _null_live(home_score=0, away_score=1, minute=47, known_by=_first_seen(20))
    old_half_time = _null_live(
        status="HALF_TIME", home_score=0, away_score=1, known_by=_first_seen(2)
    )
    assert live_update_order(second_half, old_half_time) == "STALE"


def test_second_half_resumes_after_half_time_but_first_half_replay_cannot() -> None:
    half_time = _null_live(status="HALF_TIME", home_score=0, away_score=1, known_by=_first_seen(2))
    resumed = _null_live(home_score=0, away_score=1, minute=45, known_by=_first_seen(18))
    assert live_update_order(half_time, resumed) == "NEWER"
    assert live_update_order(half_time, replace(resumed, home_score=1)) == "NEWER"
    first_half = replace(resumed, minute=44, known_by=_first_seen(-1))
    assert live_update_order(half_time, first_half) == "STALE"
    # A first-half clock is never accepted as a resumption, whenever it was seen.
    assert live_update_order(half_time, replace(first_half, known_by=_first_seen(19))) == (
        "UNORDERED"
    )


def test_phase_markers_from_another_provider_stay_unordered() -> None:
    stoppage = _null_live(home_score=0, away_score=1, minute=46, known_by=_first_seen(0))
    other = _null_live(
        provider="pitchapi",
        status="HALF_TIME",
        home_score=0,
        away_score=1,
        known_by=_first_seen(2),
    )
    assert live_update_order(stoppage, other) == "UNORDERED"


def test_status_only_half_time_change_publishes_with_unchanged_score() -> None:
    live = _null_live(home_score=2, away_score=2, minute=45, known_by=_first_seen(0))
    half_time = replace(live, status="HALF_TIME", minute=None, known_by=_first_seen(1))
    assert live_update_order(live, half_time) == "NEWER"
    second = replace(live, minute=46, known_by=_first_seen(17))
    assert live_update_order(half_time, second) == "NEWER"
    assert live_update_order(second, replace(second, status="FINISHED", minute=None)) == "NEWER"


def soccerway(**changes: object) -> LiveUpdate:
    """A Soccerway change-feed state: no match minute, the source's own clock (AR)."""
    base = replace(update(), provider="soccerway", minute=None, source_updated_at=None)
    return replace(base, **changes)  # type: ignore[arg-type]


def test_a_later_soccerway_clock_advances_a_score_fotmob_set_earlier() -> None:
    current = update()  # FotMob 1-0 at 20', first seen at NOW
    goal = soccerway(
        home_score=2,
        source_updated_at=NOW + timedelta(minutes=2),
        known_by=NOW + timedelta(minutes=2, seconds=10),
    )
    assert live_update_order(current, goal) == "NEWER"


def test_soccerway_preference_breaks_only_a_tie_of_equivalent_in_play_evidence() -> None:
    current = update()
    half_time = soccerway(
        status="HALF_TIME",
        source_updated_at=NOW + timedelta(seconds=10),
        known_by=NOW + timedelta(seconds=20),
    )
    assert live_update_order(current, half_time) == "NEWER"
    # A cached listing row (no source clock) is not equivalent evidence.
    assert live_update_order(current, replace(half_time, source_updated_at=None)) == "UNORDERED"
    # FotMob is not preferred over a Soccerway state, so its tie stays unordered.
    fotmob_tie = replace(update(), known_by=NOW + timedelta(minutes=1))
    assert live_update_order(half_time, fotmob_tie) == "UNORDERED"


def test_a_lagging_provider_never_takes_a_goal_back_from_another() -> None:
    current = soccerway(home_score=2, source_updated_at=NOW, known_by=NOW + timedelta(seconds=10))
    # FotMob's later minute and later receipt still show the old score.
    lagging = replace(update(), minute=33, known_by=NOW + timedelta(minutes=1))
    assert live_update_order(current, lagging) == "CONFLICT"
    # A FotMob body MatchForge already held before the Soccerway change is stale.
    replay = replace(update(), known_by=NOW - timedelta(minutes=2))
    assert live_update_order(current, replay) == "STALE"
    # A false final that loses a goal is a conflict, not a completion.
    false_final = replace(
        update(), status="FINISHED", minute=None, known_by=NOW + timedelta(minutes=1)
    )
    assert live_update_order(current, false_final) == "CONFLICT"


def test_a_cross_provider_correction_needs_a_newer_preferred_clock_and_no_corroboration() -> None:
    current = replace(update(), home_score=2, known_by=NOW)  # FotMob 2-0
    disallowed = soccerway(
        home_score=1,
        source_updated_at=NOW + timedelta(minutes=1),
        known_by=NOW + timedelta(minutes=1, seconds=8),
    )
    assert live_update_order(current, disallowed) == "NEWER"
    assert live_update_order(replace(current, corroborated=True), disallowed) == "CONFLICT"
    within_skew = replace(disallowed, source_updated_at=NOW + timedelta(seconds=20))
    assert live_update_order(current, within_skew) == "CONFLICT"
    # A less preferred provider cannot correct Soccerway with its clock either.
    pitch = replace(
        update(),
        provider="pitchapi",
        minute=None,
        home_score=0,
        source_updated_at=NOW + timedelta(minutes=5),
        known_by=NOW + timedelta(minutes=5),
    )
    assert live_update_order(soccerway(source_updated_at=NOW, known_by=NOW), pitch) == "CONFLICT"


def test_completion_and_kickoff_from_another_provider_still_advance() -> None:
    current = update()
    final = soccerway(status="FINISHED", home_score=1, known_by=NOW + timedelta(minutes=80))
    assert live_update_order(current, final) == "NEWER"
    scheduled = replace(update(), status="SCHEDULED", minute=None, home_score=None, away_score=None)
    assert live_update_order(scheduled, soccerway(home_score=0, known_by=NOW)) == "NEWER"


def test_same_feed_providers_do_not_corroborate_each_other() -> None:
    from football.product.live_resources import independent_providers

    assert independent_providers("soccerway", "fotmob")
    assert not independent_providers("soccerway", "flashscore")
    assert not independent_providers("fotmob", "fotmob")
    assert not independent_providers("", "fotmob")


def test_investigation_priority_tiers_order_live_overdue_imminent_and_remaining() -> None:
    from football.product.fixture_requalification import priority_tier

    # 1. Live with identity or score blocker
    assert priority_tier("LIVE", "PROVISIONAL", NOW - timedelta(minutes=30), None, None, NOW) == 1
    assert priority_tier("LIVE", "VERIFIED", NOW - timedelta(minutes=30), None, None, NOW) == 1
    # 2. Awaiting Results (overdue > 4h)
    assert priority_tier("SCHEDULED", "VERIFIED", NOW - timedelta(hours=5), None, None, NOW) == 2
    assert priority_tier("LIVE", "PROVISIONAL", NOW - timedelta(hours=5), None, None, NOW) == 2
    # 3. Upcoming imminent (<48h) with identity blocker
    assert priority_tier("SCHEDULED", "PROVISIONAL", NOW + timedelta(hours=6), None, None, NOW) == 3
    # 4. Unconfirmed/provisional outside imminent window
    assert priority_tier("SCHEDULED", "PROVISIONAL", NOW + timedelta(days=5), None, None, NOW) == 4
    assert priority_tier("FINISHED", "PROVISIONAL", NOW - timedelta(days=2), 2, 2, NOW) == 4
    # 5. Other known integrity conflict
    assert (
        priority_tier("FINISHED", "VERIFIED", NOW - timedelta(days=2), 1, 0, NOW, has_conflict=True)
        == 5
    )
    # 6. Remaining eligible
    assert priority_tier("FINISHED", "VERIFIED", NOW - timedelta(days=2), 1, 0, NOW) == 6
    assert priority_tier("LIVE", "VERIFIED", NOW - timedelta(minutes=30), 1, 0, NOW) == 6


def test_retained_score_selection_respects_permissions_unanimity_and_score_basis() -> None:
    from uuid import UUID

    from football.product.fixture_requalification import _select_retained_score

    snap_a = UUID(int=1)
    snap_b = UUID(int=2)
    allowed = {"soccerway", "fotmob"}
    # Unanimous final beats live and ignores disallowed/suspended provider.
    rows = [
        ("soccerway", NOW, "FINISHED", 2, 2, "REGULATION_90", snap_a, UUID(int=9)),
        ("openfootball", NOW, "FINISHED", 9, 9, "REGULATION_90", snap_b, UUID(int=9)),
    ]
    assert _select_retained_score(rows, allowed) == ("FINISHED", 2, 2, "REGULATION_90", snap_a)
    # Conflicting permitted finals are refused.
    conflict = [
        ("soccerway", NOW, "FINISHED", 2, 2, "REGULATION_90", snap_a, UUID(int=9)),
        ("fotmob", NOW, "FINISHED", 2, 1, "REGULATION_90", snap_b, UUID(int=9)),
    ]
    assert _select_retained_score(conflict, allowed) is None
    # Unknown score basis on final is refused; unanimous live score is published.
    live_rows = [
        ("soccerway", NOW, "LIVE", 1, 0, "UNKNOWN", snap_a, UUID(int=9)),
        ("fotmob", NOW, "LIVE", 1, 0, "UNKNOWN", snap_b, UUID(int=9)),
    ]
    assert _select_retained_score(live_rows, allowed) == ("LIVE", 1, 0, None, snap_a)
