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
          AND last_error NOT LIKE 'NO_STANDINGS_EXPECTED%'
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


_APPROVAL_REF_V2 = "remediate-identity-standings@2"

# (provider_team_id, canonical_team_id, canonical_name, country)
_DIRECT_UUID_SOCCERWAY_MAPPINGS: tuple[tuple[str, UUID, str, str], ...] = (
    ("dtMNCXyk", UUID("9810f000-2cc6-5062-93d6-7465c4c4c1a6"), "Indy Eleven", "USA"),
    ("8njPmvTl", UUID("8f6cf1c9-e994-5102-8cd4-8e97061c80f7"), "San Antonio", "USA"),
    ("n7hQTLN3", UUID("7ea71837-4ac6-5fa4-84df-9b3a3602eaee"), "Fundacion Amigos", "Argentina"),
    ("E3mSorY2", UUID("fd6bb0bc-0cac-52d5-8df0-92378dc2a946"), "Costa Brava", "Argentina"),
    (
        "UP87Tii5",
        UUID("ff046b66-8d95-5e64-9fb5-3e19c452940f"),
        "Wellington Phoenix II",
        "New Zealand",
    ),
    ("niXdFRnJ", UUID("17286874-2ac5-50ff-b996-af6353899f43"), "Côte d'Ivoire U17", "World"),
    ("h8oolhB3", UUID("d8c960e7-56fa-594a-9535-b0e57baa5b10"), "Paris Saint-Germain U21", "World"),
    ("G49IoEW1", UUID("f7643180-edf2-51be-9ba3-62ae5388411b"), "ŽNK Mura W", "World"),
    ("4017efed", UUID("4017efed-e177-5073-b1cf-9c756a18d684"), "Belasica", "Macedonia"),
)

# Correction: Macedonia Belasica Soccerway ID is INkzns51, not 4017efed.
_DIRECT_UUID_SOCCERWAY_MAPPINGS = (
    ("dtMNCXyk", UUID("9810f000-2cc6-5062-93d6-7465c4c4c1a6"), "Indy Eleven", "USA"),
    ("8njPmvTl", UUID("8f6cf1c9-e994-5102-8cd4-8e97061c80f7"), "San Antonio", "USA"),
    ("n7hQTLN3", UUID("7ea71837-4ac6-5fa4-84df-9b3a3602eaee"), "Fundacion Amigos", "Argentina"),
    ("E3mSorY2", UUID("fd6bb0bc-0cac-52d5-8df0-92378dc2a946"), "Costa Brava", "Argentina"),
    ("niXdFRnJ", UUID("17286874-2ac5-50ff-b996-af6353899f43"), "Côte d'Ivoire U17", "World"),
    ("h8oolhB3", UUID("d8c960e7-56fa-594a-9535-b0e57baa5b10"), "Paris Saint-Germain U21", "World"),
    ("G49IoEW1", UUID("f7643180-edf2-51be-9ba3-62ae5388411b"), "ŽNK Mura W", "World"),
    ("URbQf1o6", UUID("41043968-9815-5b9a-94c9-22fd25eb705c"), "Ohrid", "Macedonia"),
    ("tA2TWDkI", UUID("7fcd8a9c-bbf1-5762-8952-bffd61bf3d76"), "Kamjani", "Macedonia"),
    ("nXhUJfPh", UUID("f9e82073-81d3-5db8-a0ee-600beea09ea8"), "Teteks", "Macedonia"),
    ("INkzns51", UUID("4017efed-e177-5073-b1cf-9c756a18d684"), "Belasica", "Macedonia"),
    ("2RZnVeaJ", UUID("2a23b539-6f88-58b0-bf05-bd1180760144"), "Makedonija GjP", "Macedonia"),
    ("vieICppL", UUID("550b941b-b8f5-5e79-a917-c6e6f04ab7b6"), "Novaci", "Macedonia"),
    ("dMucBrM6", UUID("5957a7a1-7961-5650-8c71-bb221f685aeb"), "Detonit Plachkovica", "Macedonia"),
    ("nm791ddh", UUID("7ab6c1a6-10a2-5791-8778-7b4029aacd1d"), "Osogovo", "Macedonia"),
)

