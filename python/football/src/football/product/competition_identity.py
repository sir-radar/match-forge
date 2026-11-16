"""Shared, deterministic reading of provider competition names.

These helpers describe competition text. They never decide identity on their own:
a scope selects which admitted mapping applies to a provider name, and a name key
only proposes canonical competitions for evidence to confirm or reject.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

WOMEN_WORDS = frozenset(
    {"w", "women", "womens", "woman", "ladies", "fem", "femenino", "feminine", "wfc", "lfc"}
)
# Letters NFKD does not decompose into a base letter and a combining mark.
_TRANSLITERATION = str.maketrans(
    {"æ": "ae", "ø": "o", "œ": "oe", "ß": "ss", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
)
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
}
# Words that never distinguish one competition from another.
_FILLER = frozenset({"the", "of", "de", "del", "clubs", "s", "fc"})


def fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold().translate(_TRANSLITERATION))
    return "".join(character for character in decomposed if not unicodedata.combining(character))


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
        if re.fullmatch(r"u(1[5-9]|2[0-3])", word):
            markers.add("U" + word[1:])
        elif word in {"under", "u"} and re.fullmatch(r"1[5-9]|2[0-3]", following):
            markers.add("U" + following)
    return frozenset(markers)


@dataclass(frozen=True, slots=True)
class CompetitionNameKey:
    """Order-insensitive words of a competition name, with its category markers."""

    words: frozenset[str]
    markers: frozenset[str]


def competition_name_key(name: str | None) -> CompetitionNameKey:
    """Key under which equivalent spellings of one competition name agree.

    "CAF Women's Champions League" and "CAF Champions League Women" share a key;
    "Serie C Grp. B" and "Serie C - Girone B" share one; men's and women's, or
    senior and U19, competitions never do.
    """
    markers = competition_markers(name or "")
    words = frozenset(
        _SYNONYMS.get(word, word)
        for word in re.findall(r"[a-z0-9]+", fold(name or ""))
        if word not in WOMEN_WORDS
        and word not in _FILLER
        and not re.fullmatch(r"u(1[5-9]|2[0-3])|under", word)
        and not (word.isdigit() and f"U{word}" in markers)
    )
    return CompetitionNameKey(words, markers)
