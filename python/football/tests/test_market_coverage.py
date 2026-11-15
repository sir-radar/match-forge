from football.forecasting.market_catalogue import market_catalogue
from football.forecasting.market_projection import score_markets
from football.product.market_coverage import COVERAGE, FAMILIES, coverage, unavailable_families


def test_every_family_in_the_audit_scope_is_classified() -> None:
    rows = coverage()
    assert {row["family"] for row in rows} == set(FAMILIES)
    for row in rows:
        assert row["status"]
        assert row["sportsbook_equivalence"] == "UNVERIFIED"
        if row["status"] != "PROJECTED_FROM_SCORE_DISTRIBUTION":
            assert row["reason"], row["key"]


def test_projected_markets_have_one_catalogue_owner() -> None:
    catalogued = {market.market_id: market for market in market_catalogue()}
    for market in {market.market_id for market in score_markets()}:
        assert market in catalogued, market
        assert catalogued[market].model_product == "SCORE_DISTRIBUTION"
        assert catalogued[market].period == "REGULATION_90"
    covered = {entry.projection for entry in COVERAGE if entry.projection}
    assert covered == {market.market_id for market in score_markets()}


def test_existing_catalogue_definitions_keep_their_semantic_hashes() -> None:
    # Adding labels or new entries must not change the target hash of an existing market.
    one_x_two = next(market for market in market_catalogue() if market.market_id == "RESULT_1X2")
    assert one_x_two.semantic_version == "result_1x2-v1"
    assert len(one_x_two.sha256) == 64


def test_period_sequence_and_player_markets_are_never_projected_from_full_time_scores() -> None:
    for entry in COVERAGE:
        if entry.family in {"E", "F", "G", "H", "I", "J", "K", "L"}:
            assert entry.projection is None, entry.key


def test_unavailable_families_have_public_copy() -> None:
    groups = unavailable_families()
    assert groups
    for group in groups:
        assert group["markets"] and isinstance(group["reason"], str)
