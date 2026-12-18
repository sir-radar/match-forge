"""Canonical competition alias registry: verified names, learned once and reused.

An alias attaches one printed name to one existing canonical competition, in that
competition's country, with the evidence for it. It never merges two competitions:
a name already held by another competition is reported as a conflict and left alone.

Names enter three ways:

- curated: researched names with their source (``CURATED_COMPETITION_ALIASES``);
- provider: the name a provider lists under a trusted competition mapping;
- external: the label an external prediction source prints for a competition, once
  enough of its picks were tied to that competition's fixtures by both exact teams.

Translation (``competition_language``) is not a source of aliases.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.identity.names import normalize_team_name
from football.product.competition_identity import (
    competition_alias_key,
    competition_alias_keys,
    competition_markers,
    competition_name_variants,
    country_slug,
    names_agree,
    normalize_canonical_competition,
    strip_stage_suffix,
)
from football.product.external_match_context import (
    competition_context,
    competition_relation,
    country_key,
    match_name,
    name_form,
)
from football.product.external_prediction_association import load_known_team_index
from football.product.team_identity_aliases import (
    register_canonical_team_alias,
    seed_confirmed_canonical_aliases,
)

RECORDED_BY = "identity-alias-refresh-v1"
# An external label is learned from at least this many distinct fixtures and days,
# every one of them in the same competition.
MIN_LABEL_FIXTURES = 5
MIN_LABEL_DAYS = 3
MIN_TEAM_FIXTURES = 2

Outcome = Literal["REGISTERED", "KNOWN", "CONFLICT", "INELIGIBLE"]


@dataclass(frozen=True, slots=True)
class CuratedCompetition:
    """One competition's researched names, by kind. ``names`` are the spellings the
    catalogue may hold it under; exactly one verified competition must carry them."""

    country: str
    names: tuple[str, ...]
    aliases: Mapping[str, tuple[str, ...]]
    source: str
    language: str | None = None


_WIKI = "https://en.wikipedia.org/wiki/"


def _regional(country: str, local: str, english: str, source: str) -> CuratedCompetition:
    return CuratedCompetition(
        country,
        (f"Regionalliga {local}", f"Regionalliga {english}"),
        {"MULTILINGUAL": (f"Regional League {english}", f"Regional {english}")},
        _WIKI + source,
        "en",
    )


CURATED_COMPETITION_ALIASES: tuple[CuratedCompetition, ...] = (
    _regional("Germany", "Nord", "North", "Regionalliga"),
    _regional("Germany", "Nordost", "Northeast", "Regionalliga"),
    _regional("Germany", "West", "West", "Regionalliga"),
    _regional("Germany", "Südwest", "Southwest", "Regionalliga"),
    _regional("Germany", "Bayern", "Bavaria", "Regionalliga"),
    _regional("Austria", "Ost", "East", "Austrian_Regionalliga"),
    _regional("Austria", "Mitte", "Central", "Austrian_Regionalliga"),
    _regional("Austria", "West", "West", "Austrian_Regionalliga"),
    CuratedCompetition(
        "Belgium",
        ("First Division A", "Belgian Pro League", "Jupiler Pro League", "Pro League"),
        {"RENAME": ("Pro League",), "HISTORICAL_NAME": ("First Division A",)},
        _WIKI + "Belgian_Pro_League",
    ),
    CuratedCompetition(
        "Belgium",
        ("First Division B", "Challenger Pro League"),
        {
            "RENAME": ("Challenger Pro League",),
            "HISTORICAL_NAME": ("First Division B",),
            "SPONSOR_NAME": ("Proximus League",),
        },
        _WIKI + "Challenger_Pro_League",
    ),
    CuratedCompetition(
        "Chile",
        ("Primera División", "Liga de Primera"),
        {
            "RENAME": ("Liga de Primera",),
            "HISTORICAL_NAME": ("Primera División", "Campeonato Nacional"),
            "SPONSOR_NAME": ("Liga de Primera Itaú", "Liga de Primera Mercado Libre"),
        },
        "https://campeonatochileno.cl/noticias/"
        "el-futbol-chileno-tiene-un-nuevo-nombre-liga-de-primera-mercado-libre-2026/",
        "es",
    ),
    CuratedCompetition(
        "Kenya",
        ("Kenyan Premier League", "FKF Premier League", "Premier League"),
        {
            "ABBREVIATION": ("KPL",),
            "MULTILINGUAL": ("Premier League", "Kenya Premier League", "Kenyan Premier League"),
            "RENAME": ("FKF Premier League",),
            "SPONSOR_NAME": (
                "SportPesa League",
                "SportPesa Premier League",
                "BetKing Premier League",
            ),
        },
        "https://www.the-star.co.ke/sports/"
        "2025-09-17-hefty-payday-awaits-kpl-winners-as-sportpesa-returns-as-title-sponsors-1",
        "en",
    ),
    CuratedCompetition(
        "Tanzania",
        ("Ligi Kuu Bara", "Ligi kuu Bara", "Tanzanian Premier League", "Premier League"),
        {
            "MULTILINGUAL": (
                "Ligi Kuu Bara",
                "Ligi Kuu",
                "Premier League",
                "Tanzania Premier League",
                "Tanzanian Premier League",
            ),
            "SPONSOR_NAME": ("NBC Premier League",),
        },
        _WIKI + "Tanzanian_Premier_League",
    ),
    CuratedCompetition(
        "Romania",
        ("Liga I", "Superliga"),
        {"RENAME": ("SuperLiga",), "HISTORICAL_NAME": ("Liga I", "Liga 1", "Divizia A")},
        _WIKI + "Liga_I",
        "ro",
    ),
    CuratedCompetition(
        "Sweden",
        ("Ettan Norra", "Ettan - Norra", "Division 1 Norra"),
        {
            "MULTILINGUAL": ("Ettan North", "Division 1 North"),
            "HISTORICAL_NAME": ("Division 1 Norra",),
        },
        _WIKI + "Ettan_Fotboll",
    ),
    CuratedCompetition(
        "Sweden",
        ("Ettan Södra", "Ettan Soedra", "Ettan - Södra", "Division 1 Södra"),
        {
            "MULTILINGUAL": ("Ettan South", "Division 1 South"),
            "HISTORICAL_NAME": ("Division 1 Södra",),
        },
        _WIKI + "Ettan_Fotboll",
    ),
    CuratedCompetition(
        "Spain",
        ("Segunda División", "LaLiga2", "La Liga 2"),
        {
            "HISTORICAL_NAME": ("Segunda División",),
            "PROVIDER_LABEL": ("LaLiga2", "La Liga 2"),
            "SPONSOR_NAME": ("LaLiga Hypermotion", "LaLiga SmartBank"),
        },
        _WIKI + "Segunda_Divisi%C3%B3n",
        "es",
    ),
    CuratedCompetition(
        "Netherlands",
        ("Eerste Divisie", "Keuken Kampioen Divisie"),
        {
            "MULTILINGUAL": ("Eerste Divisie",),
            "SPONSOR_NAME": ("Keuken Kampioen Divisie", "Jupiler League"),
        },
        _WIKI + "Eerste_Divisie",
        "nl",
    ),
    CuratedCompetition(
        "Denmark",
        ("1. Division", "1st Division"),
        {"SPONSOR_NAME": ("NordicBet Liga", "Betinia Liga")},
        _WIKI + "Danish_1st_Division",
    ),
    CuratedCompetition(
        "Norway",
        ("1. Divisjon", "OBOS-ligaen", "1. Division"),
        {
            "MULTILINGUAL": ("First Division", "1. Division"),
            "SPONSOR_NAME": ("OBOS-ligaen", "Adeccoligaen"),
        },
        _WIKI + "Norwegian_First_Division",
    ),
    CuratedCompetition(
        "Greece",
        ("Super League 1", "Super League"),
        {
            "RENAME": ("Super League 1",),
            "PROVIDER_LABEL": ("Super League",),
            "SPONSOR_NAME": ("Stoiximan Super League",),
        },
        _WIKI + "Super_League_Greece",
    ),
    CuratedCompetition(
        "Algeria",
        ("Ligue 1", "Ligue Professionnelle 1"),
        {
            "PROVIDER_LABEL": ("Ligue 1", "Ligue Professionnelle 1"),
            "HISTORICAL_NAME": ("Championnat National 1",),
            "SPONSOR_NAME": ("Ligue Professionnelle 1 Mobilis",),
        },
        _WIKI + "Algerian_Ligue_Professionnelle_1",
        "fr",
    ),
    CuratedCompetition(
        "South Africa",
        ("Premiership", "Premier Soccer League", "PSL"),
        {
            "PROVIDER_LABEL": ("Premier Soccer League", "Premiership"),
            "ABBREVIATION": ("PSL",),
            "SPONSOR_NAME": ("Betway Premiership", "DStv Premiership", "ABSA Premiership"),
        },
        "https://psl.co.za/content/125534",
    ),
    CuratedCompetition(
        "Thailand",
        ("Thai League 1", "Thai League"),
        {
            "RENAME": ("Thai League 1",),
            "PROVIDER_LABEL": ("Thai League",),
            "HISTORICAL_NAME": ("Thai Premier League",),
        },
        _WIKI + "Thai_League_1",
    ),
    CuratedCompetition(
        "Japan",
        ("J3 League", "J. League 3"),
        {
            "PROVIDER_LABEL": ("J3 League", "J. League 3"),
            "SPONSOR_NAME": ("Meiji Yasuda J3 League",),
        },
        _WIKI + "J3_League",
    ),
    CuratedCompetition(
        "USA",
        ("Major League Soccer", "MLS"),
        {"ABBREVIATION": ("MLS",), "PROVIDER_LABEL": ("Major League Soccer",)},
        _WIKI + "Major_League_Soccer",
    ),
    CuratedCompetition(
        "Spain",
        ("La Liga", "LaLiga", "Primera División"),
        {"PROVIDER_LABEL": ("LaLiga", "La Liga"), "HISTORICAL_NAME": ("Primera División",)},
        _WIKI + "La_Liga",
        "es",
    ),
    CuratedCompetition(
        "Wales",
        ("Welsh Cup", "FAW Welsh Cup"),
        {"PROVIDER_LABEL": ("FAW Welsh Cup", "Welsh Cup")},
        _WIKI + "Welsh_Cup",
    ),
    CuratedCompetition(
        "Bulgaria",
        ("Bulgarian Cup", "Cup"),
        {"PROVIDER_LABEL": ("Bulgarian Cup", "Cup")},
        _WIKI + "Bulgarian_Cup",
    ),
    CuratedCompetition(
        "Georgia",
        ("Georgian Cup", "David Kipiani Cup"),
        {"HISTORICAL_NAME": ("David Kipiani Cup",), "PROVIDER_LABEL": ("Georgian Cup",)},
        _WIKI + "Georgian_Cup",
    ),
    CuratedCompetition(
        "Romania",
        ("Liga III - Serie 4", "Liga 3 - Seria 4"),
        {"MULTILINGUAL": ("Liga III - Serie 4", "Liga 3 - Seria 4")},
        _WIKI + "Liga_III",
        "ro",
    ),
    CuratedCompetition(
        "England",
        ("League Cup", "EFL Cup"),
        {
            "PROVIDER_LABEL": ("EFL Cup",),
            "SPONSOR_NAME": ("Carabao Cup",),
        },
        _WIKI + "EFL_Cup",
    ),
    CuratedCompetition(
        "Switzerland",
        ("Super League",),
        {"SPONSOR_NAME": ("Brack Super League", "Credit Suisse Super League")},
        _WIKI + "Swiss_Super_League",
    ),
    CuratedCompetition(
        "Switzerland",
        ("Challenge League",),
        {"SPONSOR_NAME": ("dieci Challenge League",)},
        _WIKI + "Swiss_Challenge_League",
    ),
    CuratedCompetition(
        "Uruguay",
        ("Primera División", "Liga AUF Uruguaya"),
        {"RENAME": ("Liga AUF", "Liga AUF Uruguaya")},
        _WIKI + "Uruguayan_Primera_Divisi%C3%B3n",
    ),
    CuratedCompetition(
        "England",
        ("Women's Championship", "WSL 2"),
        {"RENAME": ("WSL 2", "Women's Super League 2", "English WSL 2")},
        _WIKI + "Women%27s_Championship_(England)",
    ),
    CuratedCompetition(
        "Germany",
        ("2. Bundesliga",),
        {"PROVIDER_LABEL": ("Bundesliga Zwei", "German Bundesliga Zwei")},
        _WIKI + "2._Bundesliga",
    ),
    CuratedCompetition(
        "Germany",
        ("3. Liga",),
        {"PROVIDER_LABEL": ("3rd Liga", "German 3rd Liga")},
        _WIKI + "3._Liga",
    ),
    CuratedCompetition(
        "Mexico",
        ("Liga MX",),
        {"PROVIDER_LABEL": ("Mexican Primera",)},
        _WIKI + "Liga_MX",
    ),
    CuratedCompetition(
        "England",
        ("Championship",),
        {"PROVIDER_LABEL": ("English Football League - Championship",)},
        _WIKI + "EFL_Championship",
    ),
    CuratedCompetition(
        "England",
        ("League One",),
        {"PROVIDER_LABEL": ("English Football League - League One",)},
        _WIKI + "EFL_League_One",
    ),
    CuratedCompetition(
        "England",
        ("League Two",),
        {"PROVIDER_LABEL": ("English Football League - League Two",)},
        _WIKI + "EFL_League_Two",
    ),
    CuratedCompetition(
        "USA",
        ("Major League Soccer",),
        {"PROVIDER_LABEL": ("US Major League Soccer",)},
        _WIKI + "Major_League_Soccer",
    ),
    CuratedCompetition(
        "Chile",
        ("Primera División",),
        {"PROVIDER_LABEL": ("Chile Primera",)},
        _WIKI + "Chilean_Primera_Divisi%C3%B3n",
    ),
    CuratedCompetition(
        "Hungary",
        ("NB I",),
        {"PROVIDER_LABEL": ("Hungarian Liga NB I",)},
        _WIKI + "Nemzeti_Bajnoks%C3%A1g_I",
    ),
    CuratedCompetition(
        "Croatia",
        ("HNL",),
        {"PROVIDER_LABEL": ("Croatia Prva HNL",)},
        _WIKI + "Croatian_Football_League",
    ),
    CuratedCompetition(
        "Saudi Arabia",
        ("Pro League",),
        {"PROVIDER_LABEL": ("Saudi Arabian League",)},
        _WIKI + "Saudi_Pro_League",
    ),
    CuratedCompetition(
        "United Arab Emirates",
        ("Pro League",),
        {"PROVIDER_LABEL": ("UAE Pro League",)},
        _WIKI + "UAE_Pro_League",
    ),
    CuratedCompetition(
        "South Korea",
        ("K League 1",),
        {"PROVIDER_LABEL": ("Korean K-League 1",)},
        _WIKI + "K_League_1",
    ),
    CuratedCompetition(
        "South Korea",
        ("K League 2",),
        {"PROVIDER_LABEL": ("Korean K-League 2",)},
        _WIKI + "K_League_2",
    ),
    CuratedCompetition(
        "Australia",
        ("A-League",),
        {"PROVIDER_LABEL": ("Australian A-League Men",)},
        _WIKI + "A-League_Men",
    ),
    CuratedCompetition(
        "Ireland",
        ("Premier Division",),
        {"PROVIDER_LABEL": ("Irish Premier League",)},
        _WIKI + "League_of_Ireland_Premier_Division",
    ),
    CuratedCompetition(
        "Switzerland",
        ("Challenge League",),
        {"SPONSOR_NAME": ("dieci Challenge League",)},
        _WIKI + "Swiss_Challenge_League",
    ),
    CuratedCompetition(
        "Armenia",
        ("Premier League",),
        {"PROVIDER_LABEL": ("Armenian Premier League",)},
        _WIKI + "Armenian_Premier_League",
    ),
    CuratedCompetition(
        "China",
        ("Super League",),
        {"PROVIDER_LABEL": ("Chinese Super League",)},
        _WIKI + "Chinese_Super_League",
    ),
)


@dataclass(frozen=True, slots=True)
class Root:
    """A verified canonical competition no redirect points away from."""

    competition_id: UUID
    name: str
    country: str
    slug: str
    competition_type: str
    division: int | None
    synced: bool


_ROOTS = """
SELECT c.competition_id,c.name,COALESCE(c.geographic_scope,c.country,''),
       c.competition_type,c.division,
       EXISTS (SELECT 1 FROM football.competition_provider_mappings m
               WHERE m.competition_id=c.competition_id AND m.valid_to IS NULL)
