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
    # --- Stage 5 / Remediation v3: Soccerway Standings Curated Aliases ---
    ConfirmedAliasSeed(
        "Centro Español",
        "CSR Espanol",
        "ABBREVIATION",
        "Centro Social y Recreativo Español abbreviated as CSR Espanol in Primera C",
        country="Argentina",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Victoriano Arenas",
        "Victoriano A.",
        "ABBREVIATION",
        "Victoriano Arenas abbreviated as Victoriano A. in Primera C",
        country="Argentina",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Juventud Unida",
        "Juventud Unida S. M.",
        "PROVIDER_LABEL",
        "Juventud Unida (San Miguel) printed as Juventud Unida S. M. in Primera C",
        country="Argentina",
        provider_code="soccerway",
        competition_name="Primera C",
    ),
    ConfirmedAliasSeed(
        "Defensores de Cambaceres",
        "Def. de Cambaceres",
        "ABBREVIATION",
        "Defensores de Cambaceres abbreviated as Def. de Cambaceres in Primera C",
        country="Argentina",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "JJ Urquiza",
        "Justo Jose de Urquiza",
        "PROVIDER_LABEL",
        "Asociación Social y Deportiva Justo José de Urquiza full name in Primera C",
        country="Argentina",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Argentino Rosario",
        "Argentino de Rosario",
        "PROVIDER_LABEL",
        "Argentino de Rosario variant of Argentino Rosario in Primera C",
        country="Argentina",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Atletico Atlas",
        "Atlas",
        "ABBREVIATION",
        "Club Atlético Atlas abbreviated as Atlas in Primera C",
        country="Argentina",
        provider_code="soccerway",
        competition_name="Primera C",
    ),
    ConfirmedAliasSeed(
        "Atlético Tucumán Res.",
        "Atl. Tucuman 2",
        "PROVIDER_LABEL",
        "Atlético Tucumán reserve squad in Argentina Reserve League",
        country="Argentina",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Unión Santa Fe Res.",
        "Union de Santa Fe 2",
        "PROVIDER_LABEL",
        "Unión de Santa Fe reserve squad in Argentina Reserve League",
        country="Argentina",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Argentinos Juniors Res.",
        "Argentinos Jrs 2",
        "PROVIDER_LABEL",
        "Argentinos Juniors reserve squad in Argentina Reserve League",
        country="Argentina",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Gimnasia La Plata Res.",
        "Gimnasia L.P. 2",
        "PROVIDER_LABEL",
        "Gimnasia y Esgrima La Plata reserve squad in Argentina Reserve League",
        country="Argentina",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Sarmiento Res.",
        "Sarmiento Junin 2",
        "PROVIDER_LABEL",
        "Sarmiento de Junín reserve squad in Argentina Reserve League",
        country="Argentina",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Belgrano Córdoba Res.",
        "Belgrano 2",
        "PROVIDER_LABEL",
        "Belgrano de Córdoba reserve squad in Argentina Reserve League",
        country="Argentina",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Central Córdoba SdE Res.",
        "Central Cordoba 2",
        "PROVIDER_LABEL",
        "Central Córdoba SdE reserve squad in Argentina Reserve League",
        country="Argentina",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Wilstermann Cooperativa",
        "Wils. Cooperativas",
        "ABBREVIATION",
        "Wilstermann Cooperativas abbreviated as Wils. Cooperativas in Nacional B",
        country="Bolivia",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Municipal Tiquipaya",
        "Tiquipaya",
        "ABBREVIATION",
        "Municipal Tiquipaya abbreviated as Tiquipaya in Bolivia Nacional B",
        country="Bolivia",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Club Universitario",
        "U. Sucre",
        "ABBREVIATION",
        "Universitario de Sucre abbreviated as U. Sucre in Bolivia Nacional B",
        country="Bolivia",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Universitario Tarija",
        "Universitario de Tarija",
        "PROVIDER_LABEL",
        "Universitario de Tarija printed with 'de' in Bolivia Nacional B",
        country="Bolivia",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Ciudad Nueva Santa Cruz",
        "Ciudad Nueva SC",
        "ABBREVIATION",
        "Ciudad Nueva Santa Cruz abbreviated as Ciudad Nueva SC in Bolivia Nacional B",
        country="Bolivia",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Primero Mayo",
        "1 de Mayo",
        "PROVIDER_LABEL",
        "1 de Mayo / Primero Mayo in Bolivia Nacional B",
        country="Bolivia",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "São Cristóvão RJ",
        "Sao Cristovao",
        "ABBREVIATION",
        "São Cristóvão RJ printed without state suffix in Carioca B1",
        country="Brazil",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Audax Rio",
        "Audax RJ",
        "ABBREVIATION",
        "Audax Rio de Janeiro printed as Audax RJ in Carioca B1",
        country="Brazil",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Juventus U20",
        "CA Juventus U20",
        "PROVIDER_LABEL",
        "CA Juventus U20 printed with club prefix in Paulista U20",
        country="Brazil",
        provider_code="soccerway",
        team_category="youth",
    ),
    ConfirmedAliasSeed(
        "Desportivo Brasil U20",
        "Desportivo U20",
        "ABBREVIATION",
        "Desportivo Brasil U20 abbreviated as Desportivo U20 in Paulista U20",
        country="Brazil",
        provider_code="soccerway",
        team_category="youth",
    ),
    ConfirmedAliasSeed(
        "XV de Piracicaba U20",
        "Piracicaba U20",
        "ABBREVIATION",
        "XV de Piracicaba U20 abbreviated as Piracicaba U20 in Paulista U20",
        country="Brazil",
        provider_code="soccerway",
        team_category="youth",
    ),
    ConfirmedAliasSeed(
        "Bandeirante U20",
        "CA Bandeirante U20",
        "PROVIDER_LABEL",
        "CA Bandeirante U20 printed with club prefix in Paulista U20",
        country="Brazil",
        provider_code="soccerway",
        team_category="youth",
    ),
    ConfirmedAliasSeed(
        "Tanabi SP U20",
        "Tanabi U20",
        "ABBREVIATION",
        "Tanabi SP U20 printed without state suffix in Paulista U20",
        country="Brazil",
        provider_code="soccerway",
        team_category="youth",
    ),
    ConfirmedAliasSeed(
        "Boca Juniors de Cali",
        "Boca Juniors",
        "ABBREVIATION",
        "Boca Juniors de Cali abbreviated as Boca Juniors in Copa Colombia",
        country="Colombia",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Independiente Valle del Cauca",
        "Ind. Valle del Cauca",
        "ABBREVIATION",
        "Independiente Valle del Cauca abbreviated in Copa Colombia",
        country="Colombia",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Depor FC",
        "Atletico F.C.",
        "CLUB_RENAME",
        "Depor FC renamed Atlético FC (Cali) in Colombia",
        country="Colombia",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Municipal Liberia",
        "Liberia",
        "ABBREVIATION",
        "Municipal Liberia abbreviated as Liberia in Costa Rica Primera División",
        country="Costa Rica",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "B 93 W",
        "B93 W",
        "PROVIDER_LABEL",
        "B.93 Women printed without space as B93 W in Denmark B-Liga Women",
        country="Denmark",
        provider_code="soccerway",
        team_category="women",
    ),
    ConfirmedAliasSeed(
        "Darmstadt 98 II",
        "Darmstadt U21",
        "PROVIDER_LABEL",
        "SV Darmstadt 98 II / U21 reserve side in Oberliga Hessen",
        country="Germany",
        provider_code="soccerway",
        competition_name="Oberliga - Hessen",
    ),
    ConfirmedAliasSeed(
        "Côte d'Ivoire U17",
        "Ivory Coast U17",
        "TRANSLITERATION",
        "Côte d'Ivoire U17 printed as Ivory Coast U17 in World Cup U17",
        country="World",
        provider_code="soccerway",
        team_category="youth",
    ),
    ConfirmedAliasSeed(
        "Sandnes ULF",
        "Sandnes",
        "ABBREVIATION",
        "Sandnes Ulf abbreviated as Sandnes in Norway 1. Division",
        country="Norway",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Deportivo Llacuabamba",
        "Llacuabamba",
        "ABBREVIATION",
        "Deportivo Llacuabamba abbreviated as Llacuabamba in Peru Liga 2",
        country="Peru",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Molinos El Pirata",
        "Pirata",
        "ABBREVIATION",
        "Molinos El Pirata abbreviated as Pirata in Peru Liga 2",
        country="Peru",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Academia Cantolao",
        "AD Cantolao",
        "ABBREVIATION",
        "Academia Deportiva Cantolao printed as AD Cantolao in Peru Liga 2",
        country="Peru",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Bentín Tacna Heroica",
        "Tacna Heroica",
        "ABBREVIATION",
        "Bentín Tacna Heroica abbreviated as Tacna Heroica in Peru Liga 2",
        country="Peru",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Znicz Pruszków",
        "Pruszkow",
        "ABBREVIATION",
        "Znicz Pruszków abbreviated as Pruszkow in Poland Division 2",
        country="Poland",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Świt Skolwin",
        "Swit Szczecin",
        "CLUB_RENAME",
        "Świt Skolwin (Szczecin) printed as Swit Szczecin in Poland Division 2",
        country="Poland",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Resovia Rzeszów",
        "R. Rzeszow",
        "ABBREVIATION",
        "Resovia Rzeszów abbreviated as R. Rzeszow in Poland Division 2",
        country="Poland",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Olimpia Zambrów",
        "Zambrow",
        "ABBREVIATION",
        "Olimpia Zambrów abbreviated as Zambrow in Poland III Liga Group 1",
        country="Poland",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Wisła Kraków II",
        "Wisla II",
        "ABBREVIATION",
        "Wisła Kraków II abbreviated as Wisla II in Poland III Liga Group 4",
        country="Poland",
        provider_code="soccerway",
        competition_name="III Liga - Group 4",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Pogoń-Sokół Lubaczów",
        "Lubaczow",
        "ABBREVIATION",
        "Pogoń-Sokół Lubaczów abbreviated as Lubaczow in Poland III Liga Group 4",
        country="Poland",
        provider_code="soccerway",
    ),
    ConfirmedAliasSeed(
        "Heart of Midlothian B",
        "Hearts B",
        "ABBREVIATION",
        "Heart of Midlothian B abbreviated as Hearts B in Scotland Challenge Cup",
        country="Scotland",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Dukla Banská Bystrica W",
        "B. Bystrica W",
        "ABBREVIATION",
        "Dukla Banská Bystrica W abbreviated as B. Bystrica W in Slovakia I Liga Women",
        country="Slovakia",
        provider_code="soccerway",
        team_category="women",
    ),
    ConfirmedAliasSeed(
        "Servette II",
        "Servette U21",
        "PROVIDER_LABEL",
        "Servette FC II / U21 reserve side in Switzerland 1. Liga Classic Group 1",
        country="Switzerland",
        provider_code="soccerway",
        competition_name="1. Liga Classic - Group 1",
    ),
    ConfirmedAliasSeed(
        "Oleksandria II",
        "Oleksandriya 2",
        "TRANSLITERATION",
        "Oleksandria II transliterated as Oleksandriya 2 in Ukraine Druha Liga",
        country="Ukraine",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Polissya II",
        "Zhytomyr 2",
        "ABBREVIATION",
        "Polissya Zhytomyr II printed as Zhytomyr 2 in Ukraine Persha Liga",
        country="Ukraine",
        provider_code="soccerway",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "K. Beerschot V.A. Reserve U21",
        "Beerschot VA U21",
        "ABBREVIATION",
        "K. Beerschot V.A. Reserve U21 printed as Beerschot VA U21 in Belgium Pro League U21",
        country="Belgium",
        provider_code="soccerway",
        team_category="youth",
    ),
    ConfirmedAliasSeed(
        "Deportivo de La Coruña",
        "Deportivo de A Coruña",
        "MULTILINGUAL",
        "RC Deportivo de La Coruña Galician/English spelling Deportivo de A Coruña",
        country="Spain",
    ),
    ConfirmedAliasSeed(
        "Gimnasia LP",
        "Gimnasia La Plata",
        "ABBREVIATION",
        "Club de Gimnasia y Esgrima La Plata",
        country="Argentina",
    ),
    ConfirmedAliasSeed(
        "Gimnasia LP",
        "Club de Gimnasia y Esgrima La Plata",
        "HISTORICAL_NAME",
        "Full official name of Gimnasia La Plata",
        country="Argentina",
    ),
    ConfirmedAliasSeed(
        "Hapoel Beer Sheva",
        "Hapoel Be'er Sheva",
        "TRANSLITERATION",
        "Hapoel Be'er Sheva F.C. apostrophe transliteration",
        country="Israel",
    ),
    ConfirmedAliasSeed(
        "FK Neftchi",
        "Neftçi",
        "MULTILINGUAL",
        "Neftçi PFK Baku Azerbaijani spelling",
        country="Azerbaijan",
    ),
    ConfirmedAliasSeed(
        "Central Cordoba de Santiago",
        "Central Córdoba SdE",
        "ABBREVIATION",
        "CA Central Córdoba de Santiago del Estero",
        country="Argentina",
    ),
    ConfirmedAliasSeed(
        "Vasteras SK FK",
        "Västerås",
        "ABBREVIATION",
        "Västerås SK Fotboll short club name",
        country="Sweden",
    ),
    ConfirmedAliasSeed(
        "Puskas Academy",
        "Puskás",
        "ABBREVIATION",
        "Puskás Akadémia FC Hungarian NB I",
        country="Hungary",
    ),
    ConfirmedAliasSeed(
        "Puskas Academy",
        "Puskás Akadémia FC",
        "MULTILINGUAL",
        "Puskás Akadémia FC official Hungarian name",
        country="Hungary",
    ),
    ConfirmedAliasSeed(
        "Kairat Almaty",
        "Kairat",
        "ABBREVIATION",
        "FK Kairat Almaty",
        country="Kazakhstan",
    ),
    ConfirmedAliasSeed(
        "Benfica B",
        "Benfica II",
        "PROVIDER_LABEL",
        "SL Benfica B / II reserve team in Liga Portugal 2",
        country="Portugal",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Sporting CP B",
        "Sporting CP II",
        "PROVIDER_LABEL",
        "Sporting CP B / II reserve team",
        country="Portugal",
        team_category="reserve",
    ),
    ConfirmedAliasSeed(
        "Olimpija Ljubljana",
        "Olimpija",
        "ABBREVIATION",
        "NK Olimpija Ljubljana",
        country="Slovenia",
    ),
    ConfirmedAliasSeed(
        "JEF United Chiba",
        "JEF United",
        "ABBREVIATION",
        "JEF United Ichihara Chiba",
        country="Japan",
    ),
    ConfirmedAliasSeed(
        "Modern Sport FC",
        "Modern",
        "ABBREVIATION",
        "Modern Sport FC (formerly Modern Future FC / Future FC) in Egypt",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Modern Sport FC",
        "Modern Future FC",
        "HISTORICAL_NAME",
        "Modern Sport FC 2023-2024 name Modern Future FC",
        country="Egypt",
    ),
    ConfirmedAliasSeed(
        "Panetolikos",
        "Panaitolikos",
        "TRANSLITERATION",
        "Panetolikos G.F.S. Agrinio Greek transliteration (ai/e)",
        country="Greece",
    ),
    ConfirmedAliasSeed(
        "Lyon W",
        "OL Lyonnes",
        "CLUB_RENAME",
        "Olympique Lyonnais Féminin officially rebranded to OL Lyonnes in May 2025",
        country="France",
        team_category="women",
    ),
    ConfirmedAliasSeed(
        "NJ/NY Gotham FC",
        "Gotham FC",
        "ABBREVIATION",
        "NJ/NY Gotham FC short name in NWSL",
        country="USA",
        team_category="women",
    ),
    ConfirmedAliasSeed(
        "Deportivo La Coruna",
        "Deportivo de A Coruña",
        "MULTILINGUAL",
        "Galician/Spanish variant of RC Deportivo de La Coruña",
        country="Spain",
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
    alias_id = UUID(str(inserted["alias_id"]))
    from football.product.standings_snapshots import invalidate_standings_after_identity_change

    invalidate_standings_after_identity_change(
        cursor.connection,
        team_ids=(target_team_id,),
        competition_ids=(competition_id,) if competition_id is not None else (),
    )
    return alias_id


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
