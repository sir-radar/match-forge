"""Canonical team alias registry and promotion helpers.

Aliases attach to existing V3 canonical team IDs (resolved through any active
team merge) and carry provenance, confidence, optional provider scoping, and
optional validity dates. They never merge distinct canonical clubs.

An alias applies where it was verified: in one competition, in one country's
competitions, or everywhere after a recorded global review (``evidence.global_review``).
The database derives that scope; an alias without one is kept and never applied.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from psycopg import Cursor

from football.identity.names import normalize_team_name

VALID_ALIAS_KINDS = frozenset(
    {
        "HISTORICAL_NAME",
        "CLUB_RENAME",
        "ABBREVIATION",
        "SPONSOR_NAME",
        "MULTILINGUAL",
        "TRANSLITERATION",
        "NICKNAME",
        "PROVIDER_LABEL",
    }
)
VALID_CONFIDENCES = frozenset({"CONFIRMED", "CORROBORATED"})


@dataclass(frozen=True, slots=True)
class CanonicalTeamAlias:
    """One active canonical or provider-scoped team alias."""

    alias_id: UUID
    team_id: UUID
    alias_name: str
    normalized_name: str
    alias_kind: str
    provider_code: str | None
    country: str | None
    confidence: str
    provenance: str
    valid_from: date | None = None
    valid_to: date | None = None
    evidence: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ConfirmedAliasSeed:
    """Curated, evidence-backed alias attached to an existing canonical club."""

    canonical_name: str
    alias_name: str
    alias_kind: str
    provenance: str
    country: str | None = None
    provider_code: str | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    team_category: str | None = None
    competition_name: str | None = None
    same_club_names: tuple[str, ...] = ()


CURATED_CANONICAL_TEAM_ALIASES: tuple[ConfirmedAliasSeed, ...] = (
    ConfirmedAliasSeed(
        "FC Iberia 1999",
        "Saburtalo Tbilisi",
        "CLUB_RENAME",
        "FC Saburtalo Tbilisi renamed to FC Iberia 1999 in 2024; external label retained",
        country="Georgia",
    ),
    ConfirmedAliasSeed(
        "FC Iberia 1999",
        "FC Saburtalo Tbilisi",
        "CLUB_RENAME",
        "FC Saburtalo Tbilisi renamed to FC Iberia 1999 in 2024; external label retained",
        country="Georgia",
    ),
    ConfirmedAliasSeed(
        "Cong An Ha Noi",
        "Công An Nhân Dân",
        "CLUB_RENAME",
        "Cong An Nhan Dan renamed to Cong An Ha Noi FC",
        country="Vietnam",
    ),
    ConfirmedAliasSeed(
        "SC Delhi",
        "Sporting Delhi",
        "ABBREVIATION",
        "Sporting Club Delhi printed as SC Delhi in catalogue and Sporting Delhi externally",
        country="India",
    ),
    ConfirmedAliasSeed(
        "St. Truiden",
        "St Truidense",
        "MULTILINGUAL",
        "Sint-Truidense VV printed as St Truidense and St. Truiden across providers",
        country="Belgium",
    ),
    ConfirmedAliasSeed(
        "Johor DT",
        "Johor Darul Takzim FC",
        "ABBREVIATION",
        "Johor Darul Ta'zim FC abbreviated as Johor DT",
        country="Malaysia",
    ),
    ConfirmedAliasSeed(
        "FK Jablonec",
        "Baumit Jablonec",
        "SPONSOR_NAME",
        "Historical sponsor name Baumit Jablonec for FK Jablonec",
        country="Czech-Republic",
    ),
    ConfirmedAliasSeed(
        "Al-Fayha",
        "Al Faiha",
        "TRANSLITERATION",
        "Arabic transliteration variant Al Faiha / Al-Fayha",
        country="Saudi Arabia",
    ),
    ConfirmedAliasSeed(
        "OH Leuven",
        "Oud-Heverlee Leuven",
        "ABBREVIATION",
        "Oud-Heverlee Leuven abbreviated as OH Leuven",
        country="Belgium",
    ),
    ConfirmedAliasSeed(
        "OH Leuven",
        "Oud Heverlee",
        "ABBREVIATION",
        "Oud-Heverlee Leuven printed as Oud Heverlee / OH Leuven",
        country="Belgium",
    ),
    ConfirmedAliasSeed(
        "Al-Qadisiyah FC",
        "Al Qadisiya",
        "TRANSLITERATION",
        "Arabic transliteration variant Al Qadisiya / Al-Qadisiyah FC",
        country="Saudi Arabia",
    ),
    ConfirmedAliasSeed(
        "Sumqayıt",
        "Sumgayit",
        "TRANSLITERATION",
        "Azerbaijani/English transliteration Sumgayit / Sumqayıt",
        country="Azerbaijan",
    ),
    ConfirmedAliasSeed(
        "Virton",
        "Excelsior Virton",
        "HISTORICAL_NAME",
        "Royal Excelsior Virton full name vs short catalogue name Virton",
        country="Belgium",
    ),
    ConfirmedAliasSeed(
        "Tottenham Hotspur W",
        "Spurs Women",
        "NICKNAME",
        "Tottenham Hotspur Women commonly printed as Spurs Women",
        country="England",
    ),
    ConfirmedAliasSeed(
        "Hamburger SV",
        "Hamburg",
        "ABBREVIATION",
        "Hamburger SV commonly printed as Hamburg",
        country="Germany",
    ),
    ConfirmedAliasSeed(
        "BFC Preussen",
        "Preussen Berlin",
        "PROVIDER_LABEL",
        "BFC Preussen (Berlin) printed as Preussen Berlin by PredictZ",
        country="Germany",
    ),
    ConfirmedAliasSeed(
        "Al Buqa'a",
        "Al Baqaa",
        "TRANSLITERATION",
        "Arabic transliteration variant Al Baqaa / Al Buqa'a",
        country="Jordan",
    ),
    ConfirmedAliasSeed(
        "Police FC",
        "Kenya Police",
        "PROVIDER_LABEL",
        "Kenya Police FC printed as Police FC in Kenyan Premier League catalogue",
        country="Kenya",
    ),
    ConfirmedAliasSeed(
        "Moghreb Tetouan",
        "Maghrib Tetouan",
        "TRANSLITERATION",
        "Arabic transliteration variant Maghrib Tetouan / Moghreb Tetouan",
        country="Morocco",
    ),
    ConfirmedAliasSeed(
        "Widad Témara",
        "Wydad Temara",
        "TRANSLITERATION",
        "Arabic transliteration variant Wydad Temara / Widad Temara",
        country="Morocco",
    ),
    ConfirmedAliasSeed(
        "Al-Ittihad FC",
        "Ittihad Jeddah",
        "PROVIDER_LABEL",
        "Al-Ittihad Club (Jeddah) printed as Ittihad Jeddah in Saudi Pro League",
        country="Saudi Arabia",
    ),
    ConfirmedAliasSeed(
        "Gent U23",
        "KAA Gent II",
        "PROVIDER_LABEL",
        "Jong KAA Gent / Gent U23 printed as KAA Gent II in Challenger Pro League",
        country="Belgium",
    ),
    ConfirmedAliasSeed(
        "Gent U23",
        "Jeugd KAA Gent B",
        "PROVIDER_LABEL",
        "Jong KAA Gent / Gent U23 printed as Jeugd KAA Gent B in Challenger Pro League",
        country="Belgium",
    ),
    ConfirmedAliasSeed(
        "Puskas Academy",
        "Puskas Akademia",
        "MULTILINGUAL",
        "Puskas Akademia FC printed as Puskas Academy in catalogue",
        country="Hungary",
        team_category="ACADEMY",
    ),
    ConfirmedAliasSeed(
        "Puskas Academy",
        "Puskas",
        "ABBREVIATION",
        "Puskas Akademia FC abbreviated as Puskas in Hungary NB I",
        country="Hungary",
        team_category="ACADEMY",
    ),
    ConfirmedAliasSeed(
        "Debreceni VSC",
        "VSC Debrecen",
        "PROVIDER_LABEL",
        "Debreceni VSC printed with VSC prefix externally",
        country="Hungary",
    ),
    ConfirmedAliasSeed(
        "Ferencvarosi TC",
        "Ferencvaros",
        "ABBREVIATION",
        "Ferencvarosi TC commonly printed as Ferencvaros",
        country="Hungary",
    ),
    ConfirmedAliasSeed(
        "Ferencvarosi TC",
        "Ferencvárosi",
        "ABBREVIATION",
        "Ferencvarosi TC commonly printed as Ferencvárosi",
        country="Hungary",
    ),
    ConfirmedAliasSeed(
        "URA",
        "Uganda Revenue Authority",
        "ABBREVIATION",
        "Uganda Revenue Authority SC abbreviated as URA in catalogue",
        country="Uganda",
    ),
    ConfirmedAliasSeed(
        "Nestos Chrisoupolis",
        "Nestos Chrysoupoli",
        "TRANSLITERATION",
        "Greek transliteration variant Nestos Chrysoupoli / Nestos Chrisoupolis",
        country="Greece",
    ),
    ConfirmedAliasSeed(
        "El Mokawloon",
        "Al Moqawloon Al Arab",
        "TRANSLITERATION",
        "Arabic transliteration variant Al Moqawloon Al Arab / El Mokawloon",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Abu Qair Semad",
        "Abo Qir Semad",
        "TRANSLITERATION",
        "Arabic transliteration variant Abo Qir Semad / Abu Qair Semad",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Minerva Punjab",
        "RoundGlass Punjab",
        "CLUB_RENAME",
        "Minerva Punjab FC renamed to RoundGlass Punjab FC / Punjab FC",
        country="India",
    ),
    ConfirmedAliasSeed(
        "Club Brugge II",
        "Club NXT",
        "PROVIDER_LABEL",
        "Club Brugge KV reserve/U23 side branded as Club NXT in Challenger Pro League",
        country="Belgium",
        team_category="RESERVE",
    ),
    ConfirmedAliasSeed(
        "Jong AZ",
        "AZ Alkmaar (Youth)",
        "PROVIDER_LABEL",
        "AZ Alkmaar reserve/youth side Jong AZ printed as AZ Alkmaar (Youth) in Eerste Divisie",
        country="Netherlands",
        team_category="RESERVE",
    ),
    ConfirmedAliasSeed(
        "Shabab Al Ordon",
        "Shabab Al Ordun",
        "TRANSLITERATION",
        "Arabic transliteration variant Shabab Al Ordun / Shabab Al Ordon",
        country="Jordan",
    ),
    ConfirmedAliasSeed(
        "Omonia 29is Maiou",
        "ALS Omonia",
        "PROVIDER_LABEL",
        "ALS Omonia 29is Maiou printed as ALS Omonia in Cyprus First Division",
        country="Cyprus",
    ),
    ConfirmedAliasSeed(
        "Juventus U23",
        "Juventus II",
        "PROVIDER_LABEL",
        "Juventus Next Gen / Juventus U23 printed as Juventus II in Serie C",
        country="Italy",
        team_category="U23",
    ),
    ConfirmedAliasSeed(
        "Man Utd Zambia Academy",
        "Muza",
        "ABBREVIATION",
        "Maestro United Zambia Academy (MUZA FC) printed as Muza in Zambia Super League",
        country="Zambia",
        team_category="ACADEMY",
    ),
    ConfirmedAliasSeed(
        "Adana 01 FK",
        "Adana 1954 FK",
        "CLUB_RENAME",
        "Adana 1954 FK renamed to Adana 01 FK in 2024",
        country="Turkey",
    ),
    ConfirmedAliasSeed(
        "İskenderunspor",
        "Yeni Iskenderunspor",
        "PROVIDER_LABEL",
        "İskenderunspor printed as Yeni Iskenderunspor externally",
        country="Turkey",
    ),
    ConfirmedAliasSeed(
        "Hoek",
        "HSV Hoek",
        "PROVIDER_LABEL",
        "HSV Hoek printed as Hoek in catalogue",
        country="Netherlands",
    ),
    ConfirmedAliasSeed(
        "Al Mokawloon Al Arab",
        "El Mokawloon",
        "TRANSLITERATION",
        "Al Mokawloon Al Arab SC (Arab Contractors) transliterated as El Mokawloon",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Al Mokawloon Al Arab",
        "Al Mokawloon",
        "ABBREVIATION",
        "Short form of Al Mokawloon Al Arab SC",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Al Mokawloon Al Arab",
        "Al Moqawloon Al Arab",
        "TRANSLITERATION",
        "Al Mokawloon Al Arab SC transliterated with q",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Al Mokawloon Al Arab",
        "Egypt El Mokawloon",
        "PROVIDER_LABEL",
        "Al Mokawloon Al Arab SC prefixed with country in external listings",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "El Mokawloon",
        "Al Mokawloon Al Arab",
        "TRANSLITERATION",
        "El Mokawloon canonical variant of Al Mokawloon Al Arab SC",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Modern Sport FC",
        "Future FC",
        "CLUB_RENAME",
        "Coca-Cola FC -> Future FC (2021) -> Modern Future FC (2023) -> Modern Sport FC (2024)",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Modern Sport FC",
        "Modern Future FC",
        "CLUB_RENAME",
        "Modern Future FC renamed Modern Sport FC (Jul 2024)",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Modern Sport FC",
        "Modern Sport",
        "ABBREVIATION",
        "Short form of Modern Sport FC",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Future FC",
        "Modern Sport FC",
        "CLUB_RENAME",
        "Future FC renamed Modern Sport FC (Jul 2024)",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Vitesse",
        "Vitesse Arnhem",
        "PROVIDER_LABEL",
        "SBV Vitesse (Arnhem) printed as Vitesse Arnhem",
        country="Netherlands",
    ),
    ConfirmedAliasSeed(
        "Gamba Osaka",
        "G-Osaka",
        "ABBREVIATION",
        "Statarea abbreviation G-Osaka for Gamba Osaka",
        country="Japan",
    ),
    ConfirmedAliasSeed(
        "Mohun Bagan SG",
        "ATK Mohun Bagan",
        "CLUB_RENAME",
        "ATK Mohun Bagan renamed Mohun Bagan Super Giant prior to 2023-24 season",
        country="India",
    ),
    ConfirmedAliasSeed(
        "Mohun Bagan",
        "ATK Mohun Bagan",
        "CLUB_RENAME",
        "ATK Mohun Bagan renamed Mohun Bagan Super Giant prior to 2023-24 season",
        country="India",
    ),
    ConfirmedAliasSeed(
        "Neom SC",
        "Al Suqoor",
        "CLUB_RENAME",
        "Al-Suqoor Club rebranded as NEOM Sports Club in late 2023",
        country="Saudi Arabia",
    ),
    ConfirmedAliasSeed(
        "NEOM",
        "Al Suqoor",
        "CLUB_RENAME",
        "Al-Suqoor Club rebranded as NEOM Sports Club in late 2023",
        country="Saudi-Arabia",
    ),
    ConfirmedAliasSeed(
        "Thanh Hoa",
        "FLC Thanh Hoa",
        "SPONSOR_NAME",
        "Dong A Thanh Hoa formerly sponsored as FLC Thanh Hoa",
        country="Vietnam",
    ),
    ConfirmedAliasSeed(
        "Fard Alborz",
        "Fc Fard",
        "PROVIDER_LABEL",
        "Fard Alborz printed as Fc Fard in Iran Azadegan League",
        country="Iran",
    ),
    ConfirmedAliasSeed(
        "Mes Soongoun",
        "Mes Sungun",
        "TRANSLITERATION",
        "Mes Soongoun / Mes Sungun Persian transliteration",
        country="Iran",
    ),
    ConfirmedAliasSeed(
        "East Bengal FC",
        "Quess East Bengal",
        "SPONSOR_NAME",
        "East Bengal FC formerly sponsored as Quess East Bengal",
        country="India",
    ),
    ConfirmedAliasSeed(
        "East Bengal",
        "Quess East Bengal",
        "SPONSOR_NAME",
        "East Bengal formerly sponsored as Quess East Bengal",
        country="India",
    ),
    ConfirmedAliasSeed(
        "Aarhus",
        "AGF",
        "ABBREVIATION",
        "Aarhus Gymnastikforening abbreviated as AGF",
        country="Denmark",
        same_club_names=("AGF",),
    ),
    ConfirmedAliasSeed(
        "Aarhus",
        "AGF",
        "ABBREVIATION",
        "Aarhus Gymnastikforening abbreviated as AGF in UEFA Europa Conference League",
        country="Denmark",
        competition_name="UEFA Europa Conference League",
        same_club_names=("AGF",),
    ),
    ConfirmedAliasSeed(
        "Inter Club d'Escaldes",
        "Inter Club D Escaldes",
        "PROVIDER_LABEL",
        "Inter Club d'Escaldes printed without apostrophe by BTFStats",
        country="Andorra",
        competition_name="UEFA Europa Conference League",
    ),
    ConfirmedAliasSeed(
        "Inter Club d'Escaldes",
        "Inter Club dEscaldes",
        "PROVIDER_LABEL",
        "Inter Club d'Escaldes printed as dEscaldes by Statarea/SoccerVital",
        country="Andorra",
        competition_name="UEFA Europa Conference League",
    ),
    ConfirmedAliasSeed(
        "Kauno Žalgiris",
        "FK Zalgiris Kaunas",
        "PROVIDER_LABEL",
        "FK Kauno Žalgiris (Soccerway 0p17kQla) printed as FK Zalgiris Kaunas",
        country="Lithuania",
    ),
    ConfirmedAliasSeed(
        "Kauno Žalgiris",
        "FK Zalgiris Kaunas",
        "PROVIDER_LABEL",
        "FK Kauno Žalgiris printed as FK Zalgiris Kaunas in UECL",
        country="Lithuania",
        competition_name="UEFA Europa Conference League",
    ),
    ConfirmedAliasSeed(
        "Kauno Žalgiris",
        "Zalgiris Kaunas",
        "PROVIDER_LABEL",
        "FK Kauno Žalgiris (Soccerway 0p17kQla) printed as Zalgiris Kaunas",
        country="Lithuania",
        competition_name="UEFA Europa Conference League",
    ),
    ConfirmedAliasSeed(
        "FC Iberia 1999",
        "Saburtalo",
        "CLUB_RENAME",
        "FC Saburtalo Tbilisi renamed FC Iberia 1999 in 2024 (Soccerway dhfRkskl)",
        country="Georgia",
    ),
    ConfirmedAliasSeed(
        "FC Iberia 1999",
        "Saburtalo",
        "CLUB_RENAME",
        "FC Saburtalo Tbilisi renamed FC Iberia 1999 in 2024 (UECL)",
        country="Georgia",
        competition_name="UEFA Europa Conference League",
    ),
    ConfirmedAliasSeed(
        "FC Iberia 1999",
        "Saburtalo Tbilisi",
        "CLUB_RENAME",
        "FC Saburtalo Tbilisi renamed FC Iberia 1999 in 2024; external label retained",
        country="Georgia",
        competition_name="UEFA Europa Conference League",
    ),
    ConfirmedAliasSeed(
        "KuPS",
        "Kuopio",
        "ABBREVIATION",
        "Kuopion Palloseura (KuPS) printed as its city name Kuopio",
        country="Finland",
    ),
    ConfirmedAliasSeed(
        "KuPS",
        "Kuopio",
        "ABBREVIATION",
        "Kuopion Palloseura (KuPS) printed as Kuopio in UEFA Europa Conference League",
        country="Finland",
        competition_name="UEFA Europa Conference League",
    ),
    ConfirmedAliasSeed(
        "Ha Noi",
        "Hanoi FC",
        "PROVIDER_LABEL",
        "Hà Nội FC printed as Hanoi FC and Ha Noi in Vietnam V.League 1",
        country="Vietnam",
    ),
    ConfirmedAliasSeed(
        "Isenmulang Kalteng",
        "Adhyaksa",
        "CLUB_RENAME",
        "Adhyaksa FC renamed Isenmulang Kalteng FC in July 2026 (Indonesia Liga 1)",
        country="Indonesia",
    ),
    ConfirmedAliasSeed(
        "Isenmulang Kalteng",
        "Adhyaksa FC",
        "CLUB_RENAME",
        "Adhyaksa FC renamed Isenmulang Kalteng FC in July 2026 (Indonesia Liga 1)",
        country="Indonesia",
    ),
    ConfirmedAliasSeed(
        "Deportivo FATIC",
        "Fatic",
        "ABBREVIATION",
        "Club Deportivo FATIC abbreviated as Fatic in Bolivia Nacional B (Soccerway vwmAy0Zd)",
        country="Bolivia",
    ),
    ConfirmedAliasSeed(
        "Vasco DA Gama",
        "Vasco",
        "ABBREVIATION",
        "CR Vasco da Gama abbreviated as Vasco in Brazil Serie A (Soccerway 2RABlYFn)",
        country="Brazil",
    ),
    ConfirmedAliasSeed(
        "Mohun Bagan SG",
        "Mohun Bagan",
        "ABBREVIATION",
        "Mohun Bagan Super Giant listed as Mohun Bagan in Indian Super League",
        country="India",
    ),
    ConfirmedAliasSeed(
        "Mohun Bagan SG",
        "ATK Mohun Bagan",
        "CLUB_RENAME",
        "ATK Mohun Bagan renamed to Mohun Bagan Super Giant in 2023",
        country="India",
    ),
    ConfirmedAliasSeed(
        "East Bengal",
        "East Bengal FC",
        "PROVIDER_LABEL",
        "East Bengal FC is the full club name of senior East Bengal in Indian Super League",
        country="India",
    ),
)


def register_canonical_team_alias(
    cursor: Cursor[dict[str, Any]],
    *,
    team_id: UUID,
    alias_name: str,
    alias_kind: str,
    confidence: str,
    provenance: str,
    recorded_by: str,
    provider_code: str | None = None,
    country: str | None = None,
    valid_from: date | None = None,
    valid_to: date | None = None,
    evidence: dict[str, Any] | None = None,
    competition_id: UUID | None = None,
    team_category: str | None = None,
    same_club: Iterable[UUID] = (),
) -> UUID:
    """Register or reuse an active alias on the surviving V3 team, for one scope.

    ``same_club`` lists the other catalogue records reviewed as this club;
    ``team_category`` states the team's category when the printed name omits it.
    """
    if alias_kind not in VALID_ALIAS_KINDS:
        raise ValueError(f"invalid alias_kind: {alias_kind}")
    if confidence not in VALID_CONFIDENCES:
        raise ValueError(f"invalid confidence: {confidence}")
    cleaned_alias = alias_name.strip()
    if not cleaned_alias:
        raise ValueError("alias_name must not be empty")
    normalized = normalize_team_name(cleaned_alias)
    if not normalized:
        raise ValueError("alias_name produced an empty normalized name")
    if not provenance.strip():
        raise ValueError("provenance must not be empty")
    if not recorded_by.strip():
        raise ValueError("recorded_by must not be empty")

    merged = cursor.execute(
        "SELECT football.product_team_merge_at(%s, statement_timestamp()) AS team_id",
        (team_id,),
    ).fetchone()
    target_team_id = UUID(str(merged["team_id"])) if merged and merged["team_id"] else team_id

    existing = cursor.execute(
        """SELECT alias_id FROM football.canonical_team_aliases
           WHERE team_id = %s
             AND normalized_name = %s
             AND coalesce(provider_code, '') = coalesce(%s, '')
             AND competition_id IS NOT DISTINCT FROM %s
             AND active""",
        (target_team_id, normalized, provider_code, competition_id),
    ).fetchone()
    if existing:
        return UUID(str(existing["alias_id"]))

    inserted = cursor.execute(
        """INSERT INTO football.canonical_team_aliases (
               team_id, alias_name, normalized_name, alias_kind, provider_code,
               country, confidence, provenance, evidence, valid_from, valid_to, recorded_by,
               competition_id, team_category, same_club_team_ids
           )
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s,
                   %s, %s, %s::uuid[])
           RETURNING alias_id""",
        (
            target_team_id,
            cleaned_alias,
            normalized,
            alias_kind,
            provider_code,
            country,
            confidence,
            provenance.strip(),
            json.dumps(evidence or {}, sort_keys=True),
            valid_from,
            valid_to,
            recorded_by.strip(),
            competition_id,
            team_category,
            sorted({team for team in same_club if team != target_team_id}, key=str),
        ),
    ).fetchone()
    assert inserted is not None
    return UUID(str(inserted["alias_id"]))


def promote_confirmed_team_alias(
    cursor: Cursor[dict[str, Any]],
    *,
    team_id: UUID,
    alias_name: str,
    alias_kind: str,
    provenance: str,
    recorded_by: str,
    provider_code: str | None = None,
    country: str | None = None,
    prediction_id: UUID | None = None,
    fixture_id: UUID | None = None,
) -> UUID:
    """Promote an owner-confirmed identity resolution into a reusable canonical alias."""
    evidence: dict[str, Any] = {}
    if prediction_id is not None:
        evidence["prediction_id"] = str(prediction_id)
    if fixture_id is not None:
        evidence["fixture_id"] = str(fixture_id)
    return register_canonical_team_alias(
        cursor,
        team_id=team_id,
        alias_name=alias_name,
        alias_kind=alias_kind,
        confidence="CONFIRMED",
        provenance=provenance,
        recorded_by=recorded_by,
        provider_code=provider_code,
        country=country,
        evidence=evidence,
    )


def _resolve_competition_root_ids(
    cursor: Cursor[dict[str, Any]], names: Iterable[str]
) -> dict[str, UUID]:
    wanted = sorted({name for name in names if name})
    if not wanted:
        return {}
    rows = cursor.execute(
        """SELECT lower(c.name) AS lowered,
                  football.product_competition_root(c.competition_id) AS competition_id
           FROM football.product_competitions c
           WHERE lower(c.name) = ANY(%s)""",
        ([name.casefold() for name in wanted],),
    ).fetchall()
    resolved: dict[str, UUID] = {}
    for row in rows:
        lowered = row.get("lowered")
        comp_id = row.get("competition_id")
        if lowered and comp_id:
            resolved.setdefault(str(lowered), UUID(str(comp_id)))
    return resolved


def seed_confirmed_canonical_aliases(
    cursor: Cursor[dict[str, Any]], *, recorded_by: str
) -> dict[str, int]:
    """Idempotently register curated aliases when the canonical team matches name and country."""
    registered = 0
    skipped = 0
    comp_ids = _resolve_competition_root_ids(
        cursor,
        (item.competition_name for item in CURATED_CANONICAL_TEAM_ALIASES if item.competition_name),
    )
    for item in CURATED_CANONICAL_TEAM_ALIASES:
        competition_id: UUID | None = None
        if item.competition_name is not None:
            competition_id = comp_ids.get(item.competition_name.casefold())
            if competition_id is None:
                skipped += 1
                continue
        rows = cursor.execute(
            """SELECT DISTINCT football.product_team_merge_at(t.team_id, statement_timestamp())
                               AS canonical_team_id,
                      t.name AS team_name
               FROM football.product_teams t
               WHERE (
                   %s::text IS NULL
                   OR lower(coalesce(t.country, '')) = lower(%s::text)
                   OR EXISTS (
                       SELECT 1 FROM football.product_fixtures f
                       JOIN football.product_competitions c
                         ON c.competition_id = football.product_competition_root(f.competition_id)
                       WHERE (f.home_team_id = t.team_id OR f.away_team_id = t.team_id)
                         AND lower(c.country) = lower(%s::text)
                   )
               )
                 AND (%s::text IS NOT NULL OR t.name = %s)""",
            (item.country, item.country, item.country, item.country, item.canonical_name),
        ).fetchall()
        target_norm = normalize_team_name(item.canonical_name)
        same_club_norms = {normalize_team_name(name) for name in item.same_club_names}
        copies: list[UUID] = []
        same_club_ids: list[UUID] = []
        for row in rows:
            team_name = row.get("team_name")
            cid = UUID(str(row["canonical_team_id"]))
            if team_name is None:
                copies.append(cid)
                continue
            norm = normalize_team_name(str(team_name))
            if norm == target_norm:
                copies.append(cid)
            elif norm in same_club_norms:
                same_club_ids.append(cid)
        copies = list(dict.fromkeys(copies))
        if not copies:
            skipped += 1
            continue
        all_same_club = list(dict.fromkeys([*copies, *same_club_ids]))
        for team_id in copies:
            register_canonical_team_alias(
                cursor,
                team_id=team_id,
                alias_name=item.alias_name,
                alias_kind=item.alias_kind,
                confidence="CONFIRMED",
                provenance=item.provenance,
                recorded_by=recorded_by,
                provider_code=item.provider_code,
                country=item.country,
                valid_from=item.valid_from,
                valid_to=item.valid_to,
                evidence={"seed": "CURATED_CANONICAL_TEAM_ALIASES"},
                competition_id=competition_id,
                team_category=item.team_category,
                same_club=all_same_club,
            )
            registered += 1
    return {"registered": registered, "skipped": skipped}