# (provider_team_id, soccerway_name, canonical_name, country)
_EXISTING_NAME_SOCCERWAY_MAPPINGS: tuple[tuple[str, str, str, str], ...] = (
    ("UP87Tii5", "Wellington Phoenix 2", "Wellington Phoenix B", "New Zealand"),
    ("CMVwerg2", "Velez Sarsfield 2", "Vélez Sársfield Res.", "Argentina"),
    ("jLdFI9ao", "Atl. Tucuman 2", "Atlético Tucumán Res.", "Argentina"),
    ("IwiYo4sG", "Union de Santa Fe 2", "Unión Santa Fe Res.", "Argentina"),
    ("I7xvB9xj", "Argentinos Jrs 2", "Argentinos Juniors Res.", "Argentina"),
    ("4CGOAl56", "Rosario Central 2", "Rosario Central Res.", "Argentina"),
    ("4GsKQzrM", "Instituto 2", "Instituto Res.", "Argentina"),
    ("2NEcQ61C", "San Lorenzo 2", "San Lorenzo Res.", "Argentina"),
    ("6eFbFKN7", "Gimnasia L.P. 2", "Gimnasia La Plata Res.", "Argentina"),
    ("ImG1OD5S", "Banfield 2", "Banfield Res.", "Argentina"),
    ("MwfEquoB", "Aldosivi 2", "Aldosivi Res.", "Argentina"),
    ("SpMY4btk", "Barracas Central 2", "Barracas Central Res.", "Argentina"),
    ("ITs1hOLR", "Sarmiento Junin 2", "Sarmiento Res.", "Argentina"),
    ("YmKzQr9p", "Tigre 2", "Tigre Res.", "Argentina"),
    ("ILDOZ8W0", "Godoy Cruz 2", "Godoy Cruz Res.", "Argentina"),
    ("ny6T98KC", "Belgrano 2", "Belgrano Córdoba Res.", "Argentina"),
    ("WCGa5aSh", "Central Cordoba 2", "Central Córdoba SdE Res.", "Argentina"),
    ("SrxCOHO9", "Sp. Hasselt U21", "Sp. Hasselt U21", "Belgium"),
    ("4GPjIkYj", "Beerschot VA U21", "K. Beerschot V.A. Reserve U21", "Belgium"),
    ("vwmAy0Zd", "Fatic", "Deportivo FATIC", "Bolivia"),
    ("KA5ejICS", "Wils. Cooperativas", "Wilstermann Cooperativa", "Bolivia"),
    ("h45W8ePb", "Tiquipaya", "Municipal Tiquipaya", "Bolivia"),
    ("Aoj81ds9", "U. Sucre", "Club Universitario", "Bolivia"),
    ("6TynrmLM", "Universitario de Tarija", "Universitario Tarija", "Bolivia"),
    ("IDdiI5q9", "1 de Mayo", "Primero Mayo", "Bolivia"),
    ("4MMs5Su9", "Ciudad Nueva SC", "Ciudad Nueva Santa Cruz", "Bolivia"),
    ("2HVT1AM4", "Goytacaz", "Goytacaz", "Brazil"),
    ("ObhR8Gde", "Duque de Caxias", "Duque de Caxias", "Brazil"),
    ("480Z6fR7", "Macae", "Macaé", "Brazil"),
    ("fZQud2L8", "EC de Patos", "EC de Patos", "Brazil"),
    ("riGXKNPA", "Juventude W", "Juventude W", "Brazil"),
    ("joukWniE", "Septemvri Sofia 2", "Septemvri Sofia II", "Bulgaria"),
    ("b3dGiv2O", "Slavia Sofia 2", "Slavia Sofia II", "Bulgaria"),
    ("6yoKBtoR", "Boca Juniors", "Boca Juniors de Cali", "Colombia"),
    ("jD7zZpR7", "Atletico F.C.", "Depor FC", "Colombia"),
    ("25WDovil", "Ind. Valle del Cauca", "Independiente Valle del Cauca", "Colombia"),
    ("2ep1QJXh", "B93 W", "B 93 W", "Denmark"),
    ("44lWrJig", "Dinamo Tbilisi 2", "Dinamo Tbilisi II", "Georgia"),
    ("Gn7TdH7T", "Darmstadt U21", "Darmstadt 98 II", "Germany"),
    ("GdxJccH5", "Valur", "Valur", "Iceland"),
    ("0fJuB8bB", "Lovcen", "Lovćen", "Montenegro"),
    ("K8YxVlJK", "Pruszkow", "Znicz Pruszków", "Poland"),
    ("6ZWeUuCB", "Hutnik Krakow", "Hutnik Kraków", "Poland"),
    ("bDxZirXL", "Swit Szczecin", "Świt Skolwin", "Poland"),
    ("QgsdWk7h", "Slask Wroclaw II", "Śląsk Wrocław II", "Poland"),
    ("h8xoasgL", "R. Rzeszow", "Resovia Rzeszów", "Poland"),
    ("hlwGVtpf", "Zambrow", "Olimpia Zambrów", "Poland"),
    ("U98O7DDm", "Wisla II", "Wisła Kraków II", "Poland"),
    ("nw8XrYwI", "Lubaczow", "Pogoń-Sokół Lubaczów", "Poland"),
    ("8Sq6TnGq", "Hearts B", "Heart of Midlothian B", "Scotland"),
    ("n9PQeCQQ", "B. Bystrica W", "Dukla Banská Bystrica W", "Slovakia"),
    ("xtEbvuhG", "Servette U21", "Servette II", "Switzerland"),
    ("hWExFimQ", "Nyva Ternopil 2", "Nyva Ternopil II", "Ukraine"),
    ("lKQxNMK7", "Oleksandriya 2", "Oleksandria II", "Ukraine"),
    ("Ewuc2ZKH", "Kolos Kovalivka 2", "Kolos Kovalivka II", "Ukraine"),
    ("0URlwflD", "Zhytomyr 2", "Polissya II", "Ukraine"),
)

