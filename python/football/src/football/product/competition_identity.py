"""Shared, deterministic reading of provider competition names.

These helpers describe competition text. They never decide identity on their own:
a scope selects which admitted mapping applies to a provider name, and a name key
only proposes canonical competitions for evidence to confirm or reject.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from football.identity.names import fold
from football.product.competition_geography import normalize_geography

WOMEN_WORDS = frozenset(
    {
        "w",
        "women",
        "womens",
        "woman",
        "ladies",
        "fem",
        "femenino",
        "femenina",
        "feminino",
        "feminine",
        "feminin",
        "frauen",
        "damen",
        "dames",
        "vrouwen",
        "femminile",
        "femminili",
        "feminines",
        "femenil",
        "kvinner",
        "kvinder",
        "kvinnor",
        "kadinlar",
        "kobiet",
        "naisten",
        "zeny",
        "wfc",
        "lfc",
    }
)
# Letters NFKD does not decompose into a base letter and a combining mark.
# Spellings of the same structural word across providers and languages.
_SYNONYMS = {
    "grp": "group",
    "girone": "group",
    "grupo": "group",
    "gruppe": "group",
    "groupe": "group",
    "avd": "division",
    "div": "division",
    "divisao": "division",
    "division": "division",
    "lge": "league",
    "liga": "league",
    "intl": "international",
    "zona": "zone",
    "one": "1",
    "two": "2",
    "three": "3",
    "first": "1",
    "second": "2",
    "third": "3",
}
# Spellings providers print for one competition name, read before comparing words.
_SPELLINGS = (
    (re.compile(r"\blaliga\b"), "la liga"),
    (re.compile(r"\bj league 2\b"), "j2 league"),
    (re.compile(r"\bj league\b"), "j1 league"),
    (re.compile(r"\bliga nacional apertura\b"), "liga nacional"),
)
# Words that never distinguish one competition from another.
_FILLER = frozenset({"the", "of", "de", "del", "clubs", "s", "fc"})


def competition_scope(name: str | None) -> str:
    """The normalized provider competition name a scoped mapping is limited to."""
    return " ".join(re.findall(r"[a-z0-9]+", fold(name or "")))


def competition_markers(text: str) -> frozenset[str]:
    """Women's and youth markers printed in a competition name.

    Reserve words are left out: "Liga II" and "Serie B" name tiers, not reserve sides.
    """
    words = re.findall(r"[a-z0-9]+", fold(text))
    markers = {"WOMEN" for word in words if word in WOMEN_WORDS}
    for index, word in enumerate(words):
        following = words[index + 1] if index + 1 < len(words) else ""
        if youth := re.fullmatch(r"(?:u|sub)(1[5-9]|2[0-3])", word):
            markers.add("U" + youth[1])
        elif word in {"under", "u", "sub"} and re.fullmatch(r"1[5-9]|2[0-3]", following):
            markers.add("U" + following)
    return frozenset(markers)


@dataclass(frozen=True, slots=True)
class CompetitionNameKey:
    """Order-insensitive words of a competition name, with its category markers."""

    words: frozenset[str]
    markers: frozenset[str]
    confederation: str | None = None


def extract_confederation(text: str | None) -> str | None:
    """Return the explicit confederation/governing body token in a competition name, if any."""
    words = re.findall(r"[a-z0-9]+", fold(text or ""))
    for word in words:
        if word in _CONFEDERATIONS:
            return str(word)
    return None


def competition_name_key(
    name: str | None, *, confederation: str | None = None
) -> CompetitionNameKey:
    """Key under which equivalent spellings of one competition name agree.

    "CAF Women's Champions League" and "CAF Champions League Women" share a key;
    "Serie C Grp. B" and "Serie C - Girone B" share one; men's and women's, or
    senior and U19, or UEFA and CAF competitions never do.
    """
    markers = competition_markers(name or "")
    resolved_conf = confederation if confederation is not None else extract_confederation(name)
    text = " ".join(re.findall(r"[a-z0-9]+", fold(name or "")))
    for spelling, canonical in _SPELLINGS:
        text = spelling.sub(canonical, text)
    words = frozenset(
        _SYNONYMS.get(word, word)
        for word in text.split()
        if word not in WOMEN_WORDS
        and word not in _FILLER
        and not re.fullmatch(r"(?:u|sub)(1[5-9]|2[0-3])|under|sub", word)
        and not (word.isdigit() and f"U{word}" in markers)
    )
    return CompetitionNameKey(words, markers, resolved_conf)


# A season label printed after a competition name: "2018/19", "2019-20", "2025".
_SEASON_SUFFIX = re.compile(r"\s+(19|20)\d\d([/-]\d{2,4})?\s*$")
# A part of one competition some sources print after its name ("Serie A - Relegation
# Round", "K-League 1 Final Group A"). Qualification is kept: it can be a competition of
# its own ("Africa Cup of Nations Qualification"), as can a regional or numbered group.
_STAGE_WORDS = (
    r"(?:championship|relegation|promotion|conference|preliminary|regular|league|knockout|copa"
    r"|sudamericana|libertadores|semi|quarter|play|\d+(?:st|nd|rd|th)|apertura|clausura)"
)
_STAGE_HEADS = r"(?:round|finals?|play-?offs?|offs?|stage|season|apertura|clausura)"
_STAGE_SUFFIX = re.compile(
    rf"\s+-\s+(?:{_STAGE_WORDS}[\s-]+)*{_STAGE_HEADS}\s*$"
    r"|\s+(?:championship|relegation|promotion|final)\s+(?:group(?:\s+[a-z0-9])?|round)\s*$"
    r"|\s+(?:promotion\s+)?play-?offs?\s*$",
    re.IGNORECASE,
)
# A "Country: " or "Country | " prefix some sources print before the name.
_SCOPE_PREFIX = re.compile(r"^([^|:]+?)(\s*\|\s*|:\s+)(.+)$")
_CONFEDERATIONS = frozenset({"conmebol", "uefa", "afc", "caf", "concacaf", "ofc", "fifa"})
# Words a source may add to or drop from one competition's name.
_GENERIC_WORDS = frozenset({"copa", "cup", "league", "championship", "trophy", "football"})
# Route prefixes under which Soccerway files international competitions.
CONTINENTS = (
    "world",
    "europe",
    "south-america",
    "asia",
    "africa",
    "north-central-america",
    "australia-oceania",
)
_ANY_SCOPE = frozenset({"", "international", "world", "unknown"})
# Country spellings that differ between sources.
_COUNTRY_ALIASES = {
    "czechia": "czech republic",
    "turkiye": "turkey",
    "korea republic": "south korea",
    "republic of korea": "south korea",
    "united states": "usa",
    "england": "england",
    "macedonia": "north macedonia",
    "north macedonia": "north macedonia",
    "bosnia": "bosnia and herzegovina",
    "cote d ivoire": "ivory coast",
    "macau": "macao",
}


def strip_stage_suffix(name: str) -> str:
    """The competition a stage label belongs to; the name itself when it has none."""
    stripped = _STAGE_SUFFIX.sub("", name).strip()
    return stripped or name


def strip_validated_geography_prefix(name: str) -> tuple[str, str | None]:
    """Strip a leading 'Country: ' or 'Country | ' prefix only when the prefix is a valid scope."""
    text = unicodedata.normalize("NFKC", name).strip()
    match = _SCOPE_PREFIX.match(text)
    if not match:
        return text, None
    prefix, _, rest = match.groups()
    scope, _ = normalize_geography(prefix)
    if scope is None:
        return text, None
    cleaned = rest.strip()
    return (cleaned if cleaned else text), scope


@dataclass(frozen=True, slots=True)
class NormalizedCompetition:
    """Canonical competition metadata derived from provider inputs."""

    name: str
    country: str
    continent: str
    geographic_scope: str | None
    display_name: str
    markers: frozenset[str]
    confederation: str | None


def format_competition_display_name(country_or_scope: str | None, name: str) -> str:
    """Format canonical competition display string: 'Country or scope — Competition name'."""
    clean_name = " ".join(unicodedata.normalize("NFKC", name).strip().split())
    if not country_or_scope or country_or_scope.strip().casefold() in {"", "unknown"}:
        return clean_name
    clean_geo = " ".join(unicodedata.normalize("NFKC", country_or_scope).strip().split())
    return f"{clean_geo} — {clean_name}"


def normalize_canonical_competition(
    provider_code: str,
    raw_name: str,
    raw_country: str | None = None,
) -> NormalizedCompetition:
    """Normalize a provider competition name and geography to the MatchForge canonical standard.

    Preserves meaningful category markers (Women, U19, etc.) and legitimate geographical
    words inside official names (e.g. 'English Football League', 'Scottish Cup') while
    stripping validated 'COUNTRY: ' or 'Country | ' prefixes and normalizing typography.
    """
    del provider_code
    text = unicodedata.normalize("NFKC", raw_name or "")
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = " ".join(text.strip().split())
    stripped_name, prefix_scope = strip_validated_geography_prefix(text)
    scope, continent = normalize_geography(prefix_scope or raw_country)
    # If the raw country was generic 'World'/'International' but the competition name
    # carries a specific confederation, keep continent/scope aligned where unambiguous.
    confederation = extract_confederation(stripped_name)
    if scope == "International" and confederation in {
        "uefa",
        "caf",
        "afc",
        "conmebol",
        "concacaf",
        "ofc",
    }:
        conf_scopes = {
            "uefa": ("Europe", "Europe"),
            "caf": ("Africa", "Africa"),
            "afc": ("Asia", "Asia"),
            "conmebol": ("South America", "South America"),
            "concacaf": ("North & Central America", "North/Central America"),
            "ofc": ("Oceania", "Oceania"),
        }
        scope, continent = conf_scopes[confederation]
    country_value = scope or "Unknown"
    continent_value = continent or "Unknown"
    display_name = format_competition_display_name(scope, stripped_name)
    return NormalizedCompetition(
        name=stripped_name,
        country=country_value,
        continent=continent_value,
        geographic_scope=scope,
        display_name=display_name,
        markers=competition_markers(stripped_name),
        confederation=confederation,
    )


def country_slug(scope: str | None) -> str:
    """A country as a route segment: ``Czech Republic`` and ``Czechia`` give
    ``czech-republic``; international/world scopes give ``""``."""
    words = competition_scope(scope).replace("-", " ")
    words = _COUNTRY_ALIASES.get(words, words)
    return "" if words in _ANY_SCOPE else words.replace(" ", "-")


# Adjectives some sources print instead of the country ("Turkish 1. Lig").
_DEMONYMS = {
    "turkish": "turkey", "swiss": "switzerland", "greek": "greece", "german": "germany",
    "deutsche": "germany", "osterr": "austria", "austrian": "austria", "hungarian": "hungary",
    "czech": "czech-republic", "russian": "russia", "belgian": "belgium", "english": "england",
    "spanish": "spain", "italian": "italy", "french": "france", "portuguese": "portugal",
    "dutch": "netherlands", "scottish": "scotland", "brazilian": "brazil",
    "argentine": "argentina", "argentinian": "argentina", "brasileiro": "brazil",
    "brasileirao": "brazil", "chinese": "china",
    "japanese": "japan", "polish": "poland", "danish": "denmark", "swedish": "sweden",
    "norwegian": "norway", "romanian": "romania", "ukrainian": "ukraine",
}  # fmt: skip


# National associations whose acronym sources print before a competition's own name.
# "FA" is deliberately absent: in England it is part of the name ("FA Cup").
_ASSOCIATIONS = {
    "faw": "wales", "fai": "ireland", "ifa": "northern-ireland", "sfa": "scotland",
}  # fmt: skip


def competition_name_variants(name: str | None, country: str = "") -> set[CompetitionNameKey]:
    """Keys of the ways a source may print one competition's name: without its
    season label or stage ("Serie A - Relegation Round"), without a validated
    "Country:" or "Country |" prefix, without the country
    (``country``, a route segment) or its adjective leading the name ("Swiss
    Challenge League"), and without a confederation prefix ("CONMEBOL Libertadores")."""
    return {
        key
        for variant in _name_texts(name, country)
        if (key := competition_name_key(variant, confederation=extract_confederation(name))).words
    }


def competition_alias_key(name: str) -> str:
    """The stored form of an alias: folded words in order, any script."""
    return " ".join(re.findall(r"[^\W_]+", fold(name)))


def competition_alias_keys(name: str | None, country: str = "") -> frozenset[str]:
    """Stored forms a printed name may match: the same readings as ``competition_name_variants``."""
    return frozenset(
        key for text in _name_texts(name, country) if (key := competition_alias_key(text))
    )


def _name_texts(name: str | None, country: str) -> set[str]:
    text = name or ""
    bare, _ = strip_validated_geography_prefix(text)
    bare = _SEASON_SUFFIX.sub("", bare)
    words = competition_scope(bare).split()
    variants = {text, _SEASON_SUFFIX.sub("", text), bare, strip_stage_suffix(bare)}
    if words and words[0] in _CONFEDERATIONS:
        variants.add(" ".join(words[1:]))
    country_words = country.split("-") if country else []
    if country_words and words[: len(country_words)] == country_words:
        variants.add(" ".join(words[len(country_words) :]))
    if country and words and _DEMONYMS.get(words[0]) == country:
        variants.add(" ".join(words[1:]))
    # A national association's acronym some sources print before the name ("FAW Welsh
    # Cup" for the Welsh Cup). Dropped only for that association's own country and
    # only when the remainder still names something beyond generic words, so "FAI Cup"
    # never becomes a bare "Cup" that any Irish cup would agree with.
    rest = words[1:]
    if country and words and _ASSOCIATIONS.get(words[0]) == country and set(rest) - _GENERIC_WORDS:
        variants.add(" ".join(rest))
    return variants


def competition_names_match(
    provider_name: str, canonical_name: str, *, scope_prefixed: bool = False
) -> bool:
    """A provider's printed competition name reads as the canonical competition's name.

    ``scope_prefixed`` reads a "COUNTRY: Name" print (Soccerway) without its prefix too.
    Like every name rule, a match only proposes a candidate.
    """
    canonical = competition_name_key(canonical_name)
    printed = [provider_name]
    if scope_prefixed and ": " in provider_name:
        printed.append(provider_name.partition(": ")[2].strip())
    return any(text and names_agree(competition_name_key(text), canonical) for text in printed)


def names_agree(left: CompetitionNameKey, right: CompetitionNameKey) -> bool:
    """One competition's names: the same words, category markers, and compatible
    confederation, except for generic words one source adds."""
    if left.markers != right.markers:
        return False
    if left.confederation and right.confederation and left.confederation != right.confederation:
        return False
    if left.words == right.words:
        return True
    smaller, larger = sorted((left.words, right.words), key=len)
    return (
        bool(smaller - _GENERIC_WORDS)
        and smaller < larger
        and not ((larger - smaller) - _GENERIC_WORDS)
    )
