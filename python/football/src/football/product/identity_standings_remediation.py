"""Idempotent governed remediation for Stage 4 identity, competition, and standings gaps."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from psycopg import Connection
from psycopg.rows import dict_row

from football.identity.names import normalize_team_name
from football.product import competition_redirects, team_identity_aliases, team_merge
from football.product.soccerway_standings import sync_soccerway_standings
from football.providers.soccerway import SoccerwayClient
from football.providers.sources.soccerway import SoccerwaySource

_APPROVAL_REF = "remediate-identity-standings@1"
_TRINIDAD_PRO_LEAGUE = UUID("f4e0dca8-c479-518f-8eab-2a828d271816")
_TRINIDAD_TTPFL = UUID("929d4d54-b542-5498-b6f7-988d84b04f09")
_BOLIVIA_PLAYOFF_LEG2 = UUID("3daffbde-6f93-559f-b851-f41afd17087d")
_EAST_BENGAL_SENIOR = UUID("7e1f0c21-2e2c-5f86-8cd5-cc716b823032")
_EAST_BENGAL_II = UUID("dcdab237-a4a0-5819-bd1e-5e96b80960c5")
_ISL_COMPETITION = UUID("5084e804-87ce-5164-8b73-cb6af6fd44ab")
_SHABAB_AL_GHAR_ID = uuid5(NAMESPACE_URL, "matchforge:team:libya:shabab-al-ghar")

_MERGE_CANDIDATES: tuple[tuple[str, UUID, UUID], ...] = (
    (
        "Hull City",
        UUID("48f24a7e-4b57-5483-92e8-3abbe9293851"),
        UUID("962cd542-ddf7-5747-b6e6-6f2636c1c057"),
    ),
    (
        "Roma",
        UUID("7be3abc7-81b0-5341-b578-80a2e80d2238"),
        UUID("a26833ec-6b5f-5b3b-96d4-c5dfe071b78c"),
    ),
    (
        "Sassuolo",
        UUID("5d759661-f7db-558f-add1-0439c92054f3"),
        UUID("4ec1478d-4a91-5525-8940-da866966226a"),
    ),
    (
        "Athletic Club",
        UUID("692958c4-2052-5296-8b1f-8ae7c179cbe8"),
        UUID("6c503894-d6c8-5455-86d8-aa9e97546a8a"),
    ),
    (
        "Borussia Mönchengladbach",
        UUID("19b59125-f3b1-5888-933f-fe16b8550c2c"),
        UUID("573dafc1-0210-525f-b4ae-7575dcaa603d"),
    ),
    (
        "Cambridge United",
        UUID("8c653e08-cdb7-5b30-9b5d-d1f7d8297cdc"),
        UUID("b8ba6b28-c1f1-5d37-b729-2ba5e6d7baa1"),
    ),
    (
        "Stevenage",
        UUID("15f83cce-ec35-5159-826f-f66fc9409374"),
        UUID("c692ebca-79c7-5b92-8f2e-df7ff4cf10db"),
    ),
    (
        "Salford City",
        UUID("1ea08310-f865-59a0-a70f-94c18306e376"),
        UUID("03e65251-1c91-57e0-84a7-a1f07bb00b3c"),
    ),
    (
        "Mohun Bagan SG (ATK)",
        UUID("bef5b02d-5e3a-5ba4-8bcc-683c660c5cab"),
        UUID("e8760dd5-9af3-5920-8ef5-14126b1a68c1"),
    ),
    (
        "Mohun Bagan SG (SW)",
        UUID("bef5b02d-5e3a-5ba4-8bcc-683c660c5cab"),
        UUID("4c894a15-60e7-5a3c-9bc7-2ccc51b99473"),
    ),
    (
        "East Bengal (PA)",
        UUID("7e1f0c21-2e2c-5f86-8cd5-cc716b823032"),
        UUID("85a51647-9d11-5bf8-a810-9770a5f534cb"),
    ),
    (
        "East Bengal (AF)",
        UUID("7e1f0c21-2e2c-5f86-8cd5-cc716b823032"),
        UUID("1173294a-e505-5f6c-bdb2-5f128b11dd53"),
    ),
    (
        "Vasco da Gama (FDO)",
        UUID("01d90ffb-01a9-5bfe-b16c-069b1cbc6d3d"),
        UUID("f8e0e08b-d1d6-5fbc-84b8-fa8c152da79a"),
    ),
    (
        "Vasco da Gama (OF1)",
        UUID("01d90ffb-01a9-5bfe-b16c-069b1cbc6d3d"),
        UUID("7a4ec81d-5e66-5e4b-aeb4-8d4243ceb8b0"),
    ),
    (
        "Vasco da Gama (OF2)",
        UUID("01d90ffb-01a9-5bfe-b16c-069b1cbc6d3d"),
        UUID("ef1e4427-957a-5377-9319-c81e26ad9ec7"),
    ),
    (
        "Indy Eleven (PA)",
        UUID("9810f000-2cc6-5062-93d6-7465c4c4c1a6"),
        UUID("04378caa-0aec-5a76-aa45-7d2a2c59c896"),
    ),
    (
        "Indy Eleven (Unmapped)",
        UUID("9810f000-2cc6-5062-93d6-7465c4c4c1a6"),
        UUID("f47f034b-1833-57f1-9bf1-1a3ffe714fd9"),
    ),
    (
        "K. Lierse S.K. (SW)",
        UUID("4fd0f2f2-7f34-58e6-b85c-c99e82188b6a"),
        UUID("e03cd571-58af-5468-9f23-aee05208c178"),
    ),
    (
        "K. Lierse S.K. (FM)",
        UUID("4fd0f2f2-7f34-58e6-b85c-c99e82188b6a"),
        UUID("c08a7288-f588-5850-9330-146e580f9692"),
    ),
    (
        "K. Lierse S.K. (PA)",
        UUID("4fd0f2f2-7f34-58e6-b85c-c99e82188b6a"),
        UUID("03c5a7e9-1a64-591c-b5d3-8a67a505554b"),
    ),
    (
        "Esteghlal (SW/AF)",
        UUID("64f64f0b-58f0-52c0-9bf3-46a4157a4e4c"),
        UUID("5d658f7b-fb83-5b42-ad7d-d3ecf1be235d"),
    ),
    (
        "Esteghlal (Base)",
        UUID("64f64f0b-58f0-52c0-9bf3-46a4157a4e4c"),
        UUID("e830487b-7295-52cc-974a-976f12bd6bb4"),
    ),
    (
        "Sardarapat 2",
        UUID("3114a325-450f-56cd-859d-973525a7dde6"),
        UUID("716b6741-165f-56c4-911c-ad825153e9c1"),
    ),
)

_STANDINGS_COMPETITION_IDS: tuple[str, ...] = (
    "f0a7478c-16ac-5b2b-aba8-88aefbbe127a",  # Libya Premier League
    "f4e0dca8-c479-518f-8eab-2a828d271816",  # Trinidad & Tobago Pro League
    "1489c64f-47f1-5d55-b523-cfae82d26e0c",  # Brazil Serie A
    "da940c26-21ba-5584-836f-2c133def3b53",  # USA USL Championship
    "f29cbbae-42e3-5486-a2c1-6c7eb767549e",  # Bolivia Nacional B
    "179eab67-1281-52e7-8bc1-56719d45d509",  # South Korea K League 1
    "5084e804-87ce-5164-8b73-cb6af6fd44ab",  # India ISL
    "2b741f00-2715-554b-9c74-e0274694f9cc",  # England Premier League
    "4889a2d4-659a-5f5e-bbcb-81fc6538a6a0",  # England League One
    "e4cf1cee-9290-5ee0-b1b7-e7eea69ddd41",  # England League Two
    "3cea18a0-7a31-5ca3-8e93-9f5c260bdd8b",  # Italy Serie A
)


def _seed_aliases(connection: Connection[Any]) -> dict[str, int]:
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        return team_identity_aliases.seed_confirmed_canonical_aliases(
            cursor, recorded_by=_APPROVAL_REF
        )


def _redirect_trinidad_competition(connection: Connection[Any]) -> str:
    row = connection.execute(
        "SELECT football.product_competition_root(%s)",
        (_TRINIDAD_TTPFL,),
    ).fetchone()
    if row is not None and row[0] == _TRINIDAD_PRO_LEAGUE:
        return "ALREADY_REDIRECTED"
    redirect = competition_redirects.Redirect(
        competition=_TRINIDAD_TTPFL,
        root=_TRINIDAD_PRO_LEAGUE,
        rule=competition_redirects.SCHEDULE_RULE,
        evidence={
            "reason": (
                "TT Premier Football League (TTPFL) is the successor/current name of Pro League"
            ),
            "pro_league_id": str(_TRINIDAD_PRO_LEAGUE),
            "ttpfl_id": str(_TRINIDAD_TTPFL),
            "approval": _APPROVAL_REF,
        },
    )
    recorded = competition_redirects.record(connection, [redirect])
    return "REDIRECTED" if recorded else "NO_OP"


def _ensure_libya_shabab_al_ghar(connection: Connection[Any]) -> str:
    existing = connection.execute(
        """
        SELECT tpm.team_id
        FROM football.team_provider_mappings tpm
        JOIN football.providers p ON p.id = tpm.provider_id
        WHERE p.code = 'soccerway' AND tpm.provider_team_id = 'YVLMyjwg' AND tpm.valid_to IS NULL
        """
    ).fetchone()
    if existing is not None:
        return "ALREADY_MAPPED"
    now = datetime.now(UTC)
    with connection.transaction():
        provider_row = connection.execute(
            "SELECT id FROM football.providers WHERE code = 'soccerway'"
        ).fetchone()
        if provider_row is None:
            return "MISSING_PROVIDER"
        provider_id = provider_row[0]
        snapshot_row = connection.execute(
            """
            SELECT source_snapshot_id
            FROM football.product_provider_fixture_observations
            WHERE provider_code = 'soccerway'
              AND (provider_home_team_id = 'YVLMyjwg' OR provider_away_team_id = 'YVLMyjwg')
              AND source_snapshot_id IS NOT NULL
            ORDER BY observed_at DESC
            LIMIT 1
            """
        ).fetchone()
        if snapshot_row is None:
            return "MISSING_SNAPSHOT"
        source_snapshot_id = snapshot_row[0]
        connection.execute(
            "INSERT INTO football.teams (id, entity_kind) VALUES (%s, 'club')"
            " ON CONFLICT DO NOTHING",
            (_SHABAB_AL_GHAR_ID,),
        )
        connection.execute(
            """
            INSERT INTO football.product_teams (team_id, name, country, updated_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (team_id) DO NOTHING
            """,
            (_SHABAB_AL_GHAR_ID, "Shabab Al Ghar", "Libya", now),
        )
        connection.execute(
            """
            INSERT INTO football.product_team_aliases (
                provider_code, provider_team_id, normalized_name, country, team_id
            ) VALUES ('soccerway', 'YVLMyjwg', %s, 'Libya', %s)
            ON CONFLICT (provider_code, provider_team_id) DO UPDATE SET
                normalized_name = EXCLUDED.normalized_name,
                country = EXCLUDED.country,
                team_id = EXCLUDED.team_id
            """,
            (normalize_team_name("Shabab Al Ghar"), _SHABAB_AL_GHAR_ID),
        )
        connection.execute(
            """
            INSERT INTO football.team_provider_mappings (
                team_id, provider_id, provider_team_id, valid_from, first_seen_at, last_seen_at,
                mapping_method, mapping_confidence, source_snapshot_id
            ) VALUES (%s, %s, 'YVLMyjwg', %s, %s, %s, %s, 1.0, %s)
            ON CONFLICT DO NOTHING
            """,
            (_SHABAB_AL_GHAR_ID, provider_id, now, now, now, "manual", source_snapshot_id),
        )
    return "CREATED_AND_MAPPED"


def _repair_bolivia_playoff_round(connection: Connection[Any]) -> int:
    with connection.transaction():
        cursor = connection.execute(
            """
            UPDATE football.product_fixtures
            SET round_name = 'Final', updated_at = clock_timestamp()
            WHERE fixture_id = %s
              AND COALESCE(round_name, '') = ''
            """,
            (_BOLIVIA_PLAYOFF_LEG2,),
        )
        return cursor.rowcount


def _repair_east_bengal_isl_conflation(connection: Connection[Any]) -> int:
    with connection.transaction():
        acl2_rows = connection.execute(
            """
            SELECT competition_id
            FROM football.product_competitions
            WHERE name ILIKE '%AFC Champions League Two%'
            """
        ).fetchall()
        senior_comps = [_ISL_COMPETITION, *(row[0] for row in acl2_rows)]
        home_cur = connection.execute(
            """
            UPDATE football.product_fixtures
            SET home_team_id = %s, updated_at = clock_timestamp()
            WHERE competition_id = ANY(%s)
              AND kickoff_at >= '2026-07-01T00:00:00Z'
              AND home_team_id = %s
            """,
            (_EAST_BENGAL_SENIOR, senior_comps, _EAST_BENGAL_II),
        )
        away_cur = connection.execute(
            """
            UPDATE football.product_fixtures
            SET away_team_id = %s, updated_at = clock_timestamp()
            WHERE competition_id = ANY(%s)
              AND kickoff_at >= '2026-07-01T00:00:00Z'
              AND away_team_id = %s
            """,
            (_EAST_BENGAL_SENIOR, senior_comps, _EAST_BENGAL_II),
        )
        return home_cur.rowcount + away_cur.rowcount


def _apply_governed_merges(connection: Connection[Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for label, survivor, absorbed in _MERGE_CANDIDATES:
        current = connection.execute(
            "SELECT football.product_team_merge_at(%s, clock_timestamp())",
            (absorbed,),
        ).fetchone()
        if current is not None and current[0] != absorbed:
            results.append({"label": label, "status": "ALREADY_MERGED"})
            continue
        planned = team_merge.preview(connection, survivor, absorbed, 1)
        gate = planned["evidence"]["gate"]
        if not gate["passed"]:
            results.append(
                {
                    "label": label,
                    "status": "BLOCKED",
                    "failures": gate["failures"][:10],
                }
            )
            continue
        applied = team_merge.apply_merge(
            connection,
            survivor,
            absorbed,
            1,
            _APPROVAL_REF,
            confirm=True,
            expected_evidence_sha256=planned["evidence_sha256"],
        )
        results.append(
            {
                "label": label,
                "status": "MERGED",
                "pairs": applied["pairs"],
            }
        )
    return results


def _failing_standings_competition_ids(connection: Connection[Any]) -> list[str]:
    rows = connection.execute(
        """
        SELECT split_part(resource_name, ':', 2)
        FROM football.product_provider_refresh_state
        WHERE provider_code = 'soccerway'
          AND resource_name LIKE 'standings-sync:%'
          AND last_error IS NOT NULL
          AND last_error <> ''
          AND last_error NOT LIKE 'NO_STANDINGS_FEED%'
        ORDER BY resource_name
        """
    ).fetchall()
    return [str(row[0]) for row in rows if row and row[0]]


def _sync_remediated_standings(connection: Connection[Any]) -> dict[str, Any]:
    try:
        client = SoccerwayClient(SoccerwaySource())
    except Exception as exc:  # noqa: BLE001
        return {"status": "SKIPPED_NO_CLIENT", "reason": str(exc)[:200]}
    failing_ids = _failing_standings_competition_ids(connection)
    target_ids = list(dict.fromkeys([*_STANDINGS_COMPETITION_IDS, *failing_ids]))
    attempted = 0
    updated = 0
    tables_persisted = 0
    unmapped_team = 0
    no_standings_feed = 0
    errors: list[dict[str, str]] = []
    for comp_id in target_ids:
        try:
            summary = sync_soccerway_standings(
                connection,
                client,
                competition=comp_id,
                limit=1,
                force=True,
            )
            attempted += int(summary.get("competitions_attempted", 0))
            updated += int(summary.get("competitions_updated", 0))
            tables_persisted += int(summary.get("tables_persisted", 0))
            unmapped_team += int(summary.get("unmapped_team", 0))
            no_standings_feed += int(summary.get("no_standings_feed", 0))
            for err in summary.get("errors") or []:
                if len(errors) < 60:
                    errors.append({"competition_id": comp_id, "error": str(err)[:200]})
        except Exception as exc:  # noqa: BLE001
            if len(errors) < 60:
                errors.append({"competition_id": comp_id, "error": str(exc)[:200]})
    return {
        "status": "COMPLETED",
        "competitions_targeted": len(target_ids),
        "competitions_attempted": attempted,
        "competitions_updated": updated,
        "tables_persisted": tables_persisted,
        "unmapped_team": unmapped_team,
        "no_standings_feed": no_standings_feed,
        "errors": errors,
    }


def run_identity_standings_remediation(connection: Connection[Any]) -> dict[str, Any]:
    """Run all governed identity, competition redirect, and standings remediations."""
    return {
        "aliases": _seed_aliases(connection),
        "trinidad_redirect": _redirect_trinidad_competition(connection),
        "libya_shabab_al_ghar": _ensure_libya_shabab_al_ghar(connection),
        "bolivia_playoff_repaired": _repair_bolivia_playoff_round(connection),
        "east_bengal_isl_repaired": _repair_east_bengal_isl_conflation(connection),
        "team_merges": _apply_governed_merges(connection),
        "standings_sync": _sync_remediated_standings(connection),
    }