# (provider_team_id, team_name, country) — genuinely new distinct teams with obs > 0
_NEW_SOCCERWAY_TEAMS: tuple[tuple[str, str, str], ...] = (
    ("ptCcSnC4", "Atletico Escobar", "Argentina"),
    ("YPbw4gvq", "Tucuman Central", "Argentina"),
    ("IVEZmcN8", "Gimnasia L.P. W", "Argentina"),
    ("pjF54UoA", "Banfield W", "Argentina"),
    ("82bURYxU", "Social Atletico Television W", "Argentina"),
    ("n99Rj4Hc", "Ferro W", "Argentina"),
    ("Ygmko1FC", "Huracan W", "Argentina"),
    ("Uey2kr6e", "Independiente W", "Argentina"),
    ("jidyl1Za", "Newells Old Boys W", "Argentina"),
    ("dhw8TNn9", "Union de Santa Fe W", "Argentina"),
    ("dfF86oXf", "Sportunion Mauer", "Austria"),
    ("06kAjzCD", "Floridsdorfer AC (Am)", "Austria"),
    ("pb7HHJtD", "Dinamo Helfort", "Austria"),
    ("AJn9Eu2g", "1980 Wien", "Austria"),
    ("UcnBX0Sa", "WAF Brigittenau", "Austria"),
    ("GQSSmymb", "Slovan HAC", "Austria"),
    ("rJ4nJFim", "Post Wien", "Austria"),
    ("MFMlI3yj", "Kagran", "Austria"),
    ("QLdfKxTR", "Francs Borains U21", "Belgium"),
    ("ChMynFHA", "Westerlo U21", "Belgium"),
    ("dpPuDfvI", "RAAL La Louviere U21", "Belgium"),
    ("IJDYtZAi", "Seraing U21", "Belgium"),
    ("pWrKNBAT", "K. Lierse S.K. U21", "Belgium"),
    ("2slMFdyq", "RFC Liege U21", "Belgium"),
    ("dpsswiAG", "Daring Brussels U21", "Belgium"),
    ("YJiRPPTo", "Libertad FC", "Bolivia"),
    ("K8TO2VBH", "Hiska Nacional", "Bolivia"),
    ("2D4RtiPr", "Ingenieros", "Bolivia"),
    ("MH9tYA4m", "Atletico Juniors", "Bolivia"),
    ("6whcRuwr", "Universitario Beni", "Bolivia"),
    ("2PSMCa4k", "Central Union", "Bolivia"),
    ("WUDenD1L", "CD Guadalajara", "Bolivia"),
    ("hEteRQ2r", "Desportiva A. W", "Brazil"),
    ("KU2HjNrA", "Jacioba W", "Brazil"),
    ("p6R4lmhk", "Campinense", "Brazil"),
    ("ltqieBp9", "Nacional de Patos", "Brazil"),
    ("fP9IpEU4", "Atl. Cajazeirense", "Brazil"),
    ("b9Z3QPyp", "Taruma U20 W", "Brazil"),
    ("rgTfSYT0", "Gremio U20 W", "Brazil"),
    ("rXPT5GfK", "Alianca GO U20 W", "Brazil"),
    ("nRZoUfal", "Vitoria U20 W", "Brazil"),
    ("rD1ngwBE", "Criciuma U20 W", "Brazil"),
    ("UT7BB9u3", "Mirassol W", "Brazil"),
    ("4jWS8FgT", "America PE W", "Brazil"),
    ("OrdKNr27", "Ibis W", "Brazil"),
    ("SxDusiH1", "Orbi", "Georgia"),
    ("dtPrOqR6", "Budva", "Montenegro"),
    ("pfgWiWEp", "Kozuf Gevgelija", "North Macedonia"),
    ("zBfN7rNl", "Gorno Lisice", "North Macedonia"),
    ("d6QvJRbk", "Yanapuma W", "Peru"),
    ("OUasehID", "Flamengo FBC W", "Peru"),
    ("xYZgDYTd", "Defensores W", "Peru"),
    ("21vqZeen", "UNSAAC W", "Peru"),
    ("b554grR1", "Killas W", "Peru"),
    ("CtGMAwZE", "Olimpija W", "Slovenia"),
    ("M1ecQoS0", "ZNK Ljubljana W", "Slovenia"),
    ("QPso5LfP", "Krim W", "Slovenia"),
    ("tjSFjRhg", "Gazon W", "Slovenia"),
    ("vZYOoTQo", "Cerklje W", "Slovenia"),
    ("OvHt9odT", "Zalec Trbovlje W", "Slovenia"),
)


