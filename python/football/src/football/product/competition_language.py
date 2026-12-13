"""Read competition names across the languages used in a competition's own country.

``Regionalliga Nord`` and ``Regional League North`` describe one German competition.
Words are read only in the languages of the competition's country (and English), so
``Est`` is east in France and Romania and nothing in Estonia. A translated agreement
is never an identity decision: it proposes a competition that fixtures and clubs must
then corroborate (``docs/competition-rules.md``).
"""

from __future__ import annotations

import re
from functools import lru_cache

from football.product.competition_identity import (
    CompetitionNameKey,
    competition_name_variants,
    names_agree,
)

# Countries (route segments, ``country_slug``) and the languages their football uses.
_COUNTRY_LANGUAGES = {
    "de": "germany austria switzerland liechtenstein",
    "fr": "france belgium switzerland luxembourg algeria tunisia morocco senegal mali "
    "ivory-coast cameroon burkina-faso benin togo niger gabon guinea dr-congo congo "
    "madagascar mauritania rwanda burundi haiti chad djibouti",
    "es": "spain argentina bolivia chile colombia costa-rica cuba dominican-republic ecuador "
    "el-salvador guatemala honduras mexico nicaragua panama paraguay peru uruguay venezuela",
    "pt": "portugal brazil angola mozambique cape-verde guinea-bissau",
    "it": "italy san-marino switzerland",
    "nl": "netherlands belgium suriname aruba curacao",
    "tr": "turkey northern-cyprus",
    "ar": "algeria bahrain egypt iraq jordan kuwait lebanon libya mauritania morocco oman "
    "palestine qatar saudi-arabia sudan syria tunisia united-arab-emirates yemen",
    "sv": "sweden finland",
    "no": "norway",
    "da": "denmark faroe-islands",
    "fi": "finland",
    "sw": "kenya tanzania uganda",
    "pl": "poland",
    "cs": "czech-republic slovakia",
    "sh": "croatia serbia bosnia-and-herzegovina montenegro slovenia north-macedonia",
    "ro": "romania moldova",
    "hu": "hungary",
    "ru": "russia belarus ukraine kazakhstan kyrgyzstan",
}

