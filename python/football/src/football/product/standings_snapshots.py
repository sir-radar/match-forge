"""Atomic validation and append-only persistence for historical standings snapshots."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from psycopg import Connection

from football.identity.names import normalize_team_name, similar_names, team_category
from football.identity.resolver import IdentityResolver
from football.product.domain import sha256_json

_DEDUP_WINDOW_SECONDS = 6 * 3600
_CLUB_AFFIXES = frozenset(
    {
        "1",
        "04",
        "05",
        "65",
        "1907",
        "1909",
        "1913",
        "ac",
        "acd",
        "acf",
        "ad",
        "afc",
        "as",
        "asd",
        "bk",
        "ca",
        "calcio",
        "cd",
        "cf",
        "cfc",
        "club",
        "cp",
        "cr",
        "crd",
        "cs",
        "de",
        "dfc",
        "e",
        "ec",
        "fbc",
        "fc",
        "fcv",
        "fk",
        "fsv",
        "gd",
        "gnk",
        "hjk",
        "hnk",
        "if",
        "ik",
        "k",
        "kaa",
        "krc",
        "ksc",
        "kv",
        "lisboa",
        "nk",
        "ofk",
        "pfc",
        "rb",
        "rc",
        "rcd",
        "rfc",
        "rsc",
        "sbv",
        "sc",
        "sd",
        "se",
        "sfc",
        "sk",
        "sl",
        "sport",
        "sporting",
        "ss",
        "ssc",
        "sv",
        "tsg",
        "tsv",
        "ud",
        "united",
        "us",
        "utd",
        "vfb",
        "vfl",
        "vv",
        "youth",
    }
)
_YEAR_TOKEN_RE = re.compile(r"^\d{4}$")
_DOTTED_CLUB_AFFIX_RE = re.compile(
    r"\b(?:f c|c f|s c|a c|f k|s k|a f c|c f c|s f c|u d|c d|c a|r c|s d|s e|e c|s v|b k|i f|i k)\b"
)


_RESERVE_SUFFIX_RE = re.compile(
    r"(?<=[a-z])\s+(?:2|res|reserves|b|c|iii|jong|am|amateurs|u ?21|u ?23)$"
)
_LEADING_JONG_RE = re.compile(r"^jong\s+(?=[a-z])")


def _strip_club_affixes(normalized: str) -> str:
    collapsed = " ".join(_DOTTED_CLUB_AFFIX_RE.sub(" ", normalized).split())
    tokens = [
        tok
        for tok in collapsed.split()
        if tok not in _CLUB_AFFIXES and not _YEAR_TOKEN_RE.match(tok)
    ]
    base = " ".join(tokens) if tokens else normalized
    if _LEADING_JONG_RE.match(base):
        base = f"{_LEADING_JONG_RE.sub('', base)} ii"
    return _RESERVE_SUFFIX_RE.sub(" ii", base)


_NON_NATION_COUNTRIES = frozenset(
    {
        "",
        "unknown",
        "world",
        "europe",
        "asia",
        "africa",
        "south america",
        "north & central america",
        "north/central america",
        "oceania",
        "international",
    }
)


_U21_U23_MARKER_RE = re.compile(
    r"\b(?:u[\s-]?21|u[\s-]?23|under[\s-]?21|under[\s-]?23)\b", re.IGNORECASE
)


def _has_u21_u23_marker(name: str) -> bool:
    return bool(_U21_U23_MARKER_RE.search(name))


def _categories_compatible(
    candidate_cats: frozenset[frozenset[str]],
    team_cat: frozenset[str],
    *,
    comp_is_youth: bool,
    candidate_is_u21_u23: bool = False,
    team_is_u21_u23: bool = False,
) -> bool:
    """Allow U21/U23 <-> II/B reserve equivalence in senior competitions."""
    if team_cat in candidate_cats:
        return True
    if comp_is_youth:
        return False
    equiv_pairs = (
        (frozenset({"reserve"}), frozenset({"youth"})),
        (frozenset({"women", "reserve"}), frozenset({"women", "youth"})),
    )
    for reserve_cat, youth_cat in equiv_pairs:
        if team_cat == reserve_cat and youth_cat in candidate_cats and candidate_is_u21_u23:
            return True
        if team_cat == youth_cat and reserve_cat in candidate_cats and team_is_u21_u23:
            return True
    return False


@dataclass(frozen=True, slots=True)
class CompetitionTeamIndex:
    """Competition-scoped canonical team lookup for resolving standings rows."""

    participant_ids: frozenset[UUID]
    active_ids: frozenset[UUID]
    active_by_name: dict[str, set[UUID]]
    all_by_name: dict[str, set[UUID]]
    active_by_stripped: dict[str, set[UUID]]
    all_by_stripped: dict[str, set[UUID]]
    verified_ids: frozenset[UUID] = frozenset()
    verified_by_name: dict[str, set[UUID]] | None = None
    verified_by_stripped: dict[str, set[UUID]] | None = None
    country_by_name: dict[str, set[UUID]] | None = None
    country_by_stripped: dict[str, set[UUID]] | None = None
    verified_fixture_counts: dict[UUID, int] | None = None
    team_categories: dict[UUID, frozenset[str]] | None = None
    comp_is_youth: bool = False
    team_u21_u23: frozenset[UUID] = frozenset()

    @staticmethod
    def _pick_unique_or_dominant(
        matched: set[UUID],
        counts: dict[UUID, int] | None,
    ) -> UUID | None:
        if len(matched) == 1:
            return next(iter(matched))
        if len(matched) > 1 and counts:
            ranked = sorted(matched, key=lambda uid: counts.get(uid, 0), reverse=True)
            top = counts.get(ranked[0], 0)
            second = counts.get(ranked[1], 0)
            if top >= 3 and top >= 3 * second:
                return ranked[0]
        return None

    @staticmethod
    def _unique_match(
        lookups: Sequence[tuple[dict[str, set[UUID]], list[str]]],
        *,
        exclude_ids: frozenset[UUID] = frozenset(),
        counts: dict[UUID, int] | None = None,
        candidate_categories: frozenset[frozenset[str]] = frozenset(),
        team_categories: dict[UUID, frozenset[str]] | None = None,
        comp_is_youth: bool = False,
        candidate_is_u21_u23: bool = False,
        team_u21_u23: frozenset[UUID] = frozenset(),
    ) -> UUID | None:
        for index, keys in lookups:
            matched: set[UUID] = set()
            for key in keys:
                matched |= index.get(key, set())
            if exclude_ids:
                matched = matched - exclude_ids
            if candidate_categories and team_categories is not None:
                matched = {
                    uid
                    for uid in matched
                    if uid not in team_categories
                    or _categories_compatible(
                        candidate_categories,
                        team_categories[uid],
                        comp_is_youth=comp_is_youth,
                        candidate_is_u21_u23=candidate_is_u21_u23,
                        team_is_u21_u23=uid in team_u21_u23,
                    )
                }
            picked = CompetitionTeamIndex._pick_unique_or_dominant(matched, counts)
            if picked is not None:
                return picked
        return None

    def _match_verified(
        self,
        normalized: list[str],
        stripped: list[str],
        exclude_ids: frozenset[UUID],
        candidate_categories: frozenset[frozenset[str]],
        candidate_is_u21_u23: bool = False,
    ) -> UUID | None:
        if not normalized or self.verified_by_name is None:
            return None
        lookups: list[tuple[dict[str, set[UUID]], list[str]]] = [
            (self.verified_by_name, normalized)
        ]
        if self.verified_by_stripped is not None:
            lookups.append((self.verified_by_stripped, stripped))
        direct = self._unique_match(
            lookups,
            exclude_ids=exclude_ids,
            counts=self.verified_fixture_counts,
            candidate_categories=candidate_categories,
            team_categories=self.team_categories,
            comp_is_youth=self.comp_is_youth,
            candidate_is_u21_u23=candidate_is_u21_u23,
            team_u21_u23=self.team_u21_u23,
        )
        if direct is not None:
            return direct
        return self._match_verified_similar(
            normalized, stripped, exclude_ids, candidate_categories, candidate_is_u21_u23
        )

    def _match_verified_similar(
        self,
        normalized: list[str],
        stripped: list[str],
        exclude_ids: frozenset[UUID],
        candidate_categories: frozenset[frozenset[str]],
        candidate_is_u21_u23: bool = False,
    ) -> UUID | None:
        if self.verified_by_name is None:
            return None
        candidate_forms = set(normalized) | set(stripped)
        if not candidate_forms:
            return None
        matched: set[UUID] = set()
        for index in (self.verified_by_name, self.verified_by_stripped):
            if index is None:
                continue
            for known_name, uids in index.items():
                if not similar_names(candidate_forms, {known_name}):
                    continue
                for uid in uids:
                    if uid in exclude_ids:
                        continue
                    if (
                        candidate_categories
                        and self.team_categories is not None
                        and uid in self.team_categories
                        and not _categories_compatible(
                            candidate_categories,
                            self.team_categories[uid],
                            comp_is_youth=self.comp_is_youth,
                            candidate_is_u21_u23=candidate_is_u21_u23,
                            team_is_u21_u23=uid in self.team_u21_u23,
                        )
                    ):
                        continue
                    matched.add(uid)
        return self._pick_unique_or_dominant(matched, self.verified_fixture_counts)

    def _match_fallback(
        self,
        normalized: list[str],
        stripped: list[str],
        exclude_ids: frozenset[UUID],
        candidate_categories: frozenset[frozenset[str]],
        candidate_is_u21_u23: bool = False,
    ) -> UUID | None:
        if not normalized:
            return None
        lookups: list[tuple[dict[str, set[UUID]], list[str]]] = [
            (self.all_by_name, normalized),
            (self.all_by_stripped, stripped),
        ]
        if self.country_by_name is not None:
            lookups.append((self.country_by_name, normalized))
        if self.country_by_stripped is not None:
            lookups.append((self.country_by_stripped, stripped))
        return self._unique_match(
            lookups,
            exclude_ids=exclude_ids,
            candidate_categories=candidate_categories,
            team_categories=self.team_categories,
            comp_is_youth=self.comp_is_youth,
            candidate_is_u21_u23=candidate_is_u21_u23,
            team_u21_u23=self.team_u21_u23,
        )

    def _mapped_id_compatible(
        self,
        mapped_team_id: UUID | None,
        exclude_ids: frozenset[UUID],
        candidate_categories: frozenset[frozenset[str]],
        candidate_is_u21_u23: bool,
    ) -> bool:
        if mapped_team_id is None or mapped_team_id in exclude_ids:
            return False
        if (
            not candidate_categories
            or self.team_categories is None
            or mapped_team_id not in self.team_categories
        ):
            return True
        return _categories_compatible(
            candidate_categories,
            self.team_categories[mapped_team_id],
            comp_is_youth=self.comp_is_youth,
            candidate_is_u21_u23=candidate_is_u21_u23,
            team_is_u21_u23=mapped_team_id in self.team_u21_u23,
        )

    def resolve(
        self,
        mapped_team_id: UUID | None,
        candidate_names: Iterable[object],
        *,
        exclude_ids: frozenset[UUID] = frozenset(),
    ) -> UUID | None:
        raw_strings = [raw for raw in candidate_names if isinstance(raw, str) and raw.strip()]
        normalized = [norm for raw in raw_strings if (norm := normalize_team_name(raw))]
        stripped = [_strip_club_affixes(norm) for norm in normalized]
        candidate_categories = frozenset(team_category(raw) for raw in raw_strings)
        candidate_is_u21_u23 = any(_has_u21_u23_marker(raw) for raw in raw_strings)

        if mapped_team_id is not None and mapped_team_id in self.verified_ids:
            mapped_recent = (
                self.verified_fixture_counts.get(mapped_team_id, 0)
                if self.verified_fixture_counts is not None
                else 1
            )
            if mapped_recent > 0:
                return mapped_team_id
            # Mapped team has 0 recent verified fixtures; prefer an active verified match if unique.
            verified_match = self._match_verified(
                normalized,
                stripped,
                exclude_ids | {mapped_team_id},
                candidate_categories,
                candidate_is_u21_u23,
            )
            if (
                verified_match is not None
                and self.verified_fixture_counts is not None
                and self.verified_fixture_counts.get(verified_match, 0) >= 2
            ):
                return verified_match
            return mapped_team_id

        verified_match = self._match_verified(
            normalized, stripped, exclude_ids, candidate_categories, candidate_is_u21_u23
        )
        if verified_match is not None:
            return verified_match

        if mapped_team_id is not None and mapped_team_id in self.participant_ids:
            return mapped_team_id

        if mapped_team_id is not None and mapped_team_id in self.active_ids:
            return mapped_team_id

        if normalized:
            active_match = self._unique_match(
                ((self.active_by_name, normalized), (self.active_by_stripped, stripped)),
                exclude_ids=exclude_ids,
                candidate_categories=candidate_categories,
                team_categories=self.team_categories,
                comp_is_youth=self.comp_is_youth,
                candidate_is_u21_u23=candidate_is_u21_u23,
                team_u21_u23=self.team_u21_u23,
            )
            if active_match is not None:
                return active_match

        if self._mapped_id_compatible(
            mapped_team_id, exclude_ids, candidate_categories, candidate_is_u21_u23
        ):
            return mapped_team_id

        return self._match_fallback(
            normalized, stripped, exclude_ids, candidate_categories, candidate_is_u21_u23
        )


def _index_team_names(
    names: set[str],
    team_uuid: UUID,
    by_name: dict[str, set[UUID]],
    by_stripped: dict[str, set[UUID]] | None = None,
) -> None:
    for norm in names:
        if not norm:
            continue
        by_name.setdefault(norm, set()).add(team_uuid)
        if by_stripped is not None:
            by_stripped.setdefault(_strip_club_affixes(norm), set()).add(team_uuid)


def _normalized_names(pt_name: object, alias_norm: object) -> set[str]:
    names: set[str] = set()
    if isinstance(pt_name, str) and pt_name.strip():
        names.add(normalize_team_name(pt_name))
    if isinstance(alias_norm, str) and alias_norm.strip():
        names.add(alias_norm.strip())
        names.add(normalize_team_name(alias_norm))
    return names


def _load_country_team_names(
    connection: Connection[Any],
    comp_country: str,
    team_categories: dict[UUID, frozenset[str]],
    team_u21_u23: set[UUID] | None = None,
    *,
    provider_code: str | None = None,
) -> tuple[dict[str, set[UUID]], dict[str, set[UUID]]]:
    country_by_name: dict[str, set[UUID]] = {}
    country_by_stripped: dict[str, set[UUID]] = {}
    if comp_country.lower() in _NON_NATION_COUNTRIES:
        return country_by_name, country_by_stripped
    c_cursor = connection.execute(
        """
        SELECT DISTINCT
            football.product_team_merge_at(pt.team_id, statement_timestamp()) AS cid,
            pt.name,
            peta.normalized_name
        FROM football.product_teams pt
        LEFT JOIN football.product_effective_team_aliases peta
          ON football.product_team_merge_at(peta.team_id, statement_timestamp()) = pt.team_id
        WHERE lower(pt.country) = lower(%s)
        """,
        (comp_country,),
    )
    c_rows = c_cursor.fetchall() if hasattr(c_cursor, "fetchall") else []
    country_team_ids: set[UUID] = set()
    for cid, pt_name, alias_norm in c_rows:
        team_uuid = cast(UUID, cid)
        country_team_ids.add(team_uuid)
        if isinstance(pt_name, str) and pt_name.strip():
            if team_uuid not in team_categories:
                team_categories[team_uuid] = team_category(pt_name)
            if team_u21_u23 is not None and _has_u21_u23_marker(pt_name):
                team_u21_u23.add(team_uuid)
        _index_team_names(
            _normalized_names(pt_name, alias_norm),
            team_uuid,
            country_by_name,
            country_by_stripped,
        )
    if country_team_ids:
        canonical_aliases = IdentityResolver(connection).canonical_team_aliases(
            country_team_ids,
            country=comp_country,
            provider_code=provider_code,
        )
        for team_uuid, alias_forms in canonical_aliases.items():
            if alias_forms:
                _index_team_names(set(alias_forms), team_uuid, country_by_name, country_by_stripped)
    return country_by_name, country_by_stripped


def _index_canonical_aliases(
    connection: Connection[Any],
    participant_ids: set[UUID],
    *,
    comp_country: str,
    competition_id: UUID,
    provider_code: str | None,
    active_ids: set[UUID],
    verified_ids: set[UUID],
    all_by_name: dict[str, set[UUID]],
    all_by_stripped: dict[str, set[UUID]],
    active_by_name: dict[str, set[UUID]],
    active_by_stripped: dict[str, set[UUID]],
    verified_by_name: dict[str, set[UUID]],
    verified_by_stripped: dict[str, set[UUID]],
) -> None:
    if not participant_ids:
        return
    canonical_aliases = IdentityResolver(connection).canonical_team_aliases(
        participant_ids,
        country=comp_country or None,
        competition_id=competition_id,
        provider_code=provider_code,
    )
    for team_uuid, alias_forms in canonical_aliases.items():
        if not alias_forms:
            continue
        forms = set(alias_forms)
        _index_team_names(forms, team_uuid, all_by_name, all_by_stripped)
        if team_uuid in active_ids:
            _index_team_names(forms, team_uuid, active_by_name, active_by_stripped)
        if team_uuid in verified_ids:
            _index_team_names(forms, team_uuid, verified_by_name, verified_by_stripped)


def load_competition_team_index(
    connection: Connection[Any],
    competition_id: UUID,
    *,
    provider_code: str | None = None,
) -> CompetitionTeamIndex:
    """Load canonical teams participating in a competition's fixtures."""
    comp_cursor = connection.execute(
        "SELECT country, name FROM football.product_competitions WHERE competition_id = %s",
        (competition_id,),
    )
    comp_row = comp_cursor.fetchone() if hasattr(comp_cursor, "fetchone") else None
    comp_country = str(comp_row[0]).strip() if comp_row and comp_row[0] else ""
    comp_name = str(comp_row[1]).strip() if comp_row and len(comp_row) > 1 and comp_row[1] else ""
    comp_is_youth = "youth" in team_category(comp_name) if comp_name else False

    cursor = connection.execute(
        """
        WITH comp_teams AS (
            SELECT football.product_team_merge_at(team_id, statement_timestamp()) AS cid,
                   bool_or(
                       kickoff_at >= clock_timestamp() - interval '30 days'
                       AND kickoff_at <= clock_timestamp() + interval '60 days'
                   ) AS is_active,
                   bool_or(identity_status = 'VERIFIED') AS is_verified,
                   COUNT(*) FILTER (
                       WHERE identity_status = 'VERIFIED'
                         AND kickoff_at >= clock_timestamp() - interval '30 days'
                         AND kickoff_at <= clock_timestamp() + interval '60 days'
                   ) AS verified_count
            FROM (
                SELECT home_team_id AS team_id, kickoff_at, identity_status
                FROM football.product_fixtures
                WHERE competition_id = %s
                UNION ALL
                SELECT away_team_id AS team_id, kickoff_at, identity_status
                FROM football.product_fixtures
                WHERE competition_id = %s
            ) participants
            GROUP BY 1
        )
        SELECT DISTINCT
            ct.cid,
            pt.name,
            peta.normalized_name,
            ct.is_active,
            ct.is_verified,
            ct.verified_count
        FROM comp_teams ct
        JOIN football.product_teams pt ON pt.team_id = ct.cid
        LEFT JOIN football.product_effective_team_aliases peta
          ON football.product_team_merge_at(peta.team_id, statement_timestamp()) = ct.cid
        """,
        (competition_id, competition_id),
    )
    rows = cursor.fetchall() if hasattr(cursor, "fetchall") else []

    participant_ids: set[UUID] = set()
    active_ids: set[UUID] = set()
    verified_ids: set[UUID] = set()
    active_by_name: dict[str, set[UUID]] = {}
    all_by_name: dict[str, set[UUID]] = {}
    active_by_stripped: dict[str, set[UUID]] = {}
    all_by_stripped: dict[str, set[UUID]] = {}
    verified_by_name: dict[str, set[UUID]] = {}
    verified_by_stripped: dict[str, set[UUID]] = {}
    verified_fixture_counts: dict[UUID, int] = {}
    team_categories: dict[UUID, frozenset[str]] = {}
    team_u21_u23: set[UUID] = set()

    for cid, pt_name, alias_norm, is_active, is_verified, verified_count in rows:
        team_uuid = cast(UUID, cid)
        participant_ids.add(team_uuid)
        if isinstance(pt_name, str) and pt_name.strip():
            if team_uuid not in team_categories:
                team_categories[team_uuid] = team_category(pt_name)
            if _has_u21_u23_marker(pt_name):
                team_u21_u23.add(team_uuid)
        if is_active:
            active_ids.add(team_uuid)
        if is_verified:
            verified_ids.add(team_uuid)
            verified_fixture_counts[team_uuid] = int(verified_count or 0)
        names = _normalized_names(pt_name, alias_norm)
        _index_team_names(names, team_uuid, all_by_name, all_by_stripped)
        if is_active:
            _index_team_names(names, team_uuid, active_by_name, active_by_stripped)
        if is_verified:
            _index_team_names(names, team_uuid, verified_by_name, verified_by_stripped)

    _index_canonical_aliases(
        connection,
        participant_ids,
        comp_country=comp_country,
        competition_id=competition_id,
        provider_code=provider_code,
        active_ids=active_ids,
        verified_ids=verified_ids,
        all_by_name=all_by_name,
        all_by_stripped=all_by_stripped,
        active_by_name=active_by_name,
        active_by_stripped=active_by_stripped,
        verified_by_name=verified_by_name,
        verified_by_stripped=verified_by_stripped,
    )

    country_by_name, country_by_stripped = _load_country_team_names(
        connection,
        comp_country,
        team_categories,
        team_u21_u23,
        provider_code=provider_code,
    )
    return CompetitionTeamIndex(
        participant_ids=frozenset(participant_ids),
        active_ids=frozenset(active_ids),
        active_by_name=active_by_name,
        all_by_name=all_by_name,
        active_by_stripped=active_by_stripped,
        all_by_stripped=all_by_stripped,
        verified_ids=frozenset(verified_ids),
        verified_by_name=verified_by_name,
        verified_by_stripped=verified_by_stripped,
        country_by_name=country_by_name,
        country_by_stripped=country_by_stripped,
        verified_fixture_counts=verified_fixture_counts,
        team_categories=team_categories,
        comp_is_youth=comp_is_youth,
        team_u21_u23=frozenset(team_u21_u23),
    )