def _latest_soccerway_snapshot(connection: Connection[Any], provider_team_id: str) -> Any:
    row = connection.execute(
        """
        SELECT source_snapshot_id
        FROM football.product_provider_fixture_observations
        WHERE provider_code = 'soccerway'
          AND (provider_home_team_id = %s OR provider_away_team_id = %s)
          AND source_snapshot_id IS NOT NULL
        ORDER BY observed_at DESC
        LIMIT 1
        """,
        (provider_team_id, provider_team_id),
    ).fetchone()
    return row[0] if row is not None else None


def _upsert_soccerway_team_mapping(
    connection: Connection[Any],
    *,
    provider_id: Any,
    provider_team_id: str,
    team_id: UUID,
    alias_name: str,
    country: str,
) -> str:
    existing = connection.execute(
        """
        SELECT tpm.team_id
        FROM football.team_provider_mappings tpm
        WHERE tpm.provider_id = %s
          AND tpm.provider_team_id = %s
          AND tpm.valid_to IS NULL
        """,
        (provider_id, provider_team_id),
    ).fetchone()
    if existing is not None:
        return "ALREADY_MAPPED"
    snapshot_id = _latest_soccerway_snapshot(connection, provider_team_id)
    if snapshot_id is None:
        return "MISSING_SNAPSHOT"
    now = datetime.now(UTC)
    with connection.transaction():
        connection.execute(
            """
            INSERT INTO football.product_team_aliases (
                provider_code, provider_team_id, normalized_name, country, team_id
            ) VALUES ('soccerway', %s, %s, %s, %s)
            ON CONFLICT (provider_code, provider_team_id) DO UPDATE SET
                normalized_name = EXCLUDED.normalized_name,
                country = EXCLUDED.country,
                team_id = EXCLUDED.team_id
            """,
            (provider_team_id, normalize_team_name(alias_name), country, team_id),
        )
        connection.execute(
            """
            INSERT INTO football.team_provider_mappings (
                team_id, provider_id, provider_team_id, valid_from, first_seen_at, last_seen_at,
                mapping_method, mapping_confidence, source_snapshot_id
            ) VALUES (%s, %s, %s, %s, %s, %s, 'manual', 1.0, %s)
            ON CONFLICT DO NOTHING
            """,
            (team_id, provider_id, provider_team_id, now, now, now, snapshot_id),
        )
    return "MAPPED"


