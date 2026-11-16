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