@dataclass(frozen=True, slots=True)
class StandingRowInput:
    """Validated numeric fields for one team row in a standings table."""

    team_id: UUID
    position: int
    played: int
    won: int
    drawn: int
    lost: int
    goals_for: int
    goals_against: int
    goal_difference: int
    points: int
    provider_updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ValidatedStandingTable:
    """A complete, validated standings table ready for snapshot persistence."""

    stage: str
    group_name: str
    rows: tuple[StandingRowInput, ...]
    content_sha256: str
    provider_updated_at: datetime | None


def parse_provider_timestamp(value: object) -> datetime | None:
    """Parse an ISO-8601 provider timestamp to UTC without substituting capture time."""
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_row(row: StandingRowInput) -> bool:
    numeric = (
        row.position,
        row.played,
        row.won,
        row.drawn,
        row.lost,
        row.goals_for,
        row.goals_against,
        row.goal_difference,
        row.points,
    )
    if not all(_is_strict_int(v) for v in numeric):
        return False
    if row.position <= 0 or row.played < 0 or row.won < 0 or row.drawn < 0 or row.lost < 0:
        return False
    if row.goals_for < 0 or row.goals_against < 0:
        return False
    if row.won + row.drawn + row.lost != row.played:
        return False
    return row.goals_for - row.goals_against == row.goal_difference


