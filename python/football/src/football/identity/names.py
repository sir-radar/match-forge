"""Name rules shared by every identity comparison in MatchForge.

One fold, one team-name normalizer and one team category reading. Names only
propose candidates: no caller may link two records because their names agree.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Set

MIN_NAME_TOKEN = 4


# Letters NFKD does not decompose into a base letter plus accents (UNIVERSAL_NAME_FOLD_V1).
# Without them "Sønderjyske" folds to "s nderjyske" and never meets "Sonderjyske".
TRANSLITERATION = str.maketrans(
    {"æ": "ae", "ø": "o", "œ": "oe", "ß": "ss", "ł": "l", "đ": "d", "ð": "d", "þ": "th",
     "ı": "i", "ħ": "h", "ŧ": "t", "ŋ": "n", "ĸ": "k", "ſ": "s"}
)  # fmt: skip
# Letters a provider may spell out with a trailing "e" (Soenderjyske, Muenchen, Koeln).
_SPELLED_OUT = re.compile(r"(?<=[a-z])([aou])e")
_GENERIC_SHORT_TOKENS = frozenset(
    {
        "the",
        "and",
        "for",
        "del",
        "los",
        "las",
        "dos",
        "das",
        "van",
        "von",
        "der",
        "den",
        "ter",
        "ten",
        "san",
        "sao",
        "new",
        "old",
        "pro",
        "red",
        "afc",
        "cfc",
        "fsc",
        "vfb",
        "vfl",
        "ssv",
        "bsc",
        "hnk",
        "hsk",
        "ofk",
        "pfc",
        "rsc",
        "u19",
        "u20",
        "u21",
        "u23",
        "res",
        "fem",
        "sub",
        "iii",
    }
)


def fold(text: str) -> str:
    """Casefolded text with accents removed, format characters stripped, and Latin
    letters transliterated; letters of other scripts are kept. The one name fold
    every name comparison shares."""
    decomposed = unicodedata.normalize("NFKD", text.casefold().translate(TRANSLITERATION))
    return "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character) and unicodedata.category(character) != "Cf"
    )


def _normalize_transliteration_token(token: str) -> str:
    """Normalize common transliteration and plural endings for token comparison."""
    value = _SPELLED_OUT.sub(r"\1", token)
    if len(value) >= 5 and (
        value.endswith("ah") or (value.endswith("s") and not value.endswith("ss"))
    ):
        value = value[:-1]
    return value


def _spelling_variants(name: str) -> set[str]:
    """The name, and transliteration/umlaut variants for equivalence comparison."""
    umlaut = _SPELLED_OUT.sub(r"\1", name)
    arabic = re.sub(r"\bel\b", "al", name)
    arabic = re.sub(r"([a-z]{3,})ah\b", r"\1a", arabic)
    return {name, umlaut, arabic, _SPELLED_OUT.sub(r"\1", arabic)}


def _distinctive_tokens(name: str) -> set[str]:
    tokens: set[str] = set()
    for word in name.split():
        if len(word) >= MIN_NAME_TOKEN or (len(word) == 3 and word not in _GENERIC_SHORT_TOKENS):
            tokens.add(_normalize_transliteration_token(word))
    return tokens


def _token_matches(left: str, right: str) -> bool:
    if left == right:
        return True
    return min(len(left), len(right)) >= 5 and (left.startswith(right) or right.startswith(left))


def similar_names(left: Set[str], right: Set[str]) -> bool:
    """Equal normalized names or aliases, or one name's distinctive words inside the
    other's, handling umlaut spelling, Arabic El/Al/-ah, plural -s, and stem prefixes.
    Only a reason to look closer: schedules and occurrence evidence decide."""
    left = {variant for name in left for variant in _spelling_variants(name)}
    right = {variant for name in right for variant in _spelling_variants(name)}
    if left & right:
        return True
    for a in left:
        tokens_a = _distinctive_tokens(a)
        if not tokens_a:
            continue
        for b in right:
            tokens_b = _distinctive_tokens(b)
            if not tokens_b:
                continue
            short, long = (
                (tokens_a, tokens_b) if len(tokens_a) <= len(tokens_b) else (tokens_b, tokens_a)
            )
            if all(any(_token_matches(w, other) for other in long) for w in short):
                return True
    return False


# Women's, youth and reserve sides share their club's name. These markers are the one
# reading of them; derby linking's former SQUAD_MARKER is merged in (identity-resolver-v1).
_WOMEN_TEAM = re.compile(
    r"\b(w|women|womens|ladies|fem|feminin[oa]?|femenin[oa]?|femenil|frauen|damen|dames"
    r"|vrouwen)\b"
)
_YOUTH_TEAM = re.compile(r"\bu ?(1[0-9]|2[0-3])\b|\b(youth|juniors?|juvenil)\b")
_RESERVE_TEAM = re.compile(
    r"(?<=\s)(?:b|c)\b|\b(?:ii|iii|res|reserves?|jong)\b|(?<=[a-z])\s+2(?:\s+w)?$"
)
_AMATEUR_RESERVE = re.compile(r"\(\s*am\.?\s*\)", re.IGNORECASE)


# Multi-letter dotted club abbreviations (e.g. F.C., F. C., C.F., C.S., D.C., A.C.D., F.B.C.)
# are club-type markers, not reserve ("B"/"C") or women's ("W") squad suffixes.
# Keep W.F.C. / F.C.W. out of stripping so women's clubs like "Arsenal W.F.C." retain "women".
_DOTTED_CLUB_ABBR = re.compile(
    r"(?<![a-z0-9])(?!w\s*\.\s*f\s*\.\s*c\b|f\s*\.\s*c\s*\.w\b)"
    r"(?:[a-z]\s*\.)+(?:\s*[a-z]\.|[a-z])(?![a-z0-9.])"
)
_DOTTED_ABBR_COLLAPSE = re.compile(
    r"(?<![a-z0-9])((?:[a-z]\s*\.)+(?:\s*[a-z]\.|[a-z]))(?![a-z0-9.])"
)


def team_category(name: str) -> frozenset[str]:
    """Women's, youth and reserve markers a team name carries."""
    has_amateur_reserve = bool(_AMATEUR_RESERVE.search(name))
    cleaned = _DOTTED_CLUB_ABBR.sub(" ", name.casefold())
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", cleaned).split())
    categories = {
        marker
        for marker, pattern in (
            ("women", _WOMEN_TEAM),
            ("youth", _YOUTH_TEAM),
            ("reserve", _RESERVE_TEAM),
        )
        if pattern.search(text)
    }
    if has_amateur_reserve:
        categories.add("reserve")
    return frozenset(categories)


