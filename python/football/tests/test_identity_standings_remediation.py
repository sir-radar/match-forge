"""Unit tests for Stage 4 identity, competition redirect, and standings remediation."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID

from football.product.identity_standings_remediation import (
    _MERGE_CANDIDATES,
    _STANDINGS_COMPETITION_IDS,
    _ensure_libya_shabab_al_ghar,
    _sync_remediated_standings,
    run_identity_standings_remediation,
)


def test_merge_candidates_have_distinct_survivor_and_absorbed_uuids() -> None:
    assert len(_MERGE_CANDIDATES) >= 20
    for label, survivor, absorbed in _MERGE_CANDIDATES:
        assert label
        assert isinstance(survivor, UUID)
        assert isinstance(absorbed, UUID)
        assert survivor != absorbed


def test_run_identity_standings_remediation_skips_cleanly_without_soccerway_env(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._seed_aliases",
        lambda _conn: {"registered": 5, "skipped": 0},
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._redirect_trinidad_competition",
        lambda _conn: "REDIRECTED",
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._ensure_libya_shabab_al_ghar",
        lambda _conn: "CREATED_AND_MAPPED",
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._repair_bolivia_playoff_round",
        lambda _conn: 1,
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._repair_east_bengal_isl_conflation",
        lambda _conn: 4,
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._apply_governed_merges",
        lambda _conn: [{"label": "Salford City", "status": "MERGED", "pairs": 2}],
    )
    with patch(
        "football.product.identity_standings_remediation.SoccerwaySource",
        side_effect=RuntimeError("SOCCERWAY_BASE_URL not configured"),
    ):
        result = run_identity_standings_remediation(MagicMock())

    assert result["aliases"] == {"registered": 5, "skipped": 0}
    assert result["trinidad_redirect"] == "REDIRECTED"
    assert result["libya_shabab_al_ghar"] == "CREATED_AND_MAPPED"
    assert result["bolivia_playoff_repaired"] == 1
    assert result["east_bengal_isl_repaired"] == 4
    assert result["standings_sync"]["status"] == "SKIPPED_NO_CLIENT"


def test_ensure_libya_shabab_al_ghar_uses_valid_manual_mapping_method() -> None:
    executed: list[tuple[str, Any]] = []
    provider_id = UUID("a2f01ca9-2d2f-55ee-9439-b95d558f8aa3")
    snapshot_id = UUID("4af9601d-d784-5082-baf0-bda1c348425f")

    class FakeCursor:
        def __init__(self, row: tuple[Any, ...] | None) -> None:
            self._row = row

        def fetchone(self) -> tuple[Any, ...] | None:
            return self._row

    def fake_execute(query: str, params: Any = None) -> FakeCursor:
        executed.append((query, params))
        if "FROM football.team_provider_mappings tpm" in query:
            return FakeCursor(None)
        if "SELECT id FROM football.providers" in query:
            return FakeCursor((provider_id,))
        if "SELECT source_snapshot_id" in query:
            return FakeCursor((snapshot_id,))
        return FakeCursor(None)

    conn = MagicMock()
    conn.transaction.return_value = nullcontext()
    conn.execute.side_effect = fake_execute

    assert _ensure_libya_shabab_al_ghar(conn) == "CREATED_AND_MAPPED"
    mapping_inserts = [
        params for sql, params in executed if "INSERT INTO football.team_provider_mappings" in sql
    ]
    assert len(mapping_inserts) == 1
    assert mapping_inserts[0][5] == "manual"
    assert mapping_inserts[0][6] == snapshot_id


def test_sync_remediated_standings_retries_failing_competitions_deduplicated(
    monkeypatch: Any,
) -> None:
    extra_comp = "3387eaef-f76f-55d8-b40c-fe6db2365447"
    duplicate_comp = _STANDINGS_COMPETITION_IDS[0]
    seen_competitions: list[str] = []

    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [(duplicate_comp,), (extra_comp,)]

    monkeypatch.setattr(
        "football.product.identity_standings_remediation.SoccerwaySource",
        lambda: object(),
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation.SoccerwayClient",
        lambda _src: object(),
    )

    def fake_sync(_conn: Any, _client: Any, *, competition: str, **_kwargs: Any) -> dict[str, Any]:
        seen_competitions.append(competition)
        return {
            "competitions_attempted": 1,
            "competitions_updated": 1 if competition == extra_comp else 0,
            "tables_persisted": 1 if competition == extra_comp else 0,
            "unmapped_team": 0,
            "no_standings_feed": 0,
            "errors": [],
        }

    monkeypatch.setattr(
        "football.product.identity_standings_remediation.sync_soccerway_standings",
        fake_sync,
    )

    result = _sync_remediated_standings(conn)
    assert seen_competitions == [*_STANDINGS_COMPETITION_IDS, extra_comp]
    assert result["status"] == "COMPLETED"
    assert result["competitions_targeted"] == len(_STANDINGS_COMPETITION_IDS) + 1
    assert result["competitions_attempted"] == len(_STANDINGS_COMPETITION_IDS) + 1
    assert result["competitions_updated"] == 1
    assert result["tables_persisted"] == 1


def test_run_identity_standings_remediation_v2_is_idempotent_with_no_client(
    monkeypatch: Any,
) -> None:
    from football.product.identity_standings_remediation import (
        run_identity_standings_remediation_v2,
    )

    monkeypatch.setattr(
        "football.product.identity_standings_remediation.team_identity_aliases.seed_confirmed_canonical_aliases",
        lambda _cur, **_kw: {"registered": 0, "skipped": 0},
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._apply_existing_soccerway_mappings",
        lambda _conn: {"ALREADY_MAPPED": 10},
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._create_and_map_new_teams",
        lambda _conn: {"ALREADY_MAPPED": 5},
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._reclassify_no_standings_expected",
        lambda _conn: {
            "reclassified_no_standings_expected": 0,
            "cups_standings_available_fixed": 0,
        },
    )
    monkeypatch.setattr(
        "football.product.identity_standings_remediation._sync_remediated_standings",
        lambda _conn: {"status": "SKIPPED_NO_CLIENT", "reason": "test"},
    )

    result = run_identity_standings_remediation_v2(MagicMock())
    assert result["existing_mappings"] == {"ALREADY_MAPPED": 10}
    assert result["new_teams"] == {"ALREADY_MAPPED": 5}
    assert result["standings_sync"]["status"] == "SKIPPED_NO_CLIENT"