def validate_standing_table(
    stage: str,
    group_name: str,
    rows: Sequence[StandingRowInput],
    *,
    season_label: str,
) -> ValidatedStandingTable | None:
    """Validate that a standings table is complete and internally consistent."""
    if not season_label.strip() or len(rows) < 2:
        return None

    seen_teams: set[UUID] = set()
    seen_positions: set[int] = set()
    max_provider_updated_at: datetime | None = None

    for row in rows:
        if not _valid_row(row):
            return None
        if row.team_id in seen_teams or row.position in seen_positions:
            return None
        seen_teams.add(row.team_id)
        seen_positions.add(row.position)
        if row.provider_updated_at is not None:
            ts = parse_provider_timestamp(row.provider_updated_at)
            if ts is not None and (max_provider_updated_at is None or ts > max_provider_updated_at):
                max_provider_updated_at = ts

    sorted_positions = sorted(seen_positions)
    is_split_lower_stage = any(
        marker in stage.upper()
        for marker in (
            "RELEGATION",
            "FINAL B",
            "PLAY-OUT",
            "PLAY OUT",
            "PLAYOUT",
            "PLACEMENT GROUP",
        )
    )
    if is_split_lower_stage:
        start_pos = sorted_positions[0]
        if start_pos < 1 or sorted_positions != list(range(start_pos, start_pos + len(rows))):
            return None
    elif sorted_positions != list(range(1, len(rows) + 1)):
        return None

    ordered_rows = tuple(sorted(rows, key=lambda item: (item.position, str(item.team_id))))
    digest = sha256_json(
        [
            [
                str(r.team_id),
                r.position,
                r.played,
                r.won,
                r.drawn,
                r.lost,
                r.goals_for,
                r.goals_against,
                r.goal_difference,
                r.points,
            ]
            for r in ordered_rows
        ]
    )
    return ValidatedStandingTable(
        stage=stage,
        group_name=group_name,
        rows=ordered_rows,
        content_sha256=digest,
        provider_updated_at=max_provider_updated_at,
    )


