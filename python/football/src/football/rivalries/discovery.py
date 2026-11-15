"""Nominate rivalry candidates for Admin review. Nothing here verifies a rivalry.

Two sources:

* Wikidata (CC0) items typed as a football derby or sports rivalry whose two
  participants are clubs. The raw response is kept as immutable evidence.
* MatchForge metadata: two bound clubs whose teams both play league home
  matches at the same venue. Metadata carries no reference link, so the
  database refuses to verify such a candidate until an Admin adds one.

Proximity, head-to-head frequency and similar names never create a candidate
on their own, and every candidate stays CANDIDATE until reviewed.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import normalize_team_name
from football.rivalries.bindings import country_keys
from football.storage.raw import ImmutableFileStore

WIKIDATA_ENDPOINT = "https://query.wikidata.org/sparql"
ENGLISH = "https://en.wikipedia.org/"
VERIFIER = "system:rivalry-verification"
VERIFICATION_RULE = "wikidata-rivalry-article-v1"
NEEDS_SOURCE = (
    "No dedicated article or cited report was found for this rivalry. Approve it with a link "
    "to a reliable source, or reject it."
)
USER_AGENT = "MatchForge/1.0 (rivalry registry discovery)"
FOOTBALL_CODIFIED = "1863-10-26"
_NON_CLUB = re.compile(
    r"national (association )?(football |soccer )?team"
    r"|women|vrouwen|f[ée]minin|femenin|ladies|frauen|\bW\.?F\.?C\b|\bU-?[12][0-9]\b|reserves",
    re.IGNORECASE,
)
# Football derbies, sports rivalries and team rivalries whose participants
# (P1923) are association football clubs (Q476028 or a subclass).
WIKIDATA_QUERY = """
SELECT ?r ?rLabel ?t ?tLabel ?short ?country ?sportCountry ?founded ?dissolved ?article WHERE {
  VALUES ?cls { wd:Q3246109 wd:Q116597750 wd:Q63981919 wd:Q40434727 }
  ?r wdt:P31 ?cls ; wdt:P1923 ?t .
  ?t wdt:P31/wdt:P279* wd:Q476028 .
  OPTIONAL { ?r wdt:P641 ?sport }
  FILTER(!BOUND(?sport) || ?sport = wd:Q2736)
  OPTIONAL { ?t wdt:P1813 ?short FILTER(LANG(?short) = "en") }
  OPTIONAL { ?t wdt:P17/rdfs:label ?country FILTER(LANG(?country) = "en") }
  OPTIONAL { ?t wdt:P1532/rdfs:label ?sportCountry FILTER(LANG(?sportCountry) = "en") }
  OPTIONAL { ?t wdt:P571 ?founded }
  OPTIONAL { ?t wdt:P576 ?dissolved }
  OPTIONAL { ?article schema:about ?r ; schema:isPartOf ?site .
             ?site wikibase:wikiGroup "wikipedia" }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}
