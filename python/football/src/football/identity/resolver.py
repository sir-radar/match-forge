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

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.identity.decisions import Basis, Decision, Outcome

# Bindings an operator made or corrected; a sync never replaces them.
OPERATOR_METHODS = frozenset({"manual"})
_TEAM_MAPPING_SQL = """SELECT football.product_team_merge_at(
           m.effective_team_id, coalesce(%(at)s::timestamptz, statement_timestamp())),
       m.team_id, m.effective_team_id, m.mapping_method, m.mapping_confidence
FROM football.product_effective_team_mappings m
JOIN football.providers p ON p.id = m.provider_id
WHERE p.code = %(provider)s AND m.provider_team_id = %(native)s AND m.valid_to IS NULL
ORDER BY m.mapping_confidence DESC, m.first_seen_at"""
_TEAM_ALIAS_SQL = """SELECT football.product_team_merge_at(
           team_id, coalesce(%(at)s::timestamptz, statement_timestamp())), team_id
FROM football.product_team_aliases
WHERE provider_code = %(provider)s AND provider_team_id = %(native)s"""
_COMPETITION_MAPPING_SQL = """SELECT DISTINCT football.product_competition_root(m.competition_id),
       m.mapping_method
FROM football.competition_provider_mappings m
JOIN football.providers p ON p.id = m.provider_id
WHERE p.code = %(provider)s AND m.provider_competition_id = %(native)s
  AND m.valid_to IS NULL
  AND (%(scope)s::text IS NULL OR m.provider_competition_scope IN ('', %(scope)s))
  AND (NOT %(full)s OR m.mapping_confidence = 1)"""


class IdentityResolver:
    def __init__(self, connection: Connection[Any]) -> None:
        self._connection = connection
        self._teams: dict[tuple[UUID, datetime | None], UUID] = {}
        self._competitions: dict[UUID, UUID] = {}
        self._seasons: dict[UUID, UUID] = {}

    # --- stored identities --------------------------------------------------------

    def teams(self, team_ids: Iterable[UUID], at: datetime | None = None) -> dict[UUID, UUID]:
        """The team each ID stands for, through merges in force at ``at`` (now if None)."""
        ids = set(team_ids)
        missing = [team for team in ids if (team, at) not in self._teams]
        if missing:
            for team, root in self._connection.execute(
                """SELECT t, football.product_team_merge_at(t, coalesce(%s, statement_timestamp()))
                   FROM unnest(%s::uuid[]) t""",
                (at, missing),
            ):
                self._teams[(team, at)] = root
        return {team: self._teams[(team, at)] for team in ids}

    def team(self, team_id: UUID, at: datetime | None = None) -> UUID:
        return self.teams((team_id,), at)[team_id]

    def competitions(self, competition_ids: Iterable[UUID]) -> dict[UUID, UUID]:
        """The competition each ID is a copy of, through redirects in force."""
        return self._roots(competition_ids, self._competitions, "football.product_competition_root")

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
                self._connection.execute(
                    f"SELECT i, {function}(i) FROM unnest(%s::uuid[]) i",  # noqa: S608 - fixed names
                    (missing,),
                ).fetchall()
            )
        return {item: cache[item] for item in wanted}

    # --- provider identities ------------------------------------------------------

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
        mapping = self._connection.execute(_TEAM_MAPPING_SQL, params).fetchone()
        if mapping is not None:
            canonical, mapped, effective, method, confidence = mapping
            operator = method in OPERATOR_METHODS or effective != mapped
            return Decision(
                "team",
                subject,
                Outcome.CONFIRMED if operator else Outcome.RESOLVED,
                canonical,
                Basis.ADMIN_DECISION if operator else Basis.PROVIDER_MAPPING,
                evidence={
                    "mapped_team_id": str(mapped),
                    "effective_team_id": str(effective),
                    "mapping_method": method,
                    "mapping_confidence": float(confidence),
                },
            )
        alias = self._connection.execute(_TEAM_ALIAS_SQL, params).fetchone()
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
            found = self._connection.execute(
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
        rows = self._connection.execute(
            _COMPETITION_MAPPING_SQL,
            {"provider": provider, "native": native_id, "scope": scope, "full": full_confidence},
        ).fetchall()
        roots = sorted({row[0] for row in rows}, key=str)
        if len(roots) > 1:
            return Decision(
                "competition",
                subject,
                Outcome.CONFLICTING,
                reason="MAPPINGS_NAME_SEVERAL_COMPETITIONS",
                evidence={"competition_ids": [str(root) for root in roots]},
            )
        if roots:
            methods = {row[1] for row in rows}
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
            root := self._connection.execute(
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