@dataclass(frozen=True, slots=True)
class SnapshotIntegrityCheck:
    """Result of membership- and quality-aware snapshot promotion validation."""

    allowed: bool
    reason: str | None
    previous_team_count: int
    new_team_count: int
    overlap_count: int
    missing_from_previous: tuple[UUID, ...] = ()
    missing_expected: tuple[UUID, ...] = ()


def lock_competition_for_standings(cursor_or_conn: Any, competition_id: UUID) -> None:
    """Acquire a transaction-scoped row lock on the competition for standings writes."""
    cursor_or_conn.execute(
        "SELECT 1 FROM football.product_competitions WHERE competition_id = %s FOR UPDATE",
        (competition_id,),
    )


def allows_latest_standings_promotion(
    cursor: Any,
    competition_id: UUID,
    *,
    new_team_ids: set[UUID],
    target_season: str,
    newest_observed_at: datetime,
    new_played_by_team: dict[UUID, int] | None = None,
) -> bool:
    """Lock competition row and verify incoming tables do not regress latest standings."""
    lock_competition_for_standings(cursor, competition_id)
    existing_rows = cursor.execute(
        """
        SELECT team_id, updated_at, season_label, played
        FROM football.product_standings
        WHERE competition_id = %s
          AND source_provider_code <> 'matchforge_results'
        """,
        (competition_id,),
    ).fetchall()
    if not existing_rows:
        return True
    updated_timestamps = [cast(datetime, row[1]) for row in existing_rows if row[1] is not None]
    if updated_timestamps and max(updated_timestamps) > newest_observed_at:
        return False
    existing_ids = {cast(UUID, row[0]) for row in existing_rows}
    existing_count = len(existing_ids)
    if existing_count < 6:
        return True
    min_allowed = min(existing_count - 1, max(2, int(existing_count * 0.75)))
    if len(new_team_ids) < min_allowed:
        return False
    season = target_season.strip()
    existing_seasons = {str(row[2]).strip() for row in existing_rows if row[2]}
    if season and existing_seasons == {season}:
        overlap_ids = new_team_ids & existing_ids
        if len(overlap_ids) < max(2, int(existing_count * 0.75)):
            return False
        if new_played_by_team is not None:
            prev_played = {
                cast(UUID, row[0]): int(row[3])
                for row in existing_rows
                if len(row) > 3 and row[3] is not None
            }
            common_played = overlap_ids & set(prev_played.keys()) & set(new_played_by_team.keys())
            if _played_regression_detected(prev_played, new_played_by_team, common_played):
                return False
    return True