_TRAILING_COUNTRY_TAG = re.compile(r"\s*\(([a-z]{3})\)\s*$")
_PROTECTED_TEAM_TAGS = frozenset({"u19", "u20", "u21", "u23", "res", "fem"})


def normalize_team_name(value: str) -> str:
    ascii_value = fold(value)
    match = _TRAILING_COUNTRY_TAG.search(ascii_value)
    if match is not None and match.group(1) not in _PROTECTED_TEAM_TAGS:
        ascii_value = ascii_value[: match.start()]
    collapsed = _DOTTED_ABBR_COLLAPSE.sub(lambda m: re.sub(r"[\s.]+", "", m.group(1)), ascii_value)
    normalized = re.sub(r"\b(?:fc|cf|afc|sc|club|f\s+c|c\s+f|a\s+f\s+c|s\s+c)\b", " ", collapsed)
    normalized = normalized.replace("utd", "united")
    normalized = " ".join(re.sub(r"[^a-z0-9]+", " ", normalized).split())
    aliases = {
        "inter": "internazionale",
        "inter milan": "internazionale",
        "paris saint germain": "psg",
        "ulsan hd": "ulsan hyundai",
        "gyeongju h n": "gyeongju hnp",
        "mokpo": "mokpo city",
        "cd suchitepequez": "suchitepequez",
        "deportivo mixco": "mixco",
        "hapoel katamon": "hapoel jerusalem",
        "hapoel katamon jerusalem": "hapoel jerusalem",
        "dep fabril": "deportivo la coruna ii",
        "deportivo fabril": "deportivo la coruna ii",
        "sevilla atletico": "sevilla b",
        "tra united": "tabora united",
    }
    return aliases.get(normalized, normalized)


def same_team_category(left: str, right: str) -> bool:
    """Both names are the same kind of side: senior, women's, youth or reserve.

    A club's women's, youth and reserve sides are different teams, so names of
    different categories never stand for one team.
    """
    return team_category(left) == team_category(right)


def team_names_match(provider_name: str, canonical_name: str, aliases: frozenset[str]) -> bool:
    """A provider's printed team name reads as the canonical team's name or a stored alias.

    Never across women's, youth and reserve sides. A match only proposes a candidate:
    it is never by itself evidence that two identities are one team.
    """
    if team_category(provider_name) != team_category(canonical_name):
        return False
    printed = normalize_team_name(provider_name)
    return printed == normalize_team_name(canonical_name) or printed in aliases
