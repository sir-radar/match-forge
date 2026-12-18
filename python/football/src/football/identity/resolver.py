"""Canonical team, competition and season of a stored or provider identity.

The one read path for identity in MatchForge. It reads only decisions already
recorded: provider mappings (with operator corrections), provider aliases, team
merges, competition redirects and season redirects. It never compares names and
never writes, so it is safe on any read path.

A competition and its seasons stay separate: a competition resolves through
competition redirects, a season row through season redirects, and neither stands
for the other. Teams resolve to the team, never to the club: a club's women's,
youth and reserve sides are different teams.

Results are cached per resolver. Create one per unit of work (a sync run, a
transaction, a request); a resolver never outlives the decisions it read, so a
later merge or reversal is seen by the next one.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from psycopg import Connection, Cursor
from psycopg.rows import tuple_row

from football.identity.decisions import Basis, Decision, Outcome
from football.identity.names import normalize_team_name, team_category

# Bindings an operator made or corrected; a sync never replaces them.
OPERATOR_METHODS = frozenset({"manual"})
_TEAM_BINDINGS_SQL = """SELECT DISTINCT ON (m.provider_team_id)
       m.provider_team_id, m.id, m.team_id, m.effective_team_id,
       football.product_team_merge_at(
           m.effective_team_id, coalesce(%(at)s::timestamptz, statement_timestamp())),
       m.mapping_method, m.mapping_confidence,
       football.product_mapping_trusted('team', m.id, m.effective_team_id)
FROM football.product_effective_team_mappings m
JOIN football.providers p ON p.id = m.provider_id
WHERE p.code = %(provider)s AND m.provider_team_id = ANY(%(natives)s) AND m.valid_to IS NULL
ORDER BY m.provider_team_id, m.mapping_confidence DESC, m.first_seen_at"""
# Every identity of each team: itself, the team it is merged into, and every team merged
# into that one, with their stored names and provider aliases.
_TEAM_NAMES_SQL = """WITH wanted AS (
    SELECT t, football.product_team_merge_at(t, statement_timestamp()) AS root
    FROM unnest(%s::uuid[]) t
), members AS (
    SELECT t, t AS member FROM wanted
    UNION SELECT t, root FROM wanted
    UNION SELECT w.t, d.absorbed_team_id FROM wanted w
    JOIN football.product_team_merge_decisions d ON d.survivor_team_id = w.root
    WHERE football.product_team_merge_at(d.absorbed_team_id, statement_timestamp()) = w.root
), aliases AS (
    -- Each member's own aliases and those of provider teams an admission moved to it;
    -- an alias counts for the team its provider team is now (identity corrections),
    -- as product_effective_team_aliases decides, through indexed lookups.
    SELECT m.t, m.member, a.* FROM members m
    JOIN football.product_team_aliases a ON a.team_id = m.member
    UNION
    SELECT m.t, m.member, a.* FROM members m
    JOIN football.product_identity_admissions ad
      ON ad.entity_type = 'team' AND ad.canonical_id = m.member
    JOIN football.team_provider_mappings tm ON tm.id = ad.mapping_id AND tm.valid_to IS NULL
    JOIN football.providers p ON p.id = tm.provider_id
    JOIN football.product_team_aliases a
      ON a.provider_code = p.code AND a.provider_team_id = tm.provider_team_id
)
SELECT m.t, pt.name, ''::text AS alias_category, ''::text AS team_name
FROM members m JOIN football.product_teams pt ON pt.team_id = m.member
UNION
SELECT a.t, a.normalized_name, ''::text AS alias_category, ''::text AS team_name
FROM aliases a
LEFT JOIN football.providers p ON p.code = a.provider_code
LEFT JOIN football.team_provider_mappings tm
  ON tm.provider_id = p.id AND tm.provider_team_id = a.provider_team_id AND tm.valid_to IS NULL
WHERE COALESCE(football.product_team_identity_at(tm.id, statement_timestamp()), tm.team_id,
               a.team_id) = a.member
