"""Regression tests for PR #1513 remediation and cross-PR invariants (Phases 7, 8, and 10)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from football.product import (
    competition_identity,
    competition_redirects,
    competition_rehoming,
    external_fixture_reconciliation,
    fixture_lineage,
    operational_identity,
    sync_identity,
)
from football.product.domain import stable_id


class _FakeResult:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def fetchall(self) -> list[Any]:
        return list(self._rows)

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeTx:
    def __enter__(self) -> _FakeTx:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


class _ScriptedConnection:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.queries: list[tuple[str, Any]] = []

    def transaction(self) -> _FakeTx:
        return _FakeTx()

    def execute(self, query: str, params: Any = None) -> _FakeResult:
        self.queries.append((query, params))
        return self._handler(query, params)


@pytest.mark.parametrize(
    ("raw", "expected_base", "expected_edition"),
    [
        ("1905 Cup", "1905 Cup", None),
        ("1905 League", "1905 League", None),
        ("FIFA World Cup 1930", "FIFA World Cup", "1930"),
        ("Premier League 1998/99", "Premier League", "1998/1999"),
        ("Premier League 1999/00", "Premier League", "1999/2000"),
        ("Premier League 2000/01", "Premier League", "2000/2001"),
        ("Premier League 2099/00", "Premier League", "2099/2100"),
        ("Premier League 1999/05", "Premier League 1999/05", None),
        ("Premier League 2024/20", "Premier League 2024/20", None),
        ("FIFA World Cup 2026 Qualification", "FIFA World Cup Qualification", "2026"),
        ("2026 FIFA World Cup Qualification", "FIFA World Cup Qualification", "2026"),
        ("Reykjavik Cup - 2027 Women", "Reykjavik Cup Women", "2027"),
        ("Reykjavik Cup Women - 2027", "Reykjavik Cup Women", "2027"),
    ],
)
def test_extract_competition_edition_edge_cases(
    raw: str, expected_base: str, expected_edition: str | None
) -> None:
    parsed = competition_identity.extract_competition_edition(raw)
    assert parsed.base_name == expected_base
    assert parsed.edition == expected_edition


def test_naming_order_asymmetry_produces_identical_keys_and_preserves_qualifiers() -> None:
    assert competition_identity.competition_name_key(
        "FIFA World Cup 2026 Qualification"
    ) == competition_identity.competition_name_key("2026 FIFA World Cup Qualification")
    assert competition_identity.competition_name_key(
        "Reykjavik Cup - 2027 Women"
    ) == competition_identity.competition_name_key("Reykjavik Cup Women - 2027")
    assert competition_identity.competition_name_key(
        "Reykjavik Cup - 2027 Women"
    ) != competition_identity.competition_name_key("Reykjavik Cup - 2027")
    assert not hasattr(competition_identity, "dynamic_edition_year")


def test_year_edition_candidates_enforces_verified_root_no_chains_and_safe_scope() -> None:
    prov_root = uuid4()
    prov_copy = uuid4()
    ver_root = uuid4()
    active_root_copy = uuid4()
    intl_root = uuid4()
    intl_copy = uuid4()
    unk_1 = uuid4()
    unk_2 = uuid4()
    gen_intl_1 = uuid4()
    gen_intl_2 = uuid4()

    rows = [
        # Group 1: PROVISIONAL only -> must NOT emit an invalid PROVISIONAL root.
        (prov_root, "Iceland: Some Cup", "Iceland", "PROVISIONAL", "", 0, True, False),
        (prov_copy, "Iceland: Some Cup - 2027", "Iceland", "PROVISIONAL", "2027", 1, True, False),
        # Group 2: VERIFIED root + copy that is already an active root -> skip chain copy.
        (ver_root, "Reykjavik Cup", "Iceland", "VERIFIED", "", 5, True, True),
        (active_root_copy, "Reykjavik Cup - 2027", "Iceland", "PROVISIONAL", "2027", 1, True, True),
        # Group 3: Unknown scope -> must NOT group.
        (unk_1, "Mystery Cup", "Unknown", "VERIFIED", "", 1, True, False),
        (unk_2, "Mystery Cup - 2027", "Unknown", "PROVISIONAL", "2027", 1, True, False),
        # Group 4: Generic International -> must NOT group.
        (gen_intl_1, "Cup", "World", "VERIFIED", "", 1, True, False),
        (gen_intl_2, "Cup - 2027", "International", "PROVISIONAL", "2027", 1, True, False),
        # Group 5: Specific International -> allowed.
        (intl_root, "FIFA World Cup", "World", "VERIFIED", "", 10, True, False),
        (intl_copy, "FIFA World Cup 2026", "International", "PROVISIONAL", "2026", 2, True, False),
    ]
    conn = _ScriptedConnection(lambda _q, _p: _FakeResult(rows))
    redirects = competition_redirects.year_edition_candidates(conn)  # type: ignore[arg-type]
    assert len(redirects) == 1
    assert redirects[0].competition == intl_copy
    assert redirects[0].root == intl_root


def test_sync_and_operational_identity_allow_specific_international_and_filter_verified() -> None:
    world_cup_id = uuid4()

    def handler(query: str, _params: Any) -> _FakeResult:
        if "to_regclass" in query or "to_regprocedure" in query:
            return _FakeResult([(True,)])
        if "canonical_competition_aliases" in query:
            return _FakeResult([])
        if "FROM football.product_competitions" in query:
            assert "c.metadata_status = 'VERIFIED'" in query
            assert "competition_identity_redirects" in query
            return _FakeResult([(world_cup_id, "FIFA World Cup", "World")])
        return _FakeResult([])

    conn = _ScriptedConnection(handler)
    matcher = sync_identity.ProductIdentityMixin.__new__(sync_identity.ProductIdentityMixin)
    matcher.connection = conn  # type: ignore[assignment]
    assert (
        matcher._match_existing_canonical_competition("FIFA World Cup 2026", "World")
        == world_cup_id
    )
    assert matcher._match_existing_canonical_competition("Mystery Cup", "Unknown") is None

    op = operational_identity.OperationalIdentityMixin.__new__(
        operational_identity.OperationalIdentityMixin
    )
    op.connection = conn  # type: ignore[assignment]
    norm_intl = competition_identity.normalize_canonical_competition(
        "soccerway", "FIFA World Cup 2026", "International"
    )
    assert op._resolve_exact_edition_competition(norm_intl) == world_cup_id


def test_rehoming_repoint_uses_lock_exact_retired_at_and_gist_guard() -> None:
    conn = _ScriptedConnection(lambda _q, _p: _FakeResult([]))
    competition_rehoming._ensure_retired_mappings_repointed(conn, uuid4())  # type: ignore[arg-type]
    queries = [q for q, _ in conn.queries]
    assert any("acquire_transaction_lock(20, 'product-identity-admission'" in q for q in queries)
    insert_sql = queries[-1]
    assert "m.valid_to = ret.retired_at" in insert_sql
    assert "interval '1 minute'" not in insert_sql
    assert "tstzrange(existing.valid_from, existing.valid_to, '[)')" in insert_sql


def test_cross_pr_canonical_convergence_invariant() -> None:
    # 1. Competition edition normalization + redirect root -> deterministic season_id.
    edition = competition_identity.extract_competition_edition("2026 FIFA World Cup Qualification")
    assert edition.base_name == "FIFA World Cup Qualification"
    assert edition.edition == "2026"
    root_comp_id = UUID("11111111-1111-1111-1111-111111111111")
    season_id = stable_id("season", root_comp_id, 2026)
    assert season_id == stable_id("season", root_comp_id, 2026)

    # 2. Canonical fixture survivor selection converges on the verified/live/provider-backed copy.
    loser = UUID("00000000-0000-0000-0000-000000000001")
    winner = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    t0 = datetime(2026, 6, 15, 18, 0, tzinfo=UTC)
    assert (
        min(
            (loser, winner),
            key=lambda fid: fixture_lineage.canonical_survivor_rank(
                final=(fid == winner),
                verified=True,
                holds_predictions=(fid == winner),
                provider_count=2 if fid == winner else 1,
                fixture_id=fid,
            ),
        )
        == winner
    )

    # 3. Indivisible cluster batching keeps all cluster members together.
    cluster = [str(loser), str(winner), str(uuid4())]
    clusters = external_fixture_reconciliation._eligible_duplicate_clusters(
        {"duplicates": [{"classification": "AUTO_ELIGIBLE", "fixtures": cluster}], "cases": []}
    )
    assert len(clusters) == 1
    assert set(map(str, clusters[0])) == set(cluster)
    assert t0.tzinfo is UTC