def _load_previous_snapshot_entries(
    connection: Connection[Any],
    competition_id: UUID,
    season: str,
    stage: str,
    group_name: str,
) -> tuple[int, dict[UUID, int]]:
    row = connection.execute(
        """
        SELECT snapshot_id, team_count
        FROM football.product_standings_snapshots
        WHERE competition_id = %s
          AND season_label = %s
          AND stage = %s
          AND group_name = %s
          AND source_kind = 'PROVIDER_OBSERVED'
          AND validation_status = 'COMPLETE'
        ORDER BY captured_at DESC, snapshot_id DESC
        LIMIT 1
        """,
        (competition_id, season, stage, group_name),
    ).fetchone()
    if row is None or row[0] is None:
        return 0, {}
    snapshot_id = cast(UUID, row[0])
    prev_count = int(row[1]) if row[1] is not None else 0
    entry_cursor = connection.execute(
        """
        SELECT team_id, played
        FROM football.product_standings_snapshot_entries
        WHERE snapshot_id = %s
        """,
        (snapshot_id,),
    )
    entry_rows = entry_cursor.fetchall() if hasattr(entry_cursor, "fetchall") else []
    prev_played = {cast(UUID, r[0]): int(r[1]) for r in entry_rows}
    if prev_played and prev_count < len(prev_played):
        prev_count = len(prev_played)
    return prev_count, prev_played