"""


@dataclass(frozen=True)
class CandidateClub:
    club_key: str
    name: str
    country: str
    aliases: tuple[str, ...]
    founded: str | None
    dissolved: str | None


@dataclass(frozen=True)
class Candidate:
    name: str
    clubs: tuple[CandidateClub, CandidateClub]
    references: tuple[Mapping[str, str], ...]
    reason: str
    source_id: str | None = None
    # Dedicated Wikipedia articles about the rivalry, English first.
    articles: tuple[str, ...] = ()


@dataclass
class DiscoverySummary:
    wikidata_items: int = 0
    wikidata_evidence: str | None = None
    venue_pairs: int = 0
    inserted: list[str] = field(default_factory=list)
    verified: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "wikidata_items": self.wikidata_items,
            "wikidata_evidence": self.wikidata_evidence,
            "venue_pairs": self.venue_pairs,
            "inserted": sorted(self.inserted),
            "verified": sorted(self.verified),
            "errors": self.errors,
        }


def fetch_wikidata(timeout: float = 90.0) -> bytes:
    url = WIKIDATA_ENDPOINT + "?" + urllib.parse.urlencode({"query": WIKIDATA_QUERY})
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/sparql-results+json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload: bytes = response.read()
    return payload


def parse_wikidata(payload: bytes, retrieved_at: date) -> list[Candidate]:
    """Turn a SPARQL response into two-club candidates, deterministically ordered."""
    items: dict[str, dict[str, Any]] = {}
    for row in json.loads(payload)["results"]["bindings"]:
        item = items.setdefault(
            _qid(row["r"]), {"label": row["rLabel"]["value"], "articles": set(), "clubs": {}}
        )
        if "article" in row:
            item["articles"].add(row["article"]["value"])
        club = item["clubs"].setdefault(
            _qid(row["t"]),
            {
                "name": row["tLabel"]["value"],
                "short": set(),
                "country": set(),
                "sport": set(),
                "founded": set(),
                "dissolved": set(),
            },
        )
        for key, column in (
            ("short", "short"),
            ("country", "country"),
            ("sport", "sportCountry"),
            ("founded", "founded"),
            ("dissolved", "dissolved"),
        ):
            if column in row:
                club[key].add(row[column]["value"])
    return [
        candidate
        for qid in sorted(items, key=lambda value: int(value[1:]))
        if (candidate := _wikidata_candidate(qid, items[qid], retrieved_at)) is not None
    ]


def _qid(binding: Mapping[str, str]) -> str:
    return binding["value"].rsplit("/", 1)[1]


def _wikidata_candidate(qid: str, item: Mapping[str, Any], retrieved_at: date) -> Candidate | None:
    parsed = [_candidate_club(key, club) for key, club in sorted(item["clubs"].items())]
    clubs = [club for club in parsed if club is not None]
    if len(parsed) != 2 or len(clubs) != 2:
        return None
    references: list[Mapping[str, str]] = [
        {
            "kind": "WIKIDATA",
            "id": qid,
            "url": f"https://www.wikidata.org/wiki/{qid}",
            "retrieved_at": retrieved_at.isoformat(),
        }
    ]
    articles = tuple(sorted(item["articles"], key=lambda url: (not url.startswith(ENGLISH), url)))
    if articles:
        references.append(
            {"kind": "WIKIPEDIA", "url": articles[0], "retrieved_at": retrieved_at.isoformat()}
        )
    return Candidate(
        item["label"],
        (clubs[0], clubs[1]),
        tuple(references),
        "WIKIDATA_RIVALRY_ITEM",
        source_id=qid,
        articles=articles,
    )


def _candidate_club(qid: str, club: Mapping[str, Any]) -> CandidateClub | None:
    if re.fullmatch(r"Q\d+", club["name"]) or _NON_CLUB.search(club["name"]):
        return None
    countries = sorted(club["sport"]) or sorted(club["country"])
    if len(countries) != 1:
        return None
    return CandidateClub(
        club_key=f"wikidata:{qid}",
        name=club["name"],
        country=countries[0].replace(" ", "-"),
        aliases=tuple(sorted({club["name"], *club["short"]})),
        founded=_earliest(club["founded"]),
        dissolved=_earliest(club["dissolved"]),
    )


def _earliest(values: set[str]) -> str | None:
    dates = sorted(value[:10] for value in values if re.match(r"^\d{4}-\d\d-\d\d", value))
    return dates[0] if dates else None


def retain_wikidata(data_root: Path, payload: bytes, retrieved_at: date) -> str:
    """Keep the raw response as immutable evidence and return its relative path."""
    digest = hashlib.sha256(payload).hexdigest()
    relative = f"rivalries/wikidata/{retrieved_at.isoformat()}/{digest}.json"
    ImmutableFileStore(data_root).publish(relative, payload)
    return relative


def venue_candidates(connection: Connection[Any], today: date) -> list[Candidate]:
    """Bound clubs whose teams share a league home venue and have no definition yet."""
    rows = connection.execute(
        """WITH home AS (
               SELECT b.club_key, lower(btrim(f.venue)) AS venue, count(*) AS matches
               FROM football.product_fixtures f
               JOIN football.product_competitions pc ON pc.competition_id = f.competition_id
               JOIN football.rivalry_team_bindings b
                 ON b.team_id = f.home_team_id AND b.status = 'ACTIVE'
               WHERE pc.competition_type = 'LEAGUE' AND NULLIF(btrim(f.venue), '') IS NOT NULL
                 AND f.kickoff_at >= %s::date - interval '3 years'
               GROUP BY b.club_key, lower(btrim(f.venue))
               HAVING count(*) >= 5
           )
           SELECT a.club_key, b.club_key, a.venue
           FROM home a JOIN home b ON a.venue = b.venue AND a.club_key < b.club_key
           WHERE NOT EXISTS (
               SELECT 1 FROM football.rivalry_definitions d
               WHERE d.club_a = a.club_key AND d.club_b = b.club_key)
           ORDER BY a.club_key, b.club_key, a.venue""",
        (today,),
    ).fetchall()
    clubs = _registry_clubs(connection, {key for row in rows for key in row[:2]})
    candidates: dict[tuple[str, str], Candidate] = {}
    for club_a, club_b, venue in rows:
        first, second = clubs[club_a], clubs[club_b]
        reference = {
            "kind": "METADATA",
            "detail": f"Both clubs play league home matches at {venue}",
            "retrieved_at": today.isoformat(),
        }
        candidates.setdefault(
            (club_a, club_b),
            Candidate(
                f"{first.name} – {second.name}", (first, second), (reference,), "SHARED_HOME_VENUE"
            ),
        )
    return list(candidates.values())


def _registry_clubs(connection: Connection[Any], keys: set[str]) -> dict[str, CandidateClub]:
    rows = connection.execute(
        "SELECT club_key,name,country,aliases,founded::text,dissolved::text "
        "FROM football.rivalry_clubs WHERE club_key = ANY(%s)",
        (sorted(keys),),
    ).fetchall()
    return {
        row[0]: CandidateClub(row[0], row[1], row[2], tuple(row[3]), row[4], row[5]) for row in rows
    }


def store_candidates(
    connection: Connection[Any], candidates: list[Candidate], actor: str
) -> list[str]:
    """Insert unseen club pairs as CANDIDATE definitions. Existing pairs stay as they are."""
    inserted: list[str] = []
    for candidate in candidates:
        for club in candidate.clubs:
            _ensure_club(connection, club)
        low, high = sorted(club.club_key for club in candidate.clubs)
        if connection.execute(
            "SELECT 1 FROM football.rivalry_definitions WHERE club_a=%s AND club_b=%s",
            (low, high),
        ).fetchone():
            continue
        rivalry_id = _free_id(connection, candidate, low, high)
        _insert_candidate(connection, candidate, rivalry_id, low, high, actor)
        inserted.append(rivalry_id)
    return inserted


def _ensure_club(connection: Connection[Any], club: CandidateClub) -> None:
    names = {normalize_team_name(alias) for alias in club.aliases}
    names |= {normalize_team_name(alias.replace(".", "")) for alias in club.aliases}
    connection.execute(
        """INSERT INTO football.rivalry_clubs
               (club_key,name,country,aliases,normalized_aliases,founded,dissolved)
           VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (club_key) DO NOTHING""",
        (
            club.club_key,
            club.name,
            club.country,
            list(club.aliases),
            sorted(name for name in names if name),
            club.founded,
            club.dissolved,
        ),
    )


def slug(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.lower()).strip("-")[:120] or "rivalry"


def _free_id(connection: Connection[Any], candidate: Candidate, low: str, high: str) -> str:
    base = slug(candidate.name)
    taken = connection.execute(
        "SELECT 1 FROM football.rivalry_definitions WHERE rivalry_id=%s", (base,)
    ).fetchone()
    if taken is None:
        return base
    suffix = "-".join(
        re.sub(r"[^a-z0-9]+", "", key.split(":")[1].lower())[:36] for key in (low, high)
    )
    return f"{base[:120]}-{suffix}"


def _insert_candidate(
    connection: Connection[Any],
    candidate: Candidate,
    rivalry_id: str,
    low: str,
    high: str,
    actor: str,
) -> None:
    first, second = candidate.clubs
    derby = re.search(r"derb", candidate.name, re.IGNORECASE) is not None
    same_country = bool(country_keys(first.country) & country_keys(second.country))
    founded = [club.founded for club in candidate.clubs if club.founded]
    ended = sorted(club.dissolved for club in candidate.clubs if club.dissolved)
    valid_from = max(founded) if len(founded) == 2 else FOOTBALL_CODIFIED
    valid_to = ended[0] if ended and ended[0] > valid_from else None
    connection.execute(
        """INSERT INTO football.rivalry_definitions
               (rivalry_id,name,display_kind,rivalry_types,geographic_scope,valid_from,valid_to,
                club_a,club_b,summary,source_references,review_status,origin,discovery_reason)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'CANDIDATE','DISCOVERY',%s)""",
        (
            rivalry_id,
            candidate.name[:160],
            "DERBY" if derby else "RIVALRY",
            ["REGIONAL" if derby else "HISTORIC"],
            ("REGION" if derby else "NATIONAL") if same_country else "INTERNATIONAL",
            valid_from,
            valid_to,
            low,
            high,
            f"Candidate rivalry between {first.name} and {second.name}; needs review.",
            Jsonb(list(candidate.references)),
            candidate.reason,
        ),
    )
    connection.execute(
        "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,after) "
        "VALUES ('RIVALRY',%s,'DISCOVERED',%s,%s)",
        (
            rivalry_id,
            actor,
            Jsonb({"reason": candidate.reason, "references": list(candidate.references)}),
        ),
    )


def auto_verify(connection: Connection[Any], candidates: list[Candidate], today: date) -> list[str]:
    """Verify candidates that meet rule ``wikidata-rivalry-article-v1``.

    A Wikidata item typed as a football derby or rivalry, with exactly two club
    participants, that has a dedicated Wikipedia article in any language. This is
    the evidence tier the seed was verified on. Candidates an Admin has decided
    (any reviewer recorded) are never changed, and nothing else is verified here.
    """
    evidence = {c.source_id: c for c in candidates if c.source_id and c.articles}
    verified: list[str] = []
    rows = connection.execute(
        """SELECT rivalry_id, club_a, club_b, source_references
           FROM football.rivalry_definitions
           WHERE review_status = 'CANDIDATE' AND reviewed_by IS NULL
           ORDER BY rivalry_id FOR UPDATE"""
    ).fetchall()
    for rivalry_id, club_a, club_b, references in rows:
        source = next((r.get("id") for r in references if r.get("kind") == "WIKIDATA"), None)
        candidate = evidence.get(source) if isinstance(source, str) else None
        if candidate is None or {club.club_key for club in candidate.clubs} != {club_a, club_b}:
            _hint(connection, rivalry_id, NEEDS_SOURCE)
            continue
        _verify(connection, rivalry_id, references, candidate, today)
        verified.append(rivalry_id)
    return verified


def _hint(connection: Connection[Any], rivalry_id: str, hint: str) -> None:
    connection.execute(
        "UPDATE football.rivalry_definitions SET review_hint=%s "
        "WHERE rivalry_id=%s AND review_hint IS DISTINCT FROM %s",
        (hint, rivalry_id, hint),
    )


def _verify(
    connection: Connection[Any],
    rivalry_id: str,
    references: list[Mapping[str, Any]],
    candidate: Candidate,
    today: date,
) -> None:
    linked = {r.get("url") for r in references}
    added = [
        {"kind": "WIKIPEDIA", "url": url, "retrieved_at": today.isoformat()}
        for url in candidate.articles[:3]
        if url not in linked
    ]
    connection.execute(
        """UPDATE football.rivalry_definitions SET review_status='VERIFIED',
               source_references=source_references || %s, reviewed_by=%s,
               reviewed_at=statement_timestamp(), review_hint=NULL, revision=revision+1,
               updated_at=statement_timestamp()
           WHERE rivalry_id=%s""",
        (Jsonb(added), VERIFIER, rivalry_id),
    )
    connection.execute(
        "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,after) "
        "VALUES ('RIVALRY',%s,'AUTO_VERIFIED',%s,%s)",
        (
            rivalry_id,
            VERIFIER,
            Jsonb({"rule": VERIFICATION_RULE, "articles": list(candidate.articles)}),
        ),
    )