FROM football.product_competitions c
WHERE c.metadata_status='VERIFIED' AND NOT football.product_competition_retired(c.competition_id)
  AND football.product_competition_root(c.competition_id)=c.competition_id
"""


def load_roots(connection: Connection[Any]) -> dict[UUID, Root]:
    roots = {}
    for identifier, name, country, kind, division, synced in connection.execute(_ROOTS).fetchall():
        normalized = normalize_canonical_competition("", name, country)
        slug = country_slug(normalized.geographic_scope or country)
        roots[identifier] = Root(
            identifier, normalized.name, country, slug, kind, division, bool(synced)
        )
    return roots


@dataclass(slots=True)
class CompetitionAliases:
    """Active aliases by country and stored name, each resolved to its current root."""

    entries: dict[tuple[str, str], dict[str, UUID]] = field(default_factory=dict)

    @classmethod
    def load(cls, connection: Connection[Any]) -> CompetitionAliases:
        aliases = cls()
        has_table = connection.execute(
            "SELECT to_regclass('football.canonical_competition_aliases') IS NOT NULL"
        ).fetchone()
        if not (has_table and has_table[0]):
            return aliases
        for country, name, provider, root in connection.execute(
            """SELECT country_key,normalized_name,coalesce(provider_code,''),
                      football.product_competition_root(competition_id)
               FROM football.canonical_competition_aliases WHERE active"""
        ).fetchall():
            aliases.entries.setdefault((country, name), {})[provider] = root
        return aliases

    def roots(self, name: str | None, country: str, provider: str | None = None) -> set[UUID]:
        """Competitions this printed name is a verified alias of, in this country. More
        than one means the aliases disagree and the name decides nothing."""
        found = set()
        for key in competition_alias_keys(name, country):
            for owner, root in self.entries.get((country, key), {}).items():
                if owner in {"", provider}:
                    found.add(root)
        return found

    def names(self) -> dict[UUID, set[str]]:
        """Names any source may print, per competition."""
        found: dict[UUID, set[str]] = defaultdict(set)
        for (_, name), owners in self.entries.items():
            if "" in owners:
                found[owners[""]].add(name)
        return found


def _carries(root: Root, names: Iterable[str]) -> bool:
    own = competition_name_variants(root.name, root.slug)
    return any(
        names_agree(a, b)
        for name in names
        for a in competition_name_variants(name, root.slug)
        for b in own
    )


def _named_root(roots: Iterable[Root], slug: str, names: Iterable[str]) -> Root | None:
    """The one competition of a country carrying any of the names. A live synced
    competition wins over unsynced historical copies of it."""
    spelled = tuple(names)
    found = [root for root in roots if root.slug == slug and _carries(root, spelled)]
    live = [root for root in found if root.synced]
    candidates = live or found
    return candidates[0] if len(candidates) == 1 else None


def register_competition_alias(
    connection: Connection[Any],
    root: Root,
    roots: Iterable[Root],
    alias_name: str,
    *,
    kind: str,
    confidence: str,
    provenance: str,
    evidence: Mapping[str, Any],
    language: str | None = None,
    provider_code: str | None = None,
) -> Outcome:
    """Attach one verified name to a competition, or say why it cannot be."""
    cleaned = strip_stage_suffix(normalize_canonical_competition("", alias_name).name)
    key = competition_alias_key(cleaned)
    if not key or competition_markers(cleaned) != competition_markers(root.name):
        return "INELIGIBLE"
    # Another live competition of the country already prints this exact name.
    if any(
        other.competition_id != root.competition_id
        and other.synced
        and other.slug == root.slug
        and competition_alias_key(other.name) == key
        for other in roots
    ):
        return "CONFLICT"
    row = connection.execute(
        """INSERT INTO football.canonical_competition_aliases (
               competition_id,alias_name,normalized_name,country_key,language,alias_kind,
               provider_code,confidence,provenance,evidence,recorded_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (country_key,normalized_name,coalesce(provider_code,'')) WHERE active
           DO NOTHING RETURNING alias_id""",
        (
            root.competition_id,
            cleaned,
            key,
            root.slug,
            language,
            kind,
            provider_code,
            confidence,
            provenance,
            Jsonb(dict(evidence)),
            RECORDED_BY,
        ),
    ).fetchone()
    if row is not None:
        return "REGISTERED"
    holder = connection.execute(
        """SELECT football.product_competition_root(competition_id)
           FROM football.canonical_competition_aliases
           WHERE active AND country_key=%s AND normalized_name=%s
             AND coalesce(provider_code,'')=coalesce(%s,'')""",
        (root.slug, key, provider_code),
    ).fetchone()
    return "KNOWN" if holder and holder[0] == root.competition_id else "CONFLICT"


def _seed_curated(connection: Connection[Any], roots: Mapping[UUID, Root]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for item in CURATED_COMPETITION_ALIASES:
        root = _named_root(roots.values(), country_slug(item.country), item.names)
        if root is None:
            counts["competition_not_unique_or_absent"] += 1
            continue
        for kind, names in item.aliases.items():
            for name in names:
                outcome = register_competition_alias(
                    connection,
                    root,
                    roots.values(),
                    name,
                    kind=kind,
                    confidence="CONFIRMED",
                    provenance=item.source,
                    evidence={"seed": "CURATED_COMPETITION_ALIASES", "source_url": item.source},
                    language=item.language if kind == "MULTILINGUAL" else None,
                )
                counts[outcome.lower()] += 1
    return dict(counts)


# The name each provider lists under its whole-competition trusted mapping.
_PROVIDER_NAMES = """
SELECT p.code,m.provider_competition_id,m.id,a.provider_competition_name,
       football.product_competition_root(m.competition_id)
FROM football.competition_provider_mappings m
JOIN football.providers p ON p.id=m.provider_id
JOIN football.product_provider_competition_alignments a
  ON a.provider_code=p.code AND a.provider_competition_id=m.provider_competition_id
WHERE m.valid_to IS NULL AND m.mapping_confidence=1 AND m.provider_competition_scope=''
  AND a.status='ALIGNED' AND btrim(coalesce(a.provider_competition_name,''))<>''
  AND football.product_mapping_trusted('competition',m.id,m.competition_id)
ORDER BY p.code,m.provider_competition_id
"""


def _learn_provider_names(
    connection: Connection[Any], roots: Mapping[UUID, Root]
) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for provider, native, mapping, name, root_id in connection.execute(_PROVIDER_NAMES).fetchall():
        root = roots.get(root_id)
        if root is None or competition_alias_key(name) == competition_alias_key(root.name):
            continue
        outcome = register_competition_alias(
            connection,
            root,
            roots.values(),
            name,
            kind="PROVIDER_LABEL",
            confidence="CORROBORATED",
            provenance=f"trusted {provider} competition mapping",
            evidence={
                "provider": provider,
                "provider_competition_id": native,
                "mapping_id": str(mapping),
                "provider_name": name,
            },
        )
        counts[outcome.lower()] += 1
    return dict(counts)


# Every pick tied to a verified fixture by its native ID or by both exact team names.
# The label decided neither, so agreement across fixtures is evidence about the label.
_EXTERNAL_LABELS = """
SELECT ep.source_code,ep.competition_text,football.product_competition_root(f.competition_id),
       count(DISTINCT f.fixture_id),count(DISTINCT ep.prediction_date),
       (array_agg(DISTINCT f.fixture_id::text ORDER BY f.fixture_id::text))[1:5]
FROM football.external_prediction_effective ep
JOIN football.product_fixtures f ON f.fixture_id=ep.effective_fixture_id
LEFT JOIN football.external_prediction_context_current context USING (prediction_id)
WHERE f.identity_status='VERIFIED' AND btrim(coalesce(ep.competition_text,''))<>''
  AND (ep.effective_match_status='MATCHED' OR EXISTS (
        SELECT 1 FROM jsonb_array_elements(context.evidence->'candidates') candidate
        WHERE candidate->>'effective_fixture_id'=f.fixture_id::text
          AND candidate->>'home_rule'='EXACT' AND candidate->>'away_rule'='EXACT'
          AND candidate->>'orientation'='HOME_AWAY'
          AND candidate->>'date_relation' IN ('EXACT_KICKOFF','SAME_DAY')
          AND NOT candidate ? 'home_alias_provenance'
          AND NOT candidate ? 'away_alias_provenance'
          AND candidate->>'competition_relation'<>'CONFLICT'))
GROUP BY 1,2,3
"""


def _learn_external_labels(
    connection: Connection[Any], roots: Mapping[UUID, Root]
) -> dict[str, int]:
    """Learn what a source calls a competition from picks whose teams proved the fixture.

    Every proven fixture under a label must be in one competition. A learned label that
    later names a second competition is retired, so it stops deciding anything.
    """
    counts: dict[str, int] = defaultdict(int)
    labels: dict[tuple[str, str], dict[UUID, list[Any]]] = defaultdict(dict)
    for source, text, root_id, fixtures, days, sample in connection.execute(
        _EXTERNAL_LABELS
    ).fetchall():
        labels[(source, text)][root_id] = [fixtures, days, sample]
    countries = frozenset(country_key(root.country) for root in roots.values())
    for (source, text), found in sorted(labels.items(), key=lambda item: item[0]):
        if len(found) > 1:
            counts["retired"] += _retire_label(connection, source, text, found)
            counts["ambiguous_label"] += 1
            continue
        ((root_id, (fixtures, days, sample)),) = found.items()
        root = roots.get(root_id)
        if root is None or fixtures < MIN_LABEL_FIXTURES or days < MIN_LABEL_DAYS:
            counts["insufficient_evidence"] += 1
            continue
        context = competition_context(text, countries)
        relation = competition_relation(
            context,
            name=root.name,
            country=root.country,
            competition_type=root.competition_type,
            division=root.division,
        )
        if relation == "CONFLICT" or not context.known:
            counts["ineligible"] += 1
            continue
        outcome = register_competition_alias(
            connection,
            root,
            roots.values(),
            # The source's country prefix is not part of the competition's name.
            " ".join(context.name) if context.country and context.name else text,
            kind="PROVIDER_LABEL",
            confidence="CORROBORATED",
            provenance=f"{source} picks proven by native ID or both exact teams",
            evidence={
                "source_code": source,
                "label": text,
                "fixtures": fixtures,
                "days": days,
                "sample_fixture_ids": sample,
            },
            provider_code=source,
        )
        counts[outcome.lower()] += 1
    return dict(counts)


def _retire_label(
    connection: Connection[Any], source: str, text: str, found: Mapping[UUID, Any]
) -> int:
    return connection.execute(
        """UPDATE football.canonical_competition_aliases
           SET active=false,retired_at=clock_timestamp(),
               retirement_reason='label also names competitions '||%s
           WHERE active AND provider_code=%s AND evidence->>'label'=%s AND recorded_by=%s""",
        (", ".join(sorted(map(str, found))), source, text, RECORDED_BY),
    ).rowcount


# Both sides of every pick tied to its fixture by a native ID: the names were not compared.
_EXTERNAL_TEAMS = """
SELECT ep.source_code,side.printed,
       football.product_team_merge_at(side.team_id,statement_timestamp()) AS team,
       football.product_competition_root(f.competition_id) AS competition,
       count(DISTINCT f.fixture_id),
       (array_agg(DISTINCT f.fixture_id::text ORDER BY f.fixture_id::text))[1:5]
FROM football.external_prediction_effective ep
JOIN football.product_fixtures f ON f.fixture_id=ep.effective_fixture_id
CROSS JOIN LATERAL (VALUES (ep.home_team_text,f.home_team_id),
                           (ep.away_team_text,f.away_team_id)) side(printed,team_id)
WHERE f.identity_status='VERIFIED' AND ep.effective_match_status='MATCHED'
GROUP BY 1,2,3,4
"""


def _learn_external_teams(
    connection: Connection[Any], known: Mapping[str, tuple[UUID, ...]]
) -> dict[str, int]:
    """Learn a source's spelling of a club from picks their native ID tied to fixtures,
    in each competition that has enough of them."""
    counts: dict[str, int] = defaultdict(int)
    printed: dict[tuple[str, str], dict[UUID, dict[UUID, tuple[int, list[str]]]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    for source, text, team, competition, fixtures, sample in connection.execute(
        _EXTERNAL_TEAMS
    ).fetchall():
        printed[(source, text)][team][competition] = (fixtures, sample)
    names = {
        row[0]: row[1]
        for row in connection.execute("SELECT team_id,name FROM football.product_teams").fetchall()
    }
    for (source, text), found in sorted(printed.items(), key=lambda item: item[0]):
        normalized = normalize_team_name(text)
        if len(found) != 1 or not normalized:
            counts["ambiguous"] += 1
            continue
        ((team, competitions),) = found.items()
        owners = known.get(normalized, ())
        if owners:
            # Already this club's name, or another club's: nothing to learn either way.
            counts["known" if owners == (team,) else "conflict"] += 1
            continue
        own, spelled = name_form(names.get(team, "")), name_form(text)
        proven = {
            competition: proof
            for competition, proof in competitions.items()
            if proof[0] >= MIN_TEAM_FIXTURES
        }
        if not proven or own.markers != spelled.markers:
            counts["insufficient_evidence"] += 1
            continue
        if match_name(spelled, own) == "EXACT":
            counts["known"] += 1
            continue
        with connection.cursor(row_factory=dict_row) as cursor:
            for competition, (fixtures, sample) in sorted(
                proven.items(), key=lambda item: str(item[0])
            ):
                register_canonical_team_alias(
                    cursor,
                    team_id=team,
                    alias_name=text,
                    alias_kind="PROVIDER_LABEL",
                    confidence="CORROBORATED",
                    provenance=f"{source} picks tied to this team's fixtures by native ID",
                    recorded_by=RECORDED_BY,
                    provider_code=source,
                    competition_id=competition,
                    evidence={"source_code": source, "fixtures": fixtures, "sample": sample},
                )
        counts["registered"] += 1
    return dict(counts)


def refresh_identity_aliases(connection: Connection[Any]) -> dict[str, Any]:
    """Register every name the current evidence proves. Repeating it changes nothing
    until new evidence arrives; new aliases requeue the predictions they can resolve."""
    with connection.transaction():
        lock = connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))", (RECORDED_BY,)
        ).fetchone()
        if lock is None or not lock[0]:
            return {"skipped": "CONCURRENT_PASS"}
        roots = load_roots(connection)
        with connection.cursor(row_factory=dict_row) as cursor:
            curated_teams = seed_confirmed_canonical_aliases(cursor, recorded_by=RECORDED_BY)
            known = load_known_team_index(cursor)
        return {
            "curated_competitions": _seed_curated(connection, roots),
            "curated_teams": curated_teams,
            "provider_names": _learn_provider_names(connection, roots),
            "external_labels": _learn_external_labels(connection, roots),
            "external_teams": _learn_external_teams(connection, known),
        }