def _played_regression_detected(
    prev_played: dict[UUID, int],
    new_played: dict[UUID, int],
    common_ids: set[UUID],
) -> bool:
    if len(common_ids) < 4:
        return False
    drops = sorted(
        prev_played[tid] - new_played[tid]
        for tid in common_ids
        if new_played[tid] < prev_played[tid]
    )
    if len(drops) <= len(common_ids) / 2:
        return False
    return drops[len(drops) // 2] >= 2


def validate_snapshot_promotion(
    connection: Connection[Any],
    competition_id: UUID,
    season_label: str,
    table: ValidatedStandingTable,
    *,
    expected_team_ids: frozenset[UUID] | None = None,
) -> SnapshotIntegrityCheck:
    """Validate that a table does not regress row count, team membership, or played progress."""
    season = season_label.strip()
    new_team_ids = {row.team_id for row in table.rows}
    new_played = {row.team_id: row.played for row in table.rows}
    if not season:
        return SnapshotIntegrityCheck(
            allowed=False,
            reason="MISSING_SEASON",
            previous_team_count=0,
            new_team_count=len(new_team_ids),
            overlap_count=0,
        )

    prev_count, prev_played = _load_previous_snapshot_entries(
        connection, competition_id, season, table.stage, table.group_name
    )
    prev_ids = set(prev_played.keys())
    overlap_ids = new_team_ids & prev_ids
    missing_from_prev = tuple(sorted(prev_ids - new_team_ids, key=str))
    missing_exp = (
        tuple(sorted(expected_team_ids - new_team_ids, key=str))
        if expected_team_ids and not table.group_name
        else ()
    )

    def _reject(reason: str) -> SnapshotIntegrityCheck:
        return SnapshotIntegrityCheck(
            allowed=False,
            reason=reason,
            previous_team_count=prev_count,
            new_team_count=len(new_team_ids),
            overlap_count=len(overlap_ids),
            missing_from_previous=missing_from_prev,
            missing_expected=missing_exp,
        )

    if prev_count >= 6:
        if len(new_team_ids) < min(prev_count - 1, max(2, int(prev_count * 0.75))):
            return _reject("PARTIAL_ROW_REGRESSION")
        if prev_ids and len(overlap_ids) < max(2, int(len(prev_ids) * 0.75)):
            return _reject("MEMBERSHIP_REGRESSION")
        if _played_regression_detected(prev_played, new_played, overlap_ids):
            return _reject("PLAYED_REGRESSION")

    has_prev_continuity = (
        prev_count >= 6
        and bool(prev_ids)
        and len(overlap_ids) >= max(2, int(len(prev_ids) * 0.75))
    )
    if (
        expected_team_ids
        and not table.group_name
        and len(expected_team_ids) >= 6
        and not has_prev_continuity
    ):
        min_expected = max(2, int(len(expected_team_ids) * 0.5))
        if (
            len(new_team_ids) < min_expected
            and len(new_team_ids & expected_team_ids) < min_expected
        ):
            return _reject("EXPECTED_PARTICIPANTS_MISSING")

    return SnapshotIntegrityCheck(
        allowed=True,
        reason=None,
        previous_team_count=prev_count,
        new_team_count=len(new_team_ids),
        overlap_count=len(overlap_ids),
        missing_from_previous=missing_from_prev,
        missing_expected=missing_exp,
    )


def check_partial_table_regression(
    connection: Connection[Any],
    competition_id: UUID,
    season_label: str,
    stage: str,
    group_name: str,
    row_count: int,
) -> tuple[bool, int]:
    """Return (is_partial, previous_team_count) if row_count regresses sharply."""
    season = season_label.strip()
    if not season:
        return False, 0
    row = connection.execute(
        """
        SELECT team_count
        FROM football.product_standings_snapshots
        WHERE competition_id = %s
          AND season_label = %s
          AND stage = %s
          AND group_name = %s
          AND source_kind = 'PROVIDER_OBSERVED'
          AND validation_status = 'COMPLETE'
        ORDER BY captured_at DESC
        LIMIT 1
        """,
        (competition_id, season, stage, group_name),
    ).fetchone()
    if row is None or row[0] is None:
        return False, 0
    prev_count = int(row[0])
    if prev_count >= 6 and row_count < min(prev_count - 1, max(2, int(prev_count * 0.75))):
        return True, prev_count
    return False, prev_count


def persist_standings_snapshot(
    connection: Connection[Any],
    competition_id: UUID,
    season_label: str,
    table: ValidatedStandingTable,
    source_provider_code: str,
    captured_at: datetime,
    *,
    source_snapshot_id: UUID | None = None,
    source_kind: str = "PROVIDER_OBSERVED",
    validation_status: str = "COMPLETE",
) -> UUID | None:
    """Persist one validated standings table atomically and idempotently."""
    if validation_status not in ("COMPLETE", "INCOMPLETE", "INVALID"):
        raise ValueError(f"Unsupported validation_status: {validation_status!r}")
    season = season_label.strip()
    if not season or not table.rows:
        return None
    utc_captured = (
        captured_at.astimezone(UTC)
        if captured_at.tzinfo is not None
        else captured_at.replace(tzinfo=UTC)
    )
    with connection.transaction(), connection.cursor() as cursor:
        if validation_status == "COMPLETE" and source_kind == "PROVIDER_OBSERVED":
            lock_competition_for_standings(cursor, competition_id)
        if source_snapshot_id is not None and validation_status == "COMPLETE":
            existing = cursor.execute(
                """
                SELECT snapshot_id
                FROM football.product_standings_snapshots
                WHERE source_snapshot_id = %s
                  AND competition_id = %s
                  AND season_label = %s
                  AND stage = %s
                  AND group_name = %s
                  AND validation_status = 'COMPLETE'
                LIMIT 1
                """,
                (
                    source_snapshot_id,
                    competition_id,
                    season,
                    table.stage,
                    table.group_name,
                ),
            ).fetchone()
            if existing is not None:
                return cast(UUID, existing[0])

        exact = cursor.execute(
            """
            SELECT snapshot_id
            FROM football.product_standings_snapshots
            WHERE competition_id = %s
              AND season_label = %s
              AND stage = %s
              AND group_name = %s
              AND source_provider_code = %s
              AND source_kind = %s
              AND captured_at = %s
              AND content_sha256 = %s
            LIMIT 1
            """,
            (
                competition_id,
                season,
                table.stage,
                table.group_name,
                source_provider_code,
                source_kind,
                utc_captured,
                table.content_sha256,
            ),
        ).fetchone()
        if exact is not None:
            return cast(UUID, exact[0])

        if validation_status == "COMPLETE":
            latest = cursor.execute(
                """
                SELECT snapshot_id, captured_at, content_sha256
                FROM football.product_standings_snapshots
                WHERE competition_id = %s
                  AND season_label = %s
                  AND stage = %s
                  AND group_name = %s
                  AND source_provider_code = %s
                  AND source_kind = %s
                  AND validation_status = 'COMPLETE'
                ORDER BY captured_at DESC
                LIMIT 1
                """,
                (
                    competition_id,
                    season,
                    table.stage,
                    table.group_name,
                    source_provider_code,
                    source_kind,
                ),
            ).fetchone()
            if (
                latest is not None
                and latest[2] == table.content_sha256
                and abs((utc_captured - latest[1]).total_seconds()) < _DEDUP_WINDOW_SECONDS
            ):
                return cast(UUID, latest[0])

        inserted = cursor.execute(
            """
            INSERT INTO football.product_standings_snapshots (
                competition_id, season_label, stage, group_name,
                source_provider_code, source_kind, source_snapshot_id,
                captured_at, provider_updated_at, validation_status,
                team_count, content_sha256
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING snapshot_id
            """,
            (
                competition_id,
                season,
                table.stage,
                table.group_name,
                source_provider_code,
                source_kind,
                source_snapshot_id,
                utc_captured,
                table.provider_updated_at,
                validation_status,
                len(table.rows),
                table.content_sha256,
            ),
        ).fetchone()
        assert inserted is not None
        snapshot_id = cast(UUID, inserted[0])

        cursor.executemany(
            """
            INSERT INTO football.product_standings_snapshot_entries (
                snapshot_id, team_id, position, played, won, drawn, lost,
                goals_for, goals_against, goal_difference, points, provider_updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    snapshot_id,
                    row.team_id,
                    row.position,
                    row.played,
                    row.won,
                    row.drawn,
                    row.lost,
                    row.goals_for,
                    row.goals_against,
                    row.goal_difference,
                    row.points,
                    row.provider_updated_at,
                )
                for row in table.rows
            ],
        )
        return snapshot_id


def validate_and_persist_standings_snapshot(
    connection: Connection[Any],
    competition_id: UUID,
    season_label: str,
    table: ValidatedStandingTable,
    source_provider_code: str,
    captured_at: datetime,
    *,
    source_snapshot_id: UUID | None = None,
    source_kind: str = "PROVIDER_OBSERVED",
    expected_team_ids: frozenset[UUID] | None = None,
) -> tuple[UUID | None, SnapshotIntegrityCheck]:
    """Validate snapshot promotion under competition lock and persist COMPLETE or INCOMPLETE."""
    with connection.transaction():
        lock_competition_for_standings(connection, competition_id)
        check = validate_snapshot_promotion(
            connection,
            competition_id,
            season_label,
            table,
            expected_team_ids=expected_team_ids,
        )
        status = "COMPLETE" if check.allowed else "INCOMPLETE"
        snapshot_id = persist_standings_snapshot(
            connection,
            competition_id,
            season_label,
            table,
            source_provider_code,
            captured_at,
            source_snapshot_id=source_snapshot_id,
            source_kind=source_kind,
            validation_status=status,
        )
        return snapshot_id, check


def invalidate_standings_after_identity_change(
    connection: Connection[Any],
    *,
    team_ids: Sequence[UUID] = (),
    competition_ids: Sequence[UUID] = (),
) -> int:
    """Clear standings sync backoff and refresh product_standings on identity changes."""
    affected: set[UUID] = set(competition_ids)
    team_list = list(dict.fromkeys(team_ids))
    if team_list:
        rows = connection.execute(
            """
            SELECT DISTINCT competition_id FROM football.product_standings
            WHERE team_id = ANY(%s::uuid[])
            UNION
            SELECT DISTINCT competition_id FROM football.product_fixtures
            WHERE home_team_id = ANY(%s::uuid[]) OR away_team_id = ANY(%s::uuid[])
            UNION
            SELECT DISTINCT s.competition_id
            FROM football.product_standings_snapshot_entries e
            JOIN football.product_standings_snapshots s ON s.snapshot_id = e.snapshot_id
            WHERE e.team_id = ANY(%s::uuid[])
            """,
            (team_list, team_list, team_list, team_list),
        ).fetchall()
        for row in rows:
            cid = row["competition_id"] if isinstance(row, Mapping) else row[0]
            if cid is not None:
                affected.add(cast(UUID, cid))
    if not affected:
        return 0
    comp_list = sorted(affected, key=str)
    resource_names = [f"standings-sync:{cid}" for cid in comp_list]
    connection.execute(
        """
        UPDATE football.product_provider_refresh_state
        SET next_attempt_at = clock_timestamp(),
            failed_requests = 0
        WHERE resource_name = ANY(%s::text[])
          AND (
              last_error LIKE 'UNMAPPED_TEAM%%'
              OR last_error LIKE 'AMBIGUOUS_IDENTITY%%'
              OR last_error LIKE 'INCOMPLETE_TABLE%%'
              OR last_error LIKE 'DUPLICATE_DATA%%'
          )
        """,
        (resource_names,),
    )
    from football.product.standings_backfill import sync_latest_product_standings_from_snapshots

    return sync_latest_product_standings_from_snapshots(connection, competition_ids=comp_list)