UNION
SELECT m.t, c.alias_name, coalesce(c.team_category, ''), pt.name
FROM members m
JOIN football.canonical_team_aliases c ON c.team_id = m.member
JOIN football.product_teams pt ON pt.team_id = m.member
WHERE c.active
  AND c.scope = 'GLOBAL'
  AND (c.valid_from IS NULL OR c.valid_from <= CURRENT_DATE)
  AND (c.valid_to IS NULL OR c.valid_to >= CURRENT_DATE)"""
_CANONICAL_TEAM_ALIASES_SQL = """WITH wanted AS (
    SELECT t, football.product_team_merge_at(t, statement_timestamp()) AS root
    FROM unnest(%s::uuid[]) t
), members AS (
    SELECT t, t AS member FROM wanted
    UNION SELECT t, root FROM wanted
    UNION SELECT w.t, d.absorbed_team_id FROM wanted w
    JOIN football.product_team_merge_decisions d ON d.survivor_team_id = w.root
    WHERE football.product_team_merge_at(d.absorbed_team_id, statement_timestamp()) = w.root
)
SELECT m.t, c.alias_name, coalesce(c.country, ''), c.competition_id,
       coalesce(c.team_category, ''), c.scope, pt.name, coalesce(c.provider_code, '')
FROM members m
JOIN football.canonical_team_aliases c ON c.team_id = m.member
JOIN football.product_teams pt ON pt.team_id = m.member
WHERE c.active
  AND (c.valid_from IS NULL OR c.valid_from <= CURRENT_DATE)
  AND (c.valid_to IS NULL OR c.valid_to >= CURRENT_DATE)"""
_TEAM_ALIAS_SQL = """SELECT football.product_team_merge_at(
           team_id, coalesce(%(at)s::timestamptz, statement_timestamp())), team_id
FROM football.product_team_aliases
WHERE provider_code = %(provider)s AND provider_team_id = %(native)s"""
_COMPETITION_BINDINGS_SQL = """SELECT m.id, m.competition_id,
       football.product_competition_root(m.competition_id), m.provider_competition_scope,
       m.mapping_method, m.mapping_confidence,
       football.product_mapping_trusted('competition', m.id, m.competition_id)
FROM football.competition_provider_mappings m
JOIN football.providers p ON p.id = m.provider_id
WHERE p.code = %(provider)s AND m.provider_competition_id = %(native)s
  AND m.valid_to IS NULL
  AND (%(scope)s::text IS NULL OR m.provider_competition_scope IN ('', %(scope)s))
