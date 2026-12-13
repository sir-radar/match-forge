"""Deterministic reading of the team and competition text an external source prints.

These helpers only describe source text. They never decide identity on their own:
the contextual matching policy combines them with the date and the fixture
catalogue, and requires exactly one fixture to survive.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Literal

from football.identity.names import fold, normalize_team_name
from football.product.competition_geography import country_name
from football.product.competition_identity import WOMEN_WORDS as _WOMEN
from football.product.competition_identity import (
    competition_markers,
    competition_name_key,
    extract_confederation,
)

NameRule = Literal["EXACT", "VARIANT"]
CompetitionRelation = Literal["MATCH", "COMPATIBLE", "UNKNOWN", "CONFLICT"]

# Complete names only, scoped to the senior Concacaf Nations League by the caller.
_CONCACAF_TEAM_NAMES = {
    "french guyana": "french guiana",
    "saint vincent": "saint vincent and the grenadines",
    "st vincent grenadines": "saint vincent and the grenadines",
    "st vincent and the grenadines": "saint vincent and the grenadines",
    "saint vincent grenadines": "saint vincent and the grenadines",
}
_SEASON_SUFFIX = re.compile(r"\b((?:19|20)\d{2})(?:\s*[/–-]\s*((?:19|20)\d{2}|\d{2}))?\s*$")
_ELIDED_APOSTROPHE = re.compile(r"(?i)(?<![a-z0-9])([a-z])['\u2019]([a-z]{2,})")


# Club-form words that do not distinguish one club from another.
_AFFIXES = frozenset(
    {"fc", "cf", "afc", "sc", "club", "fk", "sk", "ac", "as", "cd", "ud", "sv", "if", "bk"}
    | {"nk", "ks", "sd", "ca", "cfc", "kv", "kfc", "calcio"}
    | {"ik", "ff", "il", "aif", "tc", "sl", "us", "ss", "jk", "hnk", "hsk", "ofk", "pfc"}
    | {"fbc", "vfb", "vfl", "ssv", "bsc", "scu"}
    | {"bfc", "kaa", "rfc", "rsc", "krc", "kvc", "tsv", "fsv", "spvgg", "tus", "vfr", "sg", "usv"}
)
_RESERVE = frozenset({"ii", "reserve", "reserves", "res", "jong", "promesas", "jeugd"})
_RESERVE_PHRASES = frozenset({"dep fabril", "deportivo fabril", "sevilla atletico"})
_TOKEN_VARIANTS = {
    "utd": "united",
    "st": "saint",
    "dynamo": "dinamo",
    "paphos": "pafos",
    "turkiye": "turkey",
    "czechia": "czech",
    # English exonyms of club cities, mapped to the local spelling after folding.
    "munich": "munchen",
    "vienna": "wien",
    "prague": "praha",
    "cologne": "koln",
    "lisbon": "lisboa",
    "belgrade": "beograd",
    "bucharest": "bucuresti",
    "kiev": "kyiv",
    "moscow": "moskva",
    "warsaw": "warszawa",
}
# German and Scandinavian vowels are printed as "ae", "oe", "ue" and "aa" by some
# sources and as single letters by others; names compare on the single-letter form.
_DIGRAPHS = re.compile(r"(?<=[a-z])([aou])e|(a)a")
# A short club number ("Schalke 04", "SV 07 Elversberg") is part of a club's full name
# that sources freely omit. Founding years stay: they separate retained records.
_CLUB_NUMBER = re.compile(r"0[0-9]")
# Different spellings of the same national side or club seen on supported sources.
_PHRASE_VARIANTS = {
    "czech republic": "czech",
    "fyr macedonia": "north macedonia",
    "macedonia": "north macedonia",
    "korea republic": "south korea",
    "united states": "usa",
    "cote d ivoire": "ivory coast",
    "bosnia and herzegovina": "bosnia",
}


@dataclass(frozen=True, slots=True)
class NameForm:
    """Distinguishing words of a team name, keeping source abbreviations visible."""

    core: tuple[tuple[str, bool], ...]
    markers: frozenset[str]
    canonical: str

    @property
    def words(self) -> tuple[str, ...]:
        return tuple(word for word, _ in self.core)


@lru_cache(maxsize=65536)
def name_form(text: str) -> NameForm:
    cleaned = _ELIDED_APOSTROPHE.sub(r"\1\2", text)
    tokens = [
        # A dotted number such as "1." is an ordinal, not an abbreviation.
        (_single_vowels(match[1]), bool(match[2]) and not match[1].isdigit())
        for match in re.finditer(r"([a-z0-9]+)(\.*)", fold(cleaned).replace("&", " and "))
    ]
    if any(not word.isdigit() for word, _ in tokens):
        tokens = [token for token in tokens if not _CLUB_NUMBER.fullmatch(token[0])]
    markers: set[str] = set()
    core: list[tuple[str, bool]] = []
    index = 0
    while index < len(tokens):
        word, abbreviated = tokens[index]
        following = tokens[index + 1][0] if index + 1 < len(tokens) else ""
        if word in {"under", "u"} and following.isdigit():
            markers.add("U" + following)
            index += 1
        elif not abbreviated and (marker := _marker(word, index, len(tokens))):
            markers.add(marker)
        elif not (abbreviated or len(tokens) == 1) and _affix(word, index):
            pass
        else:
            core.append((_TOKEN_VARIANTS.get(word, word), abbreviated))
        index += 1
    if " ".join(word for word, _ in core) in _RESERVE_PHRASES:
        markers.add("RESERVE")
    return NameForm(_phrase_variant(tuple(core)), frozenset(markers), normalize_team_name(text))


def _single_vowels(word: str) -> str:
    return _DIGRAPHS.sub(lambda vowel: vowel[1] or vowel[2], word)


def _marker(word: str, index: int, length: int) -> str:
    if word in _WOMEN:
        return "WOMEN"
    if re.fullmatch(r"u(1[5-9]|2[0-3])", word):
        return "U" + word[1:]
    if word == "academy":
        return "ACADEMY"
    # A trailing "B" or "2" names a second team ("KV Mechelen 2" is "Mechelen II").
    if word in _RESERVE or (word in {"b", "2"} and 0 < index == length - 1):
        return "RESERVE"
    return ""


def _affix(word: str, index: int) -> bool:
    return word in _AFFIXES or (word == "1" and index == 0)


def _phrase_variant(core: tuple[tuple[str, bool], ...]) -> tuple[tuple[str, bool], ...]:
    if any(abbreviated for _, abbreviated in core):
        return core
    if len(core) >= 3 and core[0] == ("red", False) and core[1] == ("bull", False):
        core = (("rb", False), *core[2:])
    replacement = _PHRASE_VARIANTS.get(" ".join(word for word, _ in core))
    return tuple((word, False) for word in replacement.split()) if replacement else core


@lru_cache(maxsize=65536)
def scoped_name_form(text: str, concacaf: bool) -> NameForm:
    form = name_form(text)
    if not concacaf:
        return form
    alias = _CONCACAF_TEAM_NAMES.get(" ".join(form.words))
    return replace(name_form(alias), markers=form.markers) if alias else form


def competition_season(text: str) -> tuple[str, tuple[int, int] | None]:
    """Read a trailing edition such as 2026/27 without changing the competition ID."""
    match = _SEASON_SUFFIX.search(text)
    if not match:
        return text, None
    start = int(match[1])
    end = int(match[2]) if match[2] else start
    if end < 100:
        end += start // 100 * 100
    if end < start:
        return text, None
    return text[: match.start()].rstrip(" -–"), (start, end)


_DEFINITE_ARTICLES = frozenset({"al", "el"})


def _markers_compatible(left: frozenset[str], right: frozenset[str]) -> bool:
    if left == right:
        return True
    # Reserve sides (e.g. "Jong PSV", "PSV II") sometimes carry a redundant U21/U23 label.
    if "RESERVE" in left and "RESERVE" in right:
        return (left - {"U21", "U23"}) == (right - {"U21", "U23"})
    return False


def _strip_leading_article(
    core: tuple[tuple[str, bool], ...],
) -> tuple[tuple[str, bool], ...]:
    if len(core) >= 2 and not core[0][1] and core[0][0] in _DEFINITE_ARTICLES:
        return core[1:]
    return core


def match_name(source: NameForm, team: NameForm) -> NameRule | None:
    """EXACT for equal names; VARIANT for abbreviations or omitted trailing words.

    Women's, youth and reserve markers must agree, so a first team never
    matches its youth or women's side.
    """
    if not _markers_compatible(source.markers, team.markers) or not source.core or not team.core:
        return None
    if source.words == team.words or source.canonical == team.canonical:
        return "EXACT"
    if _aligned(source.core, team.core) or _aligned(team.core, source.core):
        return "VARIANT"
    stripped_source = _strip_leading_article(source.core)
    stripped_team = _strip_leading_article(team.core)
    if (stripped_source != source.core or stripped_team != team.core) and (
        stripped_source == stripped_team
        or _aligned(stripped_source, stripped_team)
        or _aligned(stripped_team, stripped_source)
    ):
        return "VARIANT"
    return None


def _aligned(short: tuple[tuple[str, bool], ...], long: tuple[tuple[str, bool], ...]) -> bool:
    """Every short word matches a long word in order, and the first words correspond."""
    if len(short) > len(long):
        return False
    position = 0
    for index, (word, abbreviated) in enumerate(short):
        while position < len(long) and not _word_matches(word, abbreviated, long[position][0]):
            if index == 0:
                return False
            position += 1
        if position == len(long):
            return False
        position += 1
    return True


def _word_matches(word: str, abbreviated: bool, other: str) -> bool:
    return word == other or (abbreviated and other.startswith(word))


# Three-letter codes printed by supported sources (ISO 3166 alpha-3 and FIFA style).
_COUNTRY_CODES = {
    "AGO": "angola", "ARE": "united arab emirates", "ARG": "argentina", "ARM": "armenia",
    "AUT": "austria", "BEL": "belgium", "BGD": "bangladesh", "BGR": "bulgaria",
    "BHR": "bahrain", "BIH": "bosnia", "BOL": "bolivia", "BRA": "brazil", "BUL": "bulgaria",
    "CAN": "canada", "CHL": "chile", "CHN": "china", "COL": "colombia", "CRI": "costa rica",
    "CYP": "cyprus", "CZE": "czech", "DEN": "denmark", "DEU": "germany", "DNK": "denmark",
    "DZA": "algeria", "ECU": "ecuador", "EGY": "egypt", "ENG": "england", "ESP": "spain",
    "EST": "estonia", "FIN": "finland", "FRA": "france", "GER": "germany", "GRC": "greece",
    "GRE": "greece", "HOL": "netherlands", "HRV": "croatia", "IDN": "indonesia",
    "IRE": "ireland", "IRL": "ireland", "ISR": "israel", "ITA": "italy", "JPN": "japan",
    "KSA": "saudi arabia", "KWT": "kuwait", "LVA": "latvia", "MEX": "mexico",
    "NGA": "nigeria", "NLD": "netherlands", "NOR": "norway", "POL": "poland",
    "POR": "portugal", "PRT": "portugal", "PRY": "paraguay", "QAT": "qatar",
    "ROU": "romania", "RUS": "russia", "SAU": "saudi arabia", "SCO": "scotland",
    "SRB": "serbia", "SUI": "switzerland", "SVK": "slovakia", "SWE": "sweden",
    "TUR": "turkey", "TZA": "tanzania", "UKR": "ukraine", "UZB": "uzbekistan",
    "VIE": "vietnam", "WAL": "wales",
}  # fmt: skip
_COUNTRY_VARIANTS = {
    "czech republic": "czech",
    "turkiye": "turkey",
    "holland": "netherlands",
    "bosnia and herzegovina": "bosnia",
    "united states": "usa",
    "korea republic": "south korea",
}
_INTERNATIONAL = frozenset(
    {"uefa", "afc", "caf", "concacaf", "conmebol", "ofc", "fifa", "international", "world"}
    | {"europe", "euro", "africa", "asean", "friendlies", "saff"}
)
_GLOBAL_INTERNATIONAL = frozenset({"world", "international"})
_CONTINENT_REGIONS = {
    "europe": "europe",
    "asia": "asia",
    "africa": "africa",
    "south america": "south america",
    "north america": "north and central america",
    "central america": "north and central america",
    "north and central america": "north and central america",
    "north central america": "north and central america",
    "oceania": "oceania",
    "americas": "americas",
}
_INTERNATIONAL_WORD_REGIONS = {
    "uefa": "europe",
    "europe": "europe",
    "euro": "europe",
    "afc": "asia",
    "asean": "asia",
    "saff": "asia",
    "caf": "africa",
    "africa": "africa",
    "conmebol": "south america",
    "concacaf": "north and central america",
    "ofc": "oceania",
}
_AMERICAS_REGIONS = frozenset({"americas", "south america", "north and central america"})
_INTERNATIONAL_COUNTRIES = _GLOBAL_INTERNATIONAL | frozenset(_CONTINENT_REGIONS)
_CUP_WORDS = frozenset(
    {"cup", "cupen", "kupa", "kupasi", "pokal", "pokalen", "beker", "coppa", "copa", "taca"}
    | {"trophy", "shield"}
)
_UNKNOWN_TEXT = frozenset({"", "n a", "na", "unknown", "none"})


def country_key(value: str) -> str:
    folded = " ".join(re.findall(r"[a-z0-9]+", fold(value).replace("&", " and ")))
    return _COUNTRY_VARIANTS.get(folded, folded)


@dataclass(frozen=True, slots=True)
class CompetitionContext:
    known: bool
    country: str | None = None
    international: bool = False
    division: int | None = None
    cup: bool = False
    name: tuple[str, ...] = ()
    # Women's and age-group markers the competition text prints for both teams.
    markers: frozenset[str] = frozenset()
    season: tuple[int, int] | None = None
    region: str | None = None
    confederation: str | None = None


def competition_context(text: str, countries: frozenset[str]) -> CompetitionContext:
    """Read country, tier and cup facts; free-text names never decide a conflict."""
    text, season = competition_season(text)
    words = re.findall(r"[a-z0-9]+", fold(text).replace("&", " and "))
    if " ".join(words) in _UNKNOWN_TEXT:
        return CompetitionContext(known=False)
    country, rest = _leading_country(text, words, countries)
    if words[0] in {"international", "intl", "world"}:
        country, rest = "world", words[1:]
    confederation = extract_confederation(text)
    region = _CONTINENT_REGIONS.get(country or "")
    if region is None:
        region = _INTERNATIONAL_WORD_REGIONS.get(words[0]) or (
            _INTERNATIONAL_WORD_REGIONS.get(confederation) if confederation else None
        )
    international = (
        country in _GLOBAL_INTERNATIONAL
        or country in _CONTINENT_REGIONS
        or (country is None and (words[0] in _INTERNATIONAL or confederation is not None))
    )
    division = re.fullmatch(r"d([1-9])", " ".join(rest))
    return CompetitionContext(
        known=True,
        country=None if international else country,
        international=international,
        division=int(division[1]) if division else None,
        cup=any(word in _CUP_WORDS for word in rest),
        name=tuple(rest),
        markers=competition_markers(text),
        season=season,
        region=region,
        confederation=confederation,
    )


def _leading_country(
    text: str, words: list[str], countries: frozenset[str]
) -> tuple[str | None, list[str]]:
    code = re.match(r"\s*([A-Z]{3})\b", text)
    if code and code[1] in _COUNTRY_CODES:
        return _COUNTRY_CODES[code[1]], words[1:]
    # Any other football code the catalogue's own vocabulary names ("KEN", "MAR").
    if code and (named := country_name(code[1])) and country_key(named) in countries:
        return country_key(named), words[1:]
    for size in (3, 2, 1):
        candidate = country_key(" ".join(words[:size]))
        if len(words) >= size and candidate in countries:
            return candidate, words[size:]
    return None, words


def competition_relation(
    source: CompetitionContext,
    *,
    name: str,
    country: str,
    competition_type: str,
    division: int | None,
) -> CompetitionRelation:
    """Only structured facts (country, region, confederation, cup, tier) can conflict."""
    if not source.known:
        return "UNKNOWN"
    target = country_key(country)
    target_region = _CONTINENT_REGIONS.get(target)
    international = target in _GLOBAL_INTERNATIONAL or target_region is not None
    target_confederation = extract_confederation(name)
    if _structured_conflict(
        source,
        target,
        international,
        competition_type,
        division,
        target_region=target_region,
        target_confederation=target_confederation,
    ):
        return "CONFLICT"
    base_name, _ = competition_season(name)
    if source.name and competition_name_key(" ".join(source.name)) == competition_name_key(
        base_name
    ):
        return "MATCH"
    if source.country or source.international:
        return "COMPATIBLE"
    return "UNKNOWN"


def _regions_conflict(source_region: str | None, target_region: str | None) -> bool:
    if source_region is None or target_region is None or source_region == target_region:
        return False
    if source_region in _AMERICAS_REGIONS and target_region in _AMERICAS_REGIONS:
        return "americas" not in {source_region, target_region}
    return True


def _structured_conflict(
    source: CompetitionContext,
    target: str,
    international: bool,
    competition_type: str,
    division: int | None,
    *,
    target_region: str | None = None,
    target_confederation: str | None = None,
) -> bool:
    if target == "unknown":
        return False
    if source.country is not None and (international or source.country != target):
        return True
    if source.international and not international:
        return True
    if _regions_conflict(source.region, target_region):
        return True
    if (
        source.confederation is not None
        and target_confederation is not None
        and source.confederation != target_confederation
    ):
        return True
    if source.cup and not international and competition_type == "LEAGUE":
        return True
    return source.division is not None and division is not None and source.division != division
