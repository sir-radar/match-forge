"""Country keys shared by identity comparisons.

Providers spell one country several ways ("Türkiye", "Turkey"); the UK nations
corroborate one another because providers file their clubs under either. A few
clubs play in a neighbour's league, the only country evidence some of their teams
carry. Unknown or international labels give no key: they never contradict.
"""

from __future__ import annotations

import re
import unicodedata

_UNITED_KINGDOM = frozenset({"england", "scotland", "wales", "northernireland", "unitedkingdom"})
_COUNTRY_SYNONYMS = {
    "unitedstates": "usa",
    "korearepublic": "southkorea",
    "cotedivoire": "ivorycoast",
    "drcongo": "congodr",
    "democraticrepublicofthecongo": "congodr",
    "bosniaandherzegovina": "bosnia",
    "czechia": "czechrepublic",
    "northmacedonia": "macedonia",
    "turkiye": "turkey",
    "peoplesrepublicofchina": "china",
    "chinapr": "china",
    "republicofireland": "ireland",
}
# Clubs that play in a neighbouring country's league, which is the only country
# evidence some of their teams have (Toronto FC in MLS, Wellington Phoenix in the A-League).
_NEIGHBOUR_LEAGUES = {"canada": "usa", "newzealand": "australia"}
_NOT_A_COUNTRY = frozenset({"", "world", "unknown", "international", "europe", "africa"})


def country_keys(value: str | None) -> frozenset[str]:
    """Comparable keys for a country label; UK nations corroborate one another."""
    if value is None:
        return frozenset()
    folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch)
    )
    key = re.sub(r"[^a-z]", "", folded.casefold())
    key = _COUNTRY_SYNONYMS.get(key, key)
    if key in _NOT_A_COUNTRY:
        return frozenset()
    return _UNITED_KINGDOM if key in _UNITED_KINGDOM else frozenset({key})


def club_country_keys(value: str) -> frozenset[str]:
    """Countries whose teams can be this club: its own, and a neighbour's league it plays in."""
    keys = country_keys(value)
    return keys | {_NEIGHBOUR_LEAGUES[key] for key in keys if key in _NEIGHBOUR_LEAGUES}