ORDER BY m.mapping_confidence DESC, m.first_seen_at, m.id"""


@dataclass(frozen=True)
class TeamBinding:
    """A provider team ID's mapping in force.

    ``effective_team_id`` is the team the mapping binds after identity corrections: what
    a new fixture row stores, so reversing a later merge still restores it.
    ``canonical_id`` is that team through merges in force: what comparisons use.
    """

    native_id: str
    mapping_id: UUID
    team_id: UUID
    effective_team_id: UUID
    canonical_id: UUID
    method: str
    confidence: float
    trusted: bool

    @property
    def full(self) -> bool:
        """Full confidence and admitted: what ingestion may act on."""
        return self.confidence == 1 and self.trusted

    @property
    def operator(self) -> bool:
        return self.method in OPERATOR_METHODS or self.effective_team_id != self.team_id

    def decision(self, provider: str) -> Decision:
        return Decision(
            "team",
            f"{provider}:{self.native_id}",
            Outcome.CONFIRMED if self.operator else Outcome.RESOLVED,
            self.canonical_id,
            Basis.ADMIN_DECISION if self.operator else Basis.PROVIDER_MAPPING,
            evidence={
                "mapping_id": str(self.mapping_id),
                "mapped_team_id": str(self.team_id),
                "effective_team_id": str(self.effective_team_id),
                "mapping_method": self.method,
                "mapping_confidence": self.confidence,
                "trusted": self.trusted,
            },
        )


@dataclass(frozen=True)
class CompetitionBinding:
    """One mapping in force of a provider competition ID (one per scope it carries)."""

    mapping_id: UUID
    competition_id: UUID
    canonical_id: UUID
    scope: str
    method: str
    confidence: float
    trusted: bool

    @property
    def full(self) -> bool:
        return self.confidence == 1 and self.trusted


_ALIAS_ENTRY_JSON = """jsonb_build_object(
                   'name', a.alias_name, 'provider_code', a.provider_code,
                   'alias_kind', a.alias_kind, 'provenance', a.provenance,
                   'confidence', a.confidence, 'valid_from', a.valid_from,
                   'valid_to', a.valid_to, 'scope', a.scope, 'country', a.country,
                   'team_category', a.team_category,
                   'competition_id', football.product_competition_root(a.competition_id),
                   'club', (SELECT jsonb_agg(DISTINCT football.product_team_merge_at(
                                club.team_id, statement_timestamp()))
                            FROM unnest(a.same_club_team_ids || a.team_id) club(team_id))
               )"""


def _active_alias_row_allowed(
    alias_cat: str,
    pt_name: str,
    scope: str,
    comp_id: UUID | None,
    ctry: str,
    *,
    norm_cat: str | None,
    norm_country: str | None,
    competition_id: UUID | None,
    include_competition_scoped: bool,
) -> bool:
    if alias_cat and pt_name and not _alias_category_matches(alias_cat, pt_name):
        return False
    if norm_cat is not None and alias_cat and alias_cat.casefold().strip() != norm_cat:
        return False
    if scope == "COMPETITION":
        if competition_id is not None:
            return comp_id == competition_id
        return include_competition_scoped
    if scope == "COUNTRY" and norm_country is not None:
        return ctry.casefold().strip() == norm_country
    return True


def _canonical_alias_matches_scope(
    alias_country: str,
    comp_id: UUID | None,
    scope: str,
    alias_provider: str,
    *,
    norm_country: str | None,
    competition_id: UUID | None,
    norm_provider: str | None,
) -> bool:
    if (
        alias_provider
        and norm_provider is not None
        and alias_provider.casefold().strip() != norm_provider
    ):
        return False
    if scope == "COMPETITION":
        return competition_id is not None and comp_id == competition_id
    if scope == "COUNTRY":
        return norm_country is not None and alias_country.casefold().strip() == norm_country
    return scope == "GLOBAL"


class IdentityResolver:
    def __init__(self, connection: Connection[Any]) -> None:
        self._connection = connection
        self._teams: dict[tuple[UUID, datetime | None], UUID] = {}
        self._competitions: dict[UUID, UUID] = {}
        self._seasons: dict[UUID, UUID] = {}
        self._team_names: dict[UUID, frozenset[str]] = {}
        self._canonical_team_aliases: dict[
            UUID, tuple[tuple[str, str, UUID | None, str, str, str], ...]
        ] = {}
        self._team_bindings: dict[tuple[str, datetime | None], dict[str, TeamBinding | None]] = {}
        self._competition_bindings: dict[
            tuple[str, str, str | None], tuple[CompetitionBinding, ...]
        ] = {}

    # --- stored identities --------------------------------------------------------

    def _execute(self, query: str, params: Any = None) -> Cursor[tuple[Any, ...]]:
        """Run on the caller's connection with tuple rows, whatever its row factory."""
        return self._connection.cursor(row_factory=tuple_row).execute(query, params)

    def teams(self, team_ids: Iterable[UUID], at: datetime | None = None) -> dict[UUID, UUID]:
        """The team each ID stands for, through merges in force at ``at`` (now if None)."""
        ids = set(team_ids)
        missing = [team for team in ids if (team, at) not in self._teams]
        if missing:
            resolved: dict[UUID, UUID] = {}
            for team, root in self._execute(
                """SELECT t, football.product_team_merge_at(t, coalesce(%s, statement_timestamp()))
                   FROM unnest(%s::uuid[]) t""",
                (at, missing),
            ):
                resolved[team] = root
            self._apply_consolidation_redirects("TEAM", resolved)
            for team, root in resolved.items():
                self._teams[(team, at)] = root
        return {team: self._teams[(team, at)] for team in ids}

    def _apply_consolidation_redirects(self, entity_type: str, resolved: dict[UUID, UUID]) -> None:
        if not resolved:
            return
        has_table = self._execute(
            "SELECT to_regclass('football.canonical_identity_consolidations') IS NOT NULL"
        ).fetchone()
        if not has_table or not has_table[0]:
            return
        redirects = self._fetch_consolidation_map(entity_type, set(resolved.values()))
        if not redirects:
            return
        for key, cur in list(resolved.items()):
            seen: set[UUID] = set()
            while cur in redirects and cur not in seen:
                seen.add(cur)
                cur = redirects[cur]
            resolved[key] = cur

    def _fetch_consolidation_map(
        self, entity_type: str, initial_ids: set[UUID]
    ) -> dict[UUID, UUID]:
        pending = set(initial_ids)
        redirects: dict[UUID, UUID] = {}
        while pending:
            rows = self._execute(
                """
                SELECT deleted_canonical_id, surviving_canonical_id
                FROM football.canonical_identity_consolidations
                WHERE entity_type = %s AND deleted_canonical_id = ANY(%s)
                """,
                (entity_type, list(pending)),
            ).fetchall()
            if not rows:
                break
            for deleted_id, survivor_id in rows:
                redirects[deleted_id] = survivor_id
            pending = {sid for _, sid in rows if sid not in redirects}
        return redirects

    def team_names(self, team_ids: Iterable[UUID]) -> dict[UUID, frozenset[str]]:
        """The names each team is known by, normalized (``normalize_team_name``).

        Every stored name and provider alias of every identity of the team as merges in
        force make it: the team, the team it is merged into, and every team merged into
        that one. A provider alias counts for the team its provider team is now, after
        identity corrections (``product_effective_team_aliases``).
        Names only propose candidates; they never decide that two identities
        are one team.
        """
        wanted = set(team_ids)
        missing = [team for team in wanted if team not in self._team_names]
        if missing:
            found: dict[UUID, set[str]] = {team: set() for team in missing}
            for team, name, alias_cat, pt_name in self._execute(_TEAM_NAMES_SQL, (missing,)):
                if alias_cat and pt_name and not _alias_category_matches(alias_cat, pt_name):
                    continue
                if name and (form := normalize_team_name(name)):
                    found[team].add(form)
            self._team_names.update({team: frozenset(names) for team, names in found.items()})
        return {team: self._team_names[team] for team in wanted}

    def canonical_team_aliases(
        self,
        team_ids: Iterable[UUID],
        *,
        country: str | None = None,
        competition_id: UUID | None = None,
        provider_code: str | None = None,
    ) -> dict[UUID, frozenset[str]]:
        """Active ``canonical_team_aliases`` for ``team_ids``, respecting scope & category."""
        wanted = set(team_ids)
        missing = [team for team in wanted if team not in self._canonical_team_aliases]
        if missing:
            grouped: dict[UUID, list[tuple[str, str, UUID | None, str, str, str]]] = {
                team: [] for team in missing
            }
            rows = self._execute(_CANONICAL_TEAM_ALIASES_SQL, (missing,))
            for (
                team,
                alias_name,
                alias_country,
                comp_id,
                alias_cat,
                scope,
                pt_name,
                alias_provider,
            ) in rows:
                if alias_cat and pt_name and not _alias_category_matches(alias_cat, pt_name):
                    continue
                if alias_name and (form := normalize_team_name(alias_name)):
                    grouped[team].append(
                        (form, alias_country, comp_id, alias_cat, scope, alias_provider)
                    )
            self._canonical_team_aliases.update(
                {team: tuple(entries) for team, entries in grouped.items()}
            )
        norm_country = country.casefold().strip() if country else None
        norm_provider = provider_code.casefold().strip() if provider_code else None
        return {
            team: frozenset(
                form
                for form, alias_country, comp_id, _cat, scope, alias_provider in (
                    self._canonical_team_aliases[team]
                )
                if _canonical_alias_matches_scope(
                    alias_country,
                    comp_id,
                    scope,
                    alias_provider,
                    norm_country=norm_country,
                    competition_id=competition_id,
                    norm_provider=norm_provider,
                )
            )
            for team in wanted
        }

    def active_canonical_alias_rows(
        self,
        *,
        normalized_names: Sequence[str] | None = None,
        as_of: date | None = None,
        country: str | None = None,
        competition_id: UUID | None = None,
        include_competition_scoped: bool = False,
        team_category: str | None = None,
    ) -> list[tuple[UUID, str, str, str]]:
        """Active canonical team aliases resolved through ``product_team_merge_at``.

        Enforces ``valid_from``/``valid_to``, ``scope``, and ``team_category`` rules.
        """
        effective_date = as_of or datetime.now(UTC).date()
        name_filter = ""
        params: list[Any] = [effective_date, effective_date]
        if normalized_names is not None:
            wanted = sorted({name for name in normalized_names if name})
            if not wanted:
                return []
            name_filter = " AND a.normalized_name = ANY(%s)"
            params.append(wanted)
        rows = self._execute(
            f"""SELECT football.product_team_merge_at(a.team_id, statement_timestamp()),
                       a.alias_name, a.normalized_name, COALESCE(a.country, ''),
                       a.scope, a.competition_id, COALESCE(a.team_category, ''),
                       COALESCE(pt.name, '')
                FROM football.canonical_team_aliases a
                LEFT JOIN football.product_teams pt
                  ON pt.team_id = football.product_team_merge_at(a.team_id, statement_timestamp())
                WHERE a.active
                  AND (a.valid_from IS NULL OR a.valid_from <= %s)
                  AND (a.valid_to IS NULL OR a.valid_to >= %s)
                  AND a.scope <> 'UNSCOPED'
                  {name_filter}""",
            tuple(params),
        )
        norm_country = country.casefold().strip() if country else None
        norm_cat = team_category.casefold().strip() if team_category else None
        results: list[tuple[UUID, str, str, str]] = []
        for tid, aname, nname, ctry, scope, comp_id, alias_cat, pt_name in rows:
            if _active_alias_row_allowed(
                alias_cat,
                pt_name,
                scope,
                comp_id,
                ctry,
                norm_cat=norm_cat,
                norm_country=norm_country,
                competition_id=competition_id,
                include_competition_scoped=include_competition_scoped,
            ):
                results.append((UUID(str(tid)), str(aname), str(nname), str(ctry)))
        return results

    def active_canonical_alias_entries(self, *, as_of: date | None = None) -> list[dict[str, Any]]:
        """Active canonical team alias entries with resolved competition and club roots."""
        effective_date = as_of or datetime.now(UTC).date()
        rows = self._execute(
            f"""SELECT {_ALIAS_ENTRY_JSON}
                FROM football.canonical_team_aliases a
                WHERE a.active
                  AND (a.valid_from IS NULL OR a.valid_from <= %s)
                  AND (a.valid_to IS NULL OR a.valid_to >= %s)
                  AND a.scope <> 'UNSCOPED'
                ORDER BY a.alias_id""",
            (effective_date, effective_date),
        )
        return [dict(row[0]) for row in rows if row[0] is not None]

    def canonical_alias_entries_for_teams(
        self, team_ids: Iterable[UUID], *, as_of: date | None = None
    ) -> dict[UUID, list[dict[str, Any]]]:
        """Each team's active reviewed alias entries across every team merged with it."""
        wanted = sorted(set(team_ids), key=str)
        if not wanted:
            return {}
        effective_date = as_of or datetime.now(UTC).date()
        rows = self._execute(
            f"""SELECT target.team_id,
                       jsonb_agg({_ALIAS_ENTRY_JSON}
                                 ORDER BY a.alias_name, coalesce(a.provider_code, ''), a.alias_id)
                           AS entries
                FROM unnest(%s::uuid[]) AS target(team_id)
                CROSS JOIN LATERAL unnest(football.product_team_merge_members_at(
                    football.product_team_merge_at(target.team_id, statement_timestamp()),
                    statement_timestamp()
                )) AS member(team_id)
                JOIN football.canonical_team_aliases a
                  ON a.team_id = member.team_id
                 AND a.active
                 AND (a.valid_from IS NULL OR a.valid_from <= %s)
                 AND (a.valid_to IS NULL OR a.valid_to >= %s)
                 AND a.scope <> 'UNSCOPED'
                GROUP BY target.team_id""",
            (wanted, effective_date, effective_date),
        )
        return {UUID(str(team)): list(entries) for team, entries in rows if entries}

    def team(self, team_id: UUID, at: datetime | None = None) -> UUID:
        return self.teams((team_id,), at)[team_id]

    def competitions(self, competition_ids: Iterable[UUID]) -> dict[UUID, UUID]:
        """The competition each ID is a copy of, through redirects in force."""
        wanted = set(competition_ids)
        missing = [item for item in wanted if item not in self._competitions]
        if missing:
            resolved = dict(
                self._execute(
                    "SELECT i, football.product_competition_root(i) FROM unnest(%s::uuid[]) i",
                    (missing,),
                ).fetchall()
            )
            self._apply_consolidation_redirects("COMPETITION", resolved)
            self._competitions.update(resolved)
        return {item: self._competitions[item] for item in wanted}

    def competition(self, competition_id: UUID) -> UUID:
        return self.competitions((competition_id,))[competition_id]

    def seasons(self, season_ids: Iterable[UUID]) -> dict[UUID, UUID]:
        """The season row each season ID is an equivalent of (``CanonicalSeasonIdentityV1``)."""
        return self._roots(season_ids, self._seasons, "football.product_season_root")

    def _roots(
        self, ids: Iterable[UUID], cache: dict[UUID, UUID], function: str
    ) -> dict[UUID, UUID]:
        wanted = set(ids)
        missing = [item for item in wanted if item not in cache]
        if missing:
            cache.update(
                self._execute(
                    f"SELECT i, {function}(i) FROM unnest(%s::uuid[]) i",  # noqa: S608 - fixed names
                    (missing,),
                ).fetchall()
            )
        return {item: cache[item] for item in wanted}

    # --- provider identities ------------------------------------------------------

    def provider_team_bindings(
        self, provider: str, native_ids: Iterable[str | None], *, at: datetime | None = None
    ) -> dict[str, TeamBinding]:
        """The mapping in force of each provider team ID that has one (batched)."""
        natives = sorted({native for native in native_ids if native})
        cache = self._team_bindings.setdefault((provider, at), {})
        missing = [native for native in natives if native not in cache]
        if missing:
            found = {
                row[0]: TeamBinding(
                    row[0], row[1], row[2], row[3], row[4], row[5], float(row[6]), bool(row[7])
                )
                for row in self._execute(
                    _TEAM_BINDINGS_SQL, {"provider": provider, "natives": missing, "at": at}
                )
            }
            for native in missing:
                cache[native] = found.get(native)
        return {native: binding for native in natives if (binding := cache[native]) is not None}

    def provider_competition_bindings(
        self, provider: str, native_id: str, *, scope: str | None = None
    ) -> Sequence[CompetitionBinding]:
        """Every mapping in force of a provider competition ID, strongest first.

        ``scope`` keeps unscoped mappings and those carrying that scope; None keeps all.
        """
        key = (provider, native_id, scope)
        if key not in self._competition_bindings:
            self._competition_bindings[key] = tuple(
                CompetitionBinding(
                    row[0], row[1], row[2], row[3], row[4], float(row[5]), bool(row[6])
                )
                for row in self._execute(
                    _COMPETITION_BINDINGS_SQL,
                    {"provider": provider, "native": native_id, "scope": scope},
                )
            )
        return self._competition_bindings[key]

    def provider_team(
        self,
        provider: str,
        native_id: str,
        *,
        at: datetime | None = None,
        origin_id: UUID | None = None,
    ) -> Decision:
        """The team a provider's team ID stands for.

        Order: the provider mapping in force (an operator binding or identity correction
        is ``CONFIRMED``), then the provider's own alias record, then ``origin_id``, the
        ID the provider's deterministic origin rule gives, when that team exists. Every
        answer follows merges in force at ``at``.
        """
        subject = f"{provider}:{native_id}"
        params = {"provider": provider, "native": native_id, "at": at}
        binding = self.provider_team_bindings(provider, (native_id,), at=at).get(native_id)
        if binding is not None:
            return binding.decision(provider)
        alias = self._execute(_TEAM_ALIAS_SQL, params).fetchone()
        if alias is not None:
            return Decision(
                "team",
                subject,
                Outcome.RESOLVED,
                alias[0],
                Basis.PROVIDER_ALIAS,
                evidence={"alias_team_id": str(alias[1])},
            )
        if origin_id is not None:
            found = self._execute(
                """SELECT football.product_team_merge_at(
                       id, coalesce(%s::timestamptz, statement_timestamp()))
                   FROM football.teams WHERE id = %s""",
                (params["at"], origin_id),
            ).fetchone()
            if found is not None:
                return Decision(
                    "team",
                    subject,
                    Outcome.RESOLVED,
                    found[0],
                    Basis.PROVIDER_ORIGIN,
                    evidence={"origin_team_id": str(origin_id)},
                )
        return Decision("team", subject, Outcome.NO_MATCH, reason="NO_PROVIDER_IDENTITY")

    def provider_competition(
        self,
        provider: str,
        native_id: str,
        *,
        scope: str | None = None,
        full_confidence: bool = False,
        origin_id: UUID | None = None,
    ) -> Decision:
        """The competition a provider's competition ID stands for, through redirects.

        ``scope`` is the normalized provider name for providers that reuse one native
        ID for several competitions (``competition_identity.competition_scope``); None
        reads every mapping of the ID. Mappings naming two competitions conflict and
        resolve to nothing.
        """
        subject = f"{provider}:{native_id}" + (f"|{scope}" if scope else "")
        bindings = [
            binding
            for binding in self.provider_competition_bindings(provider, native_id, scope=scope)
            if not full_confidence or binding.confidence == 1
        ]
        roots = sorted({binding.canonical_id for binding in bindings}, key=str)
        if len(roots) > 1:
            return Decision(
                "competition",
                subject,
                Outcome.CONFLICTING,
                reason="MAPPINGS_NAME_SEVERAL_COMPETITIONS",
                evidence={"competition_ids": [str(root) for root in roots]},
            )
        if roots:
            methods = {binding.method for binding in bindings}
            operator = bool(methods & OPERATOR_METHODS)
            return Decision(
                "competition",
                subject,
                Outcome.CONFIRMED if operator else Outcome.RESOLVED,
                roots[0],
                Basis.ADMIN_DECISION if operator else Basis.PROVIDER_MAPPING,
                evidence={"mapping_methods": sorted(methods)},
            )
        if origin_id is not None and (
            root := self._execute(
                """SELECT football.product_competition_root(id)
                   FROM football.competitions WHERE id = %s""",
                (origin_id,),
            ).fetchone()
        ):
            return Decision(
                "competition",
                subject,
                Outcome.RESOLVED,
                root[0],
                Basis.PROVIDER_ORIGIN,
                evidence={"origin_competition_id": str(origin_id)},
            )
        return Decision("competition", subject, Outcome.NO_MATCH, reason="NO_PROVIDER_IDENTITY")


_CATEGORY_ALIASES = {
    "U23": "youth",
    "U21": "youth",
    "U20": "youth",
    "U19": "youth",
    "U18": "youth",
    "YOUTH": "youth",
    "ACADEMY": "youth",
    "RESERVE": "reserve",
    "RESERVES": "reserve",
    "B": "reserve",
    "II": "reserve",
    "WOMEN": "women",
    "LADIES": "women",
    "FEM": "women",
}


def _alias_category_matches(alias_category: str, team_name: str) -> bool:
    """Keep canonical aliases scoped to the team's own category (senior/youth/reserve/women)."""
    upper = alias_category.strip().upper()
    if not upper or upper == "SENIOR":
        return not team_category(team_name)
    expected = _CATEGORY_ALIASES.get(upper)
    return expected in team_category(team_name) if expected else True