def _apply_existing_soccerway_mappings(connection: Connection[Any]) -> dict[str, int]:
    provider_row = connection.execute(
        "SELECT id FROM football.providers WHERE code = 'soccerway'"
    ).fetchone()
    if provider_row is None:
        return {"missing_provider": 1}
    provider_id = provider_row[0]
    counts: dict[str, int] = {}
    for sw_id, team_id, cname, country in _DIRECT_UUID_SOCCERWAY_MAPPINGS:
        status = _upsert_soccerway_team_mapping(
            connection,
            provider_id=provider_id,
            provider_team_id=sw_id,
            team_id=team_id,
            alias_name=cname,
            country=country,
        )
        counts[status] = counts.get(status, 0) + 1

    for sw_id, sw_name, cname, country in _EXISTING_NAME_SOCCERWAY_MAPPINGS:
        row = connection.execute(
            """
            SELECT football.product_team_merge_at(team_id, clock_timestamp())
            FROM football.product_teams
            WHERE lower(name) = lower(%s) AND lower(country) = lower(%s)
            LIMIT 1
            """,
            (cname, country),
        ).fetchone()
        if row is None or row[0] is None:
            counts["CANONICAL_NOT_FOUND"] = counts.get("CANONICAL_NOT_FOUND", 0) + 1
            continue
        status = _upsert_soccerway_team_mapping(
            connection,
            provider_id=provider_id,
            provider_team_id=sw_id,
            team_id=row[0],
            alias_name=sw_name,
            country=country,
        )
        counts[status] = counts.get(status, 0) + 1
    return counts