# Football meaning of each word. A meaning of several words expands a compound name.
_WORDS = {
    "en": {
        "north": "north northern",
        "south": "south southern",
        "east": "east eastern",
        "west": "west western",
        "northeast": "northeast northeastern",
        "northwest": "northwest northwestern",
        "southeast": "southeast southeastern",
        "southwest": "southwest southwestern",
        "central": "central centre center middle",
        "national": "national",
        "regional": "regional",
        "division": "division",
        "championship": "championship",
        "1": "i",
        "2": "ii",
        "3": "iii",
        "4": "iv",
    },
    "de": {
        "north": "nord",
        "south": "sud",
        "east": "ost",
        "west": "west",
        "northeast": "nordost",
        "northwest": "nordwest",
        "southeast": "sudost",
        "southwest": "sudwest",
        "central": "mitte",
        "bavaria": "bayern",
        "regional league": "regionalliga",
        "cup": "pokal",
        "championship": "meisterschaft",
        "1": "erste",
        "2": "zweite",
        "3": "dritte",
    },
    "fr": {
        "north": "nord",
        "south": "sud",
        "east": "est",
        "west": "ouest",
        "northeast": "nordest",
        "northwest": "nordouest",
        "southeast": "sudest",
        "southwest": "sudouest",
        "central": "centre",
        "league": "ligue",
        "cup": "coupe",
        "national": "nationale",
        "regional": "regionale",
        "championship": "championnat",
        "1": "premiere",
        "2": "deuxieme seconde",
        "3": "troisieme",
    },
    "es": {
        "north": "norte",
        "south": "sur",
        "east": "este",
        "west": "oeste",
        "northeast": "noreste nordeste",
        "northwest": "noroeste",
        "southeast": "sureste sudeste",
        "southwest": "suroeste sudoeste",
        "central": "centro",
        "league": "liga",
        "cup": "copa",
        "national": "nacional",
        "federation": "federacion",
        "professional": "profesional",
        "championship": "campeonato",
        "1": "primera",
        "2": "segunda",
        "3": "tercera",
    },
    "pt": {
        "north": "norte",
        "south": "sul",
        "east": "este leste",
        "west": "oeste",
        "northeast": "nordeste",
        "northwest": "noroeste",
        "southeast": "sudeste",
        "southwest": "sudoeste",
        "central": "centro",
        "league": "liga",
        "cup": "taca copa",
        "national": "nacional",
        "championship": "campeonato",
        "division": "divisao",
        "1": "primeira",
        "2": "segunda",
        "3": "terceira",
    },
    "it": {
        "north": "nord",
        "south": "sud",
        "east": "est",
        "west": "ovest",
        "northeast": "nordest",
        "northwest": "nordovest",
        "central": "centro",
        "league": "lega",
        "cup": "coppa",
        "national": "nazionale",
        "regional": "regionale",
        "division": "divisione",
        "championship": "campionato",
        "1": "prima",
        "2": "seconda",
        "3": "terza",
    },
    "nl": {
        "north": "noord",
        "south": "zuid",
        "east": "oost",
        "west": "west",
        "cup": "beker",
        "national": "nationale",
        "division": "divisie",
        "1": "eerste",
        "2": "tweede",
        "3": "derde",
    },
    "tr": {
        "north": "kuzey",
        "south": "guney",
        "east": "dogu",
        "west": "bati",
        "league": "lig ligi",
        "cup": "kupa kupasi",
        "1": "birinci",
        "2": "ikinci",
        "3": "ucuncu",
    },
    "ar": {
        "north": "shamal",
        "south": "janoub janub",
        "east": "sharq",
        "west": "gharb",
        "league": "dawri",
        "cup": "kass kas",
    },
    "sv": {
        "north": "norra",
        "south": "sodra",
        "east": "ostra",
        "west": "vastra",
        "central": "mellersta",
        "cup": "cupen",
        "1": "forsta",
        "2": "andra",
        "3": "tredje",
    },
    "no": {
        "north": "nord",
        "south": "sor",
        "east": "ost",
        "west": "vest",
        "division": "divisjon",
        "cup": "cupen",
        "1": "forste",
        "2": "andre",
        "3": "tredje",
    },
    "da": {
        "north": "nord",
        "south": "syd",
        "east": "ost",
        "west": "vest",
        "cup": "pokalen pokal",
        "1": "forste",
        "2": "anden",
        "3": "tredje",
    },
    "fi": {
        "north": "pohjoinen",
        "south": "etela",
        "east": "ita",
        "west": "lansi",
        "league": "liiga",
    },
    "sw": {
        "north": "kaskazini",
        "south": "kusini",
        "east": "mashariki",
        "west": "magharibi",
        "league": "ligi",
        "premier": "kuu",
        "cup": "kombe",
        "division": "daraja",
        "1": "kwanza",
        "2": "pili",
    },
    "pl": {
        "north": "polnoc",
        "south": "poludnie",
        "east": "wschod",
        "west": "zachod",
        "cup": "puchar",
        "1": "pierwsza",
        "2": "druga",
        "3": "trzecia",
    },
    "cs": {
        "north": "sever",
        "south": "jih juh",
        "east": "vychod",
        "west": "zapad",
        "cup": "pohar",
        "1": "prvni prva",
        "2": "druha",
        "3": "treti tretia",
    },
    "sh": {
        "north": "sjever sever",
        "south": "jug",
        "east": "istok",
        "west": "zapad",
        "central": "centar",
        "cup": "kup pokal",
        "1": "prva",
        "2": "druga",
        "3": "treca tretja",
    },
    "ro": {
        "north": "nord",
        "south": "sud",
        "east": "est",
        "west": "vest",
        "cup": "cupa",
        "division": "divizia",
    },
    "hu": {"north": "eszak", "south": "del", "east": "kelet", "west": "nyugat", "cup": "kupa"},
    "ru": {
        "north": "sever",
        "south": "yug",
        "east": "vostok",
        "west": "zapad",
        "central": "centr tsentr",
        "cup": "kubok",
        "1": "pervaya",
        "2": "vtoraya",
    },
}
# The same letter spelled out: "Soedra", "Sued".
_SPELLED_OUT = re.compile(r"(?<=[a-z])([aou])e")
_ARTICLES = frozenset({"la", "le", "les", "los", "das", "der", "die"})
_CUP_MEANINGS = frozenset({"cup", "trophy", "supercup"})
# Two words one language writes together and another apart ("North East").
_JOINED = {(north, side): north + side for north in ("north", "south") for side in ("east", "west")}


def competition_languages(country: str) -> tuple[str, ...]:
    """Languages of a country given as a route segment; English is always read."""
    return (
        "en",
        *(code for code, names in _COUNTRY_LANGUAGES.items() if country in names.split()),
    )


@lru_cache(maxsize=512)
def _vocabulary(country: str) -> dict[str, tuple[str, ...]]:
    """Word to meaning for a country; a word its languages read differently is left out."""
    found: dict[str, set[tuple[str, ...]]] = {}
    for language in competition_languages(country):
        for meaning, spellings in _WORDS[language].items():
            for word in spellings.split():
                found.setdefault(word, set()).add(tuple(meaning.split()))
    return {word: next(iter(meanings)) for word, meanings in found.items() if len(meanings) == 1}


def _translated(key: CompetitionNameKey, country: str) -> CompetitionNameKey:
    vocabulary = _vocabulary(country)
    words: set[str] = set()
    for word in key.words:
        words.update(
            vocabulary.get(word) or vocabulary.get(_SPELLED_OUT.sub(r"\1", word)) or (word,)
        )
    for pair, joined in _JOINED.items():
        if words.issuperset(pair):
            words = (words - set(pair)) | {joined}
    return CompetitionNameKey(
        frozenset(words - _ARTICLES) or frozenset(words), key.markers, key.confederation
    )


@lru_cache(maxsize=32768)
def translated_variants(name: str, country: str) -> frozenset[CompetitionNameKey]:
    """Every reading of a competition name with its words in one common vocabulary."""
    return frozenset(_translated(key, country) for key in competition_name_variants(name, country))


def translated_names_agree(left: str, right: str, country: str) -> bool:
    """Whether two names say the same thing once read in the country's languages.

    Proposes only. Women's and youth markers, confederations and tiers must agree,
    and a cup never agrees with a league.
    """
    return any(
        names_agree(a, b) and bool(a.words & _CUP_MEANINGS) == bool(b.words & _CUP_MEANINGS)
        for a in translated_variants(left, country)
        for b in translated_variants(right, country)
    )