def _create_and_map_new_teams(connection: Connection[Any]) -> dict[str, int]:
    provider_row = connection.execute(
        "SELECT id FROM football.providers WHERE code = 'soccerway'"
    ).fetchone()
    if provider_row is None:
        return {"missing_provider": 1}
    provider_id = provider_row[0]
    counts: dict[str, int] = {}
    now = datetime.now(UTC)
    for sw_id, team_name, country in _NEW_SOCCERWAY_TEAMS:
        existing_map = connection.execute(
            """
            SELECT 1 FROM football.team_provider_mappings
            WHERE provider_id = %s AND provider_team_id = %s AND valid_to IS NULL
            """,
            (provider_id, sw_id),
        ).fetchone()
        if existing_map is not None:
            counts["ALREADY_MAPPED"] = counts.get("ALREADY_MAPPED", 0) + 1
            continue
        snapshot_id = _latest_soccerway_snapshot(connection, sw_id)
        if snapshot_id is None:
            counts["MISSING_SNAPSHOT"] = counts.get("MISSING_SNAPSHOT", 0) + 1
            continue
        existing_team = connection.execute(
            """
            SELECT football.product_team_merge_at(team_id, clock_timestamp())
            FROM football.product_teams
            WHERE lower(name) = lower(%s) AND lower(country) = lower(%s)
            LIMIT 1
            """,
            (team_name, country),
        ).fetchone()
        if existing_team is not None and existing_team[0] is not None:
            team_id = existing_team[0]
            outcome_key = "MAPPED_EXISTING"
        else:
            country_slug = country.lower().replace(" ", "-")
            team_slug = normalize_team_name(team_name).replace(" ", "-")
            team_id = uuid5(NAMESPACE_URL, f"matchforge:team:{country_slug}:{team_slug}")
            with connection.transaction():
                connection.execute(
                    "INSERT INTO football.teams (id, entity_kind) VALUES (%s, 'club')"
                    " ON CONFLICT DO NOTHING",
                    (team_id,),
                )
                connection.execute(
                    """
                    INSERT INTO football.product_teams (team_id, name, country, updated_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (team_id) DO NOTHING
                    """,
                    (team_id, team_name, country, now),
                )
            outcome_key = "CREATED_AND_MAPPED"
        status = _upsert_soccerway_team_mapping(
            connection,
            provider_id=provider_id,
            provider_team_id=sw_id,
            team_id=team_id,
            alias_name=team_name,
            country=country,
        )
        key = outcome_key if status == "MAPPED" else status
        counts[key] = counts.get(key, 0) + 1
    return counts


def _reclassify_no_standings_expected(connection: Connection[Any]) -> dict[str, int]:
    with connection.transaction():
        reclassified = connection.execute(
            """
            UPDATE football.product_provider_refresh_state r
            SET last_error = 'NO_STANDINGS_EXPECTED',
                next_attempt_at = clock_timestamp() + interval '30 days',
                failed_requests = 0
            FROM football.product_competitions c
            WHERE r.provider_code = 'soccerway'
              AND r.resource_name = 'standings-sync:' || c.competition_id::text
              AND r.last_error LIKE 'NO_STANDINGS_FEED%%'
              AND (
                  c.competition_type IN ('CUP', 'FRIENDLY')
                  OR c.name ~* (
                      '\\m(cup|copa|coppa|coupe|pokal|pokalen|beker|taca|taça|'
                      'trophy|knockout|super\\s+cup|trofeo\\s+de\\s+campeones|'
                      'friendl(?:y|ies))\\M'
                  )
              )
              AND NOT EXISTS (
                  SELECT 1 FROM football.product_fixtures f
                  WHERE f.competition_id = c.competition_id
                    AND (f.round_name ILIKE '%%group%%' OR f.round_name ILIKE '%%league phase%%')
              )
            """
        ).rowcount
        cups_fixed = connection.execute(
            """
            UPDATE football.product_competitions c
            SET standings_available = false, updated_at = clock_timestamp()
            WHERE c.competition_type = 'CUP'
              AND c.standings_available = true
              AND NOT EXISTS (
                  SELECT 1 FROM football.product_standings_snapshots s
                  WHERE s.competition_id = c.competition_id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM football.product_fixtures f
                  WHERE f.competition_id = c.competition_id
                    AND (f.round_name ILIKE '%%group%%' OR f.round_name ILIKE '%%league phase%%')
              )
            """
        ).rowcount
    return {
        "reclassified_no_standings_expected": reclassified,
        "cups_standings_available_fixed": cups_fixed,
    }


def run_identity_standings_remediation_v2(connection: Connection[Any]) -> dict[str, Any]:
    """Run v2 governed identity, new-team creation, classification, and standings remediation."""
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        aliases = team_identity_aliases.seed_confirmed_canonical_aliases(
            cursor, recorded_by=_APPROVAL_REF_V2
        )
    return {
        "aliases": aliases,
        "existing_mappings": _apply_existing_soccerway_mappings(connection),
        "new_teams": _create_and_map_new_teams(connection),
        "no_standings_expected": _reclassify_no_standings_expected(connection),
        "standings_sync": _sync_remediated_standings(connection),
    }
