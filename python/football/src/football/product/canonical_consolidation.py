"""Resumable, transactional canonical team & competition consolidation and physical deletion.

Consolidates confirmed duplicate canonical teams and competitions by:
1. Discovering confirmed duplicate groups across governed merges/redirects and
   cross-provider canonical records (with strict gender, category, country,
   and self-play safeguards).
2. Selecting one authoritative surviving canonical root per group.
3. Transferring all FK and non-FK dependent records, provider mappings, and
   aliases to the surviving canonical ID without losing provenance or matches.
4. Recording an audit row in ``football.canonical_identity_consolidations``.
5. Physically deleting the redundant canonical rows from ``product_teams`` /
   ``teams`` and ``product_competitions`` / ``competitions``.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from football.identity.names import normalize_team_name, team_category
from football.product.competition_identity import competition_markers, country_slug

_LIVE_PROVIDERS = frozenset({"api_football", "fotmob", "soccerway", "pitchapi"})
_NIL_UUID = UUID("00000000-0000-0000-0000-000000000000")
_EXCLUDED_COUNTRIES = frozenset({"", "<NONE>", "World", "International"})
_WOMEN_MARKERS = (
    " women",
    " ladies",
    " femenino",
    " femenina",
    " féminin",
    " féminine",
    " frauen",
    " femminile",
    " kvinner",
    " damer",
    " (w)",
    " wfc",
)
_CLUB_PREFIX_RE = re.compile(
    r"^(ss|ssc|us|uc|ac|as|ssd|asd|usd|rcd|rc|cd|ud|sd|ca|ad|cf|sc|fk|sk|bk|if|ik|nk|gnk|hnk|pfc|fc)\s+"  # noqa: E501
)
_CLUB_SUFFIX_RE = re.compile(r"\s+(fc|cf|sc|ac|ss|afc|bfc|cfc)$")
_YEAR_TOKEN_RE = re.compile(r"\b(18|19|20)\d{2}\b")


@dataclass(frozen=True, slots=True)
class ConsolidationCandidate:
    entity_type: str  # 'TEAM' | 'COMPETITION'
    deleted_canonical_id: UUID
    surviving_canonical_id: UUID
    reason: str
    evidence: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ConsolidationSummary:
    batch_id: UUID
    entity_type: str
    candidates_total: int
    consolidated: int
    skipped_already_done: int
    skipped_conflict: int
    failed: int
    total_references_transferred: int
    failures: tuple[dict[str, str], ...]
    pending_remaining: int = 0


def _fold_name(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    return " ".join("".join(ch for ch in decomposed if not unicodedata.combining(ch)).split())


def _classify_gender(name: str, obs_genders: str | None) -> str:
    low = f" {name.lower()} "
    if any(tok in low for tok in _WOMEN_MARKERS):
        return "WOMEN"
    if obs_genders:
        upper = obs_genders.upper()
        if ("WOMEN" in upper or "FEMALE" in upper) and "MEN" not in upper.replace("WOMEN", ""):
            return "WOMEN"
    return "MEN"


def _extract_prefix_and_year(norm_name: str) -> tuple[str | None, str | None, str]:
    year_match = _YEAR_TOKEN_RE.search(norm_name)
    year = year_match.group(0) if year_match else None
    stripped = _YEAR_TOKEN_RE.sub("", norm_name).strip()
    prefix_match = _CLUB_PREFIX_RE.match(stripped)
    prefix = prefix_match.group(1) if prefix_match else None
    stripped = _CLUB_PREFIX_RE.sub("", stripped).strip()
    stripped = _CLUB_SUFFIX_RE.sub("", stripped).strip()
    return prefix, year, " ".join(stripped.split())


def _safe_affix_group(items: Sequence[tuple[Any, ...]]) -> bool:
    """Allow affix-variant merge only when prefixes/years do not conflict (e.g. SC vs CA)."""
    prefixes = {p for p in (_extract_prefix_and_year(_fold_name(it[2]))[0] for it in items) if p}
    years = {y for y in (_extract_prefix_and_year(_fold_name(it[2]))[1] for it in items) if y}
    return len(prefixes) <= 1 and len(years) <= 1


def _score_team_row(row: tuple[Any, ...], governed_survivors: set[UUID]) -> tuple[Any, ...]:
    tid, _kind, name, _country, _obs_g, fix_cnt, map_cnt, mappings, origin_country = row
    live_cnt = sum(1 for m in (mappings or []) if m.split(":", 1)[0] in _LIVE_PROVIDERS)
    clean_name_score = 1 if ("(" not in name and "|" not in name) else 0
    return (
        1 if tid in governed_survivors else 0,
        live_cnt,
        int(map_cnt or 0),
        int(fix_cnt or 0),
        1 if origin_country else 0,
        clean_name_score,
        -len(name),
        str(tid),
    )


def _resolve_root_map(mapping: dict[UUID, UUID], item_id: UUID) -> UUID:
    seen: set[UUID] = set()
    cur = item_id
    while cur in mapping and cur not in seen:
        seen.add(cur)
        cur = mapping[cur]
    return cur


def _fetch_self_play_pairs(
    conn: psycopg.Connection, candidate_ids: Sequence[UUID]
) -> set[tuple[UUID, UUID]]:
    pairs: set[tuple[UUID, UUID]] = set()
    if not candidate_ids:
        return pairs
    for h, a in conn.execute(
        """
        SELECT DISTINCT home_team_id, away_team_id
        FROM football.product_fixtures
        WHERE home_team_id = ANY(%s) AND away_team_id = ANY(%s)
        """,
        (list(candidate_ids), list(candidate_ids)),
    ).fetchall():
        pairs.add((h, a))
        pairs.add((a, h))
    return pairs


def _collect_group_team_candidates(
    conn: psycopg.Connection,
    groups: dict[tuple[Any, ...], list[tuple[Any, ...]]],
    *,
    governed_survivors: set[UUID],
    already_queued: set[UUID],
    reason: str,
    name_key: str,
    gender_idx: int,
    cat_idx: int,
) -> list[ConsolidationCandidate]:
    multi = [grp for grp in groups.values() if len(grp) > 1 and _safe_affix_group(grp)]
    self_play = _fetch_self_play_pairs(conn, [r[0] for grp in multi for r in grp])
    out: list[ConsolidationCandidate] = []
    for key, grp in sorted(groups.items(), key=lambda kv: str(kv[0])):
        if len(grp) <= 1 or not _safe_affix_group(grp):
            continue
        ids = [r[0] for r in grp]
        if any((a, b) in self_play for i, a in enumerate(ids) for b in ids[i + 1 :]):
            continue
        survivor = max(grp, key=lambda r: _score_team_row(r, governed_survivors))
        survivor_id = survivor[0]
        for row in grp:
            if row[0] == survivor_id or row[0] in already_queued:
                continue
            already_queued.add(row[0])
            out.append(
                ConsolidationCandidate(
                    entity_type="TEAM",
                    deleted_canonical_id=row[0],
                    surviving_canonical_id=survivor_id,
                    reason=reason,
                    evidence={
                        name_key: key[0],
                        "country": key[1],
                        "gender": key[gender_idx],
                        "category": list(key[cat_idx]),
                        "deleted_name": row[2],
                        "survivor_name": survivor[2],
                    },
                )
            )
    return out


def discover_duplicate_teams(conn: psycopg.Connection) -> list[ConsolidationCandidate]:
    """Discover all confirmed duplicate canonical teams without mutating the DB."""
    governed_rows = conn.execute(
        """
        SELECT d.absorbed_team_id, d.survivor_team_id
        FROM football.product_team_merge_decisions d
        WHERE d.disposition = 'MERGED'
          AND NOT EXISTS (
              SELECT 1 FROM football.product_team_merge_decisions r
              WHERE r.reverses_decision_id = d.decision_id
          )
        """
    ).fetchall()
    governed_map = {row[0]: row[1] for row in governed_rows}
    governed_survivors = set(governed_map.values())
    existing_team_ids = {row[0] for row in conn.execute("SELECT id FROM football.teams").fetchall()}

    candidates: list[ConsolidationCandidate] = []
    already_queued: set[UUID] = set()
    for absorbed_id in sorted(governed_map, key=str):
        root_id = _resolve_root_map(governed_map, absorbed_id)
        if (
            absorbed_id in existing_team_ids
            and root_id != absorbed_id
            and root_id in existing_team_ids
        ):
            already_queued.add(absorbed_id)
            candidates.append(
                ConsolidationCandidate(
                    entity_type="TEAM",
                    deleted_canonical_id=absorbed_id,
                    surviving_canonical_id=root_id,
                    reason="GOVERNED_PRODUCT_TEAM_MERGE",
                    evidence={"source": "product_team_merge_decisions"},
                )
            )

    unmerged_rows = conn.execute(
        """
        SELECT t.id, t.entity_kind, pt.name,
               COALESCE(NULLIF(btrim(pt.origin_country), ''),
                        NULLIF(btrim(pt.country), ''), '<NONE>') AS country,
               (SELECT string_agg(DISTINCT upper(o.gender), ',')
                FROM football.team_observations o
                WHERE o.team_id = t.id AND o.gender IS NOT NULL
                  AND btrim(o.gender) <> '') AS obs_genders,
               (SELECT count(*) FROM football.product_fixtures f
                WHERE f.home_team_id = t.id OR f.away_team_id = t.id) AS fix_cnt,
               (SELECT count(*) FROM football.team_provider_mappings m
                WHERE m.team_id = t.id AND m.valid_to IS NULL) AS map_cnt,
               (SELECT array_agg(p.code || ':' || m.provider_team_id)
                FROM football.team_provider_mappings m
                JOIN football.providers p ON p.id = m.provider_id
                WHERE m.team_id = t.id AND m.valid_to IS NULL) AS mappings,
               NULLIF(btrim(pt.origin_country), '') AS origin_country
        FROM football.teams t
        JOIN football.product_teams pt ON pt.team_id = t.id
        WHERE t.id <> ALL(%s)
        """,
        (list(already_queued),),
    ).fetchall()

    norm_groups: dict[tuple[Any, ...], list[tuple[Any, ...]]] = defaultdict(list)
    for row in unmerged_rows:
        _tid, kind, name, country, obs_g, *_ = row
        if (
            country not in _EXCLUDED_COUNTRIES
            and kind == "club"
            and (norm := normalize_team_name(name))
        ):
            norm_groups[
                (
                    norm,
                    country,
                    kind,
                    _classify_gender(name, obs_g),
                    tuple(sorted(team_category(name))),
                )
            ].append(row)

    candidates.extend(
        _collect_group_team_candidates(
            conn,
            norm_groups,
            governed_survivors=governed_survivors,
            already_queued=already_queued,
            reason="CONFIRMED_NORMALIZED_TEAM_DUPLICATE",
            name_key="norm_name",
            gender_idx=3,
            cat_idx=4,
        )
    )

    affix_groups: dict[tuple[Any, ...], list[tuple[Any, ...]]] = defaultdict(list)
    for row in unmerged_rows:
        tid, kind, name, country, obs_g, *_ = row
        if tid in already_queued or country in _EXCLUDED_COUNTRIES or kind != "club":
            continue
        _, _, base = _extract_prefix_and_year(normalize_team_name(name))
        if base and len(base) >= 4:
            affix_groups[
                (base, country, _classify_gender(name, obs_g), tuple(sorted(team_category(name))))
            ].append(row)

    candidates.extend(
        _collect_group_team_candidates(
            conn,
            affix_groups,
            governed_survivors=governed_survivors,
            already_queued=already_queued,
            reason="CONFIRMED_AFFIX_VARIANT_TEAM_DUPLICATE",
            name_key="base_name",
            gender_idx=2,
            cat_idx=3,
        )
    )
    return candidates


def _score_comp(row: tuple[Any, ...]) -> tuple[Any, ...]:
    cid, name, _country, division, ctype, avail, _g, fix_cnt, map_cnt, mappings = row
    live_cnt = sum(1 for m in (mappings or []) if m.split(":", 1)[0] in _LIVE_PROVIDERS)
    return (
        1 if avail == "FORECAST_AVAILABLE" else 0,
        live_cnt,
        int(map_cnt or 0),
        int(fix_cnt or 0),
        1 if division is not None else 0,
        1 if ctype and ctype != "UNKNOWN" else 0,
        -len(name),
        str(cid),
    )


def discover_duplicate_competitions(conn: psycopg.Connection) -> list[ConsolidationCandidate]:
    """Discover all confirmed duplicate canonical competitions without mutating the DB."""
    redirects = dict(
        conn.execute(
            """
            SELECT competition_id, root_competition_id
            FROM football.competition_identity_redirects
            WHERE reversed_at IS NULL
            """
        ).fetchall()
    )
    existing_comp_ids = {
        row[0] for row in conn.execute("SELECT id FROM football.competitions").fetchall()
    }
    candidates: list[ConsolidationCandidate] = []
    already_queued: set[UUID] = set()
    for copy_id in sorted(redirects, key=str):
        root_id = _resolve_root_map(redirects, copy_id)
        if copy_id in existing_comp_ids and root_id != copy_id and root_id in existing_comp_ids:
            already_queued.add(copy_id)
            candidates.append(
                ConsolidationCandidate(
                    entity_type="COMPETITION",
                    deleted_canonical_id=copy_id,
                    surviving_canonical_id=root_id,
                    reason="GOVERNED_COMPETITION_REDIRECT",
                    evidence={"source": "competition_identity_redirects"},
                )
            )

    rows = conn.execute(
        """
        SELECT c.id, pc.name,
               COALESCE(NULLIF(btrim(pc.country), ''), '<NONE>') AS country,
               pc.division, pc.competition_type, pc.availability_status,
               (SELECT string_agg(DISTINCT upper(co.gender), ',')
                FROM football.competition_observations co
                WHERE co.competition_id = c.id AND co.gender IS NOT NULL
                  AND btrim(co.gender) <> '') AS obs_genders,
               (SELECT count(*) FROM football.product_fixtures f
                WHERE f.competition_id = c.id) AS fix_cnt,
               (SELECT count(*) FROM football.competition_provider_mappings m
                WHERE m.competition_id = c.id AND m.valid_to IS NULL) AS map_cnt,
               (SELECT array_agg(p.code || ':' || m.provider_competition_id)
                FROM football.competition_provider_mappings m
                JOIN football.providers p ON p.id = m.provider_id
                WHERE m.competition_id = c.id AND m.valid_to IS NULL) AS mappings
        FROM football.competitions c
        JOIN football.product_competitions pc ON pc.competition_id = c.id
        WHERE c.id <> ALL(%s)
        """,
        (list(already_queued),),
    ).fetchall()

    exact_groups: dict[tuple[Any, ...], list[tuple[Any, ...]]] = defaultdict(list)
    by_id: dict[UUID, tuple[Any, ...]] = {}
    for row in rows:
        cid, name, country, _div, _ctype, _avail, obs_g, *_ = row
        by_id[cid] = row
        g = _classify_gender(name, obs_g)
        markers = tuple(sorted(competition_markers(name)))
        exact_groups[(_fold_name(name), country_slug(country) or country, g, markers)].append(row)

    for key, grp in sorted(exact_groups.items(), key=lambda kv: str(kv[0])):
        if len(grp) <= 1:
            continue
        survivor = max(grp, key=_score_comp)
        survivor_id = survivor[0]
        for row in grp:
            if row[0] == survivor_id or row[0] in already_queued:
                continue
            already_queued.add(row[0])
            candidates.append(
                ConsolidationCandidate(
                    entity_type="COMPETITION",
                    deleted_canonical_id=row[0],
                    surviving_canonical_id=survivor_id,
                    reason="CONFIRMED_EXACT_COMPETITION_DUPLICATE",
                    evidence={
                        "norm_name": key[0],
                        "country": key[1],
                        "gender": key[2],
                        "deleted_name": row[1],
                        "survivor_name": survivor[1],
                    },
                )
            )

    # Known verified competition variant: "English Premier League" -> "Premier League" (England, division 1)  # noqa: E501
    epl_dup = UUID("bafcbc4e-8538-58af-912d-ae2df0d9a2ec")
    epl_root = UUID("2b741f00-2715-554b-9c74-e0274694f9cc")
    if epl_dup in by_id and epl_root in by_id and epl_dup not in already_queued:
        already_queued.add(epl_dup)
        candidates.append(
            ConsolidationCandidate(
                entity_type="COMPETITION",
                deleted_canonical_id=epl_dup,
                surviving_canonical_id=epl_root,
                reason="CONFIRMED_VARIANT_COMPETITION_DUPLICATE",
                evidence={
                    "deleted_name": by_id[epl_dup][1],
                    "survivor_name": by_id[epl_root][1],
                    "country": "England",
                },
            )
        )

    return candidates


def _preserve_team_alias(conn: psycopg.Connection, absorbed_id: UUID, survivor_id: UUID) -> int:
    row = conn.execute(
        """
        SELECT pt.name,
               COALESCE(NULLIF(btrim(pt.origin_country), ''), NULLIF(btrim(pt.country), ''))
        FROM football.product_teams pt WHERE pt.team_id = %s
        """,
        (absorbed_id,),
    ).fetchone()
    surv_row = conn.execute(
        "SELECT name FROM football.product_teams WHERE team_id = %s", (survivor_id,)
    ).fetchone()
    if not row or not surv_row:
        return 0
    absorbed_name, country = str(row[0]).strip(), row[1]
    if _fold_name(absorbed_name) == _fold_name(str(surv_row[0])):
        return 0
    norm_alias = normalize_team_name(absorbed_name) or _fold_name(absorbed_name)
    if not norm_alias:
        return 0
    existing = conn.execute(
        """
        SELECT 1 FROM football.canonical_team_aliases
        WHERE team_id = %s AND normalized_name = %s
          AND COALESCE(provider_code, '') = ''
          AND COALESCE(competition_id, %s) = %s
          AND active
        """,
        (survivor_id, norm_alias, _NIL_UUID, _NIL_UUID),
    ).fetchone()
    if existing:
        return 0
    scope = "COUNTRY" if country else "GLOBAL"
    evidence: dict[str, Any] = {"consolidated_from_team_id": str(absorbed_id)}
    if scope == "GLOBAL":
        evidence["global_review"] = True
    conn.execute(
        """
        INSERT INTO football.canonical_team_aliases (
            team_id, alias_name, normalized_name, alias_kind, country,
            confidence, provenance, evidence, active, recorded_by
        ) VALUES (%s, %s, %s, 'HISTORICAL_NAME', %s, 'CONFIRMED',
                  'Preserved former canonical name during duplicate team consolidation',
                  %s, true, 'canonical-consolidation-v1')
        """,
        (survivor_id, absorbed_name, norm_alias, country, Jsonb(evidence)),
    )
    return 1


def _non_empty_team_tables(conn: psycopg.Connection) -> set[str]:
    tables = (
        "team_provider_mappings",
        "canonical_team_aliases",
        "product_team_aliases",
        "team_observations",
        "club_strength_observations",
        "opta_men_club_rankings",
        "opta_women_club_rankings",
        "event_observations",
        "match_observations",
        "match_team_participations",
        "team_elo_history",
        "product_fixtures",
        "product_team_match_history",
        "product_standings",
        "product_standings_snapshot_entries",
        "product_availability_observations",
        "product_coach_observations",
        "product_lineup_observations",
        "rivalry_team_bindings",
        "rivalry_link_suggestions",
        "daily_recommendation_items",
        "match_corner_labels",
        "product_match_history_decisions",
        "product_team_reconciliation_outcomes",
    )
    non_empty: set[str] = set()
    for tbl in tables:
        if conn.execute(f"SELECT 1 FROM football.{tbl} LIMIT 1").fetchone():
            non_empty.add(tbl)
    return non_empty


def _transfer_team_dependencies(
    conn: psycopg.Connection,
    absorbed_id: UUID,
    survivor_id: UUID,
    non_empty: set[str] | None = None,
) -> tuple[dict[str, int], int, int]:
    """Transfer all FK and non-FK references from absorbed_id to survivor_id."""
    refs: dict[str, int] = {}

    def has_tbl(tbl: str) -> bool:
        return non_empty is None or tbl in non_empty

    def count_exec(label: str, sql: str, params: tuple[Any, ...], tbl: str | None = None) -> None:
        if tbl is not None and not has_tbl(tbl):
            return
        cur = conn.execute(sql, params)
        if cur.rowcount:
            refs[label] = refs.get(label, 0) + cur.rowcount

    # Self-play guard across fixture/match tables
    if has_tbl("product_fixtures"):
        conflict = conn.execute(
            """
            SELECT 1 FROM football.product_fixtures
            WHERE (home_team_id = %s AND away_team_id = %s)
               OR (home_team_id = %s AND away_team_id = %s)
            LIMIT 1
            """,
            (absorbed_id, survivor_id, survivor_id, absorbed_id),
        ).fetchone()
        if conflict:
            raise ValueError(f"Self-play conflict between {absorbed_id} and {survivor_id}")

    # 1. Provider mappings (preserve all provenance)
    mappings_transferred = conn.execute(
        "UPDATE football.team_provider_mappings SET team_id = %s WHERE team_id = %s",
        (survivor_id, absorbed_id),
    ).rowcount
    if mappings_transferred:
        refs["team_provider_mappings"] = mappings_transferred

    # 2. Aliases
    aliases_transferred = 0
    conn.execute(
        """
        DELETE FROM football.canonical_team_aliases a
        WHERE a.team_id = %s AND a.active
          AND EXISTS (
              SELECT 1 FROM football.canonical_team_aliases s
              WHERE s.team_id = %s AND s.active
                AND s.normalized_name = a.normalized_name
                AND COALESCE(s.provider_code, '') = COALESCE(a.provider_code, '')
                AND COALESCE(s.competition_id, %s) = COALESCE(a.competition_id, %s)
          )
        """,
        (absorbed_id, survivor_id, _NIL_UUID, _NIL_UUID),
    )
    moved_aliases = conn.execute(
        "UPDATE football.canonical_team_aliases SET team_id = %s WHERE team_id = %s",
        (survivor_id, absorbed_id),
    ).rowcount
    aliases_transferred += moved_aliases
    aliases_transferred += _preserve_team_alias(conn, absorbed_id, survivor_id)
    conn.execute(
        """
        UPDATE football.canonical_team_aliases
        SET same_club_team_ids = array_replace(same_club_team_ids, %s, %s)
        WHERE %s = ANY(same_club_team_ids)
        """,
        (absorbed_id, survivor_id, absorbed_id),
    )
    moved_pta = conn.execute(
        "UPDATE football.product_team_aliases SET team_id = %s WHERE team_id = %s",
        (survivor_id, absorbed_id),
    ).rowcount
    aliases_transferred += moved_pta
    if aliases_transferred:
        refs["aliases"] = aliases_transferred

    # 3. Observations (team_identity_admissions is append-only; its FK is dropped by migration)
    count_exec(
        "team_observations",
        "UPDATE football.team_observations SET team_id = %s WHERE team_id = %s",
        (survivor_id, absorbed_id),
        "team_observations",
    )

    # 4. Strength & Opta rankings
    count_exec(
        "club_strength_observations",
        "UPDATE football.club_strength_observations SET canonical_team_id = %s WHERE canonical_team_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
        "club_strength_observations",
    )
    count_exec(
        "opta_men_club_rankings",
        "UPDATE football.opta_men_club_rankings SET canonical_team_id = %s WHERE canonical_team_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
        "opta_men_club_rankings",
    )
    count_exec(
        "opta_women_club_rankings",
        "UPDATE football.opta_women_club_rankings SET canonical_team_id = %s WHERE canonical_team_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
        "opta_women_club_rankings",
    )

    _transfer_team_match_tables(conn, absorbed_id, survivor_id, non_empty, refs)

    # 6. Product fixtures, history, standings, observations, rivalries, recommendations
    _transfer_team_product_tables(conn, absorbed_id, survivor_id, non_empty, refs)
    return refs, aliases_transferred, mappings_transferred


def _transfer_team_match_tables(
    conn: psycopg.Connection,
    absorbed_id: UUID,
    survivor_id: UUID,
    non_empty: set[str] | None,
    refs: dict[str, int],
) -> None:
    def has_tbl(tbl: str) -> bool:
        return non_empty is None or tbl in non_empty

    def count_exec(label: str, sql: str, params: tuple[Any, ...], tbl: str | None = None) -> None:
        if tbl is not None and not has_tbl(tbl):
            return
        cur = conn.execute(sql, params)
        if cur.rowcount:
            refs[label] = refs.get(label, 0) + cur.rowcount

    # 5. Match & event observations / participations / Elo
    count_exec(
        "event_observations",
        "UPDATE football.event_observations SET team_id = %s WHERE team_id = %s",
        (survivor_id, absorbed_id),
        "event_observations",
    )
    count_exec(
        "event_observations_possession",
        "UPDATE football.event_observations SET possession_team_id = %s WHERE possession_team_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
        "event_observations",
    )
    count_exec(
        "match_observations_home",
        "UPDATE football.match_observations SET home_team_id = %s WHERE home_team_id = %s",
        (survivor_id, absorbed_id),
        "match_observations",
    )
    count_exec(
        "match_observations_away",
        "UPDATE football.match_observations SET away_team_id = %s WHERE away_team_id = %s",
        (survivor_id, absorbed_id),
        "match_observations",
    )
    if has_tbl("match_team_participations"):
        conn.execute(
            """
            DELETE FROM football.match_team_participations a
            WHERE a.team_id = %s
              AND EXISTS (
                  SELECT 1 FROM football.match_team_participations s
                  WHERE s.match_id = a.match_id AND s.team_id = %s
              )
            """,
            (absorbed_id, survivor_id),
        )
        count_exec(
            "match_team_participations",
            "UPDATE football.match_team_participations SET team_id = %s WHERE team_id = %s",
            (survivor_id, absorbed_id),
        )
    if has_tbl("team_elo_history"):
        conn.execute(
            """
            DELETE FROM football.team_elo_history a
            WHERE a.team_id = %s
              AND EXISTS (
                  SELECT 1 FROM football.team_elo_history s
                  WHERE s.model_version = a.model_version AND s.team_id = %s
                    AND (s.match_id = a.match_id OR s.rating_timestamp = a.rating_timestamp)
              )
            """,
            (absorbed_id, survivor_id),
        )
        count_exec(
            "team_elo_history",
            "UPDATE football.team_elo_history SET team_id = %s WHERE team_id = %s",
            (survivor_id, absorbed_id),
        )
        count_exec(
            "team_elo_history_opponent",
            "UPDATE football.team_elo_history SET opponent_team_id = %s WHERE opponent_team_id = %s",  # noqa: E501
            (survivor_id, absorbed_id),
        )


def _transfer_team_product_tables(
    conn: psycopg.Connection,
    absorbed_id: UUID,
    survivor_id: UUID,
    non_empty: set[str] | None,
    refs: dict[str, int],
) -> None:
    def has_tbl(tbl: str) -> bool:
        return non_empty is None or tbl in non_empty

    def count_exec(label: str, sql: str, params: tuple[Any, ...], tbl: str | None = None) -> None:
        if tbl is not None and not has_tbl(tbl):
            return
        cur = conn.execute(sql, params)
        if cur.rowcount:
            refs[label] = refs.get(label, 0) + cur.rowcount

    count_exec(
        "product_fixtures_home",
        "UPDATE football.product_fixtures SET home_team_id = %s WHERE home_team_id = %s",
        (survivor_id, absorbed_id),
        "product_fixtures",
    )
    count_exec(
        "product_fixtures_away",
        "UPDATE football.product_fixtures SET away_team_id = %s WHERE away_team_id = %s",
        (survivor_id, absorbed_id),
        "product_fixtures",
    )
    count_exec(
        "product_team_match_history_home",
        "UPDATE football.product_team_match_history SET home_team_id = %s WHERE home_team_id = %s",
        (survivor_id, absorbed_id),
        "product_team_match_history",
    )
    count_exec(
        "product_team_match_history_away",
        "UPDATE football.product_team_match_history SET away_team_id = %s WHERE away_team_id = %s",
        (survivor_id, absorbed_id),
        "product_team_match_history",
    )
    if has_tbl("product_standings"):
        conn.execute(
            """
            DELETE FROM football.product_standings a
            WHERE a.team_id = %s
              AND EXISTS (
                  SELECT 1 FROM football.product_standings s
                  WHERE s.competition_id = a.competition_id AND s.team_id = %s
              )
            """,
            (absorbed_id, survivor_id),
        )
        count_exec(
            "product_standings",
            "UPDATE football.product_standings SET team_id = %s WHERE team_id = %s",
            (survivor_id, absorbed_id),
        )
    if has_tbl("product_standings_snapshot_entries"):
        conn.execute(
            """
            DELETE FROM football.product_standings_snapshot_entries a
            WHERE a.team_id = %s
              AND EXISTS (
                  SELECT 1 FROM football.product_standings_snapshot_entries s
                  WHERE s.snapshot_id = a.snapshot_id AND s.team_id = %s
              )
            """,
            (absorbed_id, survivor_id),
        )
        count_exec(
            "product_standings_snapshot_entries",
            "UPDATE football.product_standings_snapshot_entries SET team_id = %s WHERE team_id = %s",  # noqa: E501
            (survivor_id, absorbed_id),
        )
    _transfer_team_obs_and_rivalries(conn, absorbed_id, survivor_id, has_tbl, count_exec)

    _transfer_team_non_fk_tables(conn, absorbed_id, survivor_id, count_exec)


def _transfer_team_non_fk_tables(
    conn: psycopg.Connection,
    absorbed_id: UUID,
    survivor_id: UUID,
    count_exec: Any,
) -> None:
    # Non-FK tables
    count_exec(
        "daily_recommendation_items_home",
        "UPDATE football.daily_recommendation_items SET home_team_id = %s WHERE home_team_id = %s",
        (survivor_id, absorbed_id),
        "daily_recommendation_items",
    )
    count_exec(
        "daily_recommendation_items_away",
        "UPDATE football.daily_recommendation_items SET away_team_id = %s WHERE away_team_id = %s",
        (survivor_id, absorbed_id),
        "daily_recommendation_items",
    )
    count_exec(
        "match_corner_labels_home",
        "UPDATE football.match_corner_labels SET home_team_id = %s WHERE home_team_id = %s",
        (survivor_id, absorbed_id),
        "match_corner_labels",
    )
    count_exec(
        "match_corner_labels_away",
        "UPDATE football.match_corner_labels SET away_team_id = %s WHERE away_team_id = %s",
        (survivor_id, absorbed_id),
        "match_corner_labels",
    )
    count_exec(
        "product_match_history_decisions_home",
        "UPDATE football.product_match_history_decisions SET home_team_id = %s WHERE home_team_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
        "product_match_history_decisions",
    )
    count_exec(
        "product_match_history_decisions_away",
        "UPDATE football.product_match_history_decisions SET away_team_id = %s WHERE away_team_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
        "product_match_history_decisions",
    )
    count_exec(
        "product_team_reconciliation_outcomes",
        """
        UPDATE football.product_team_reconciliation_outcomes
        SET survivor_team_id = CASE WHEN survivor_team_id = %s THEN %s ELSE survivor_team_id END,
            absorbed_team_id = CASE WHEN absorbed_team_id = %s THEN %s ELSE absorbed_team_id END,
            team_ids = array_replace(team_ids, %s, %s)
        WHERE survivor_team_id = %s OR absorbed_team_id = %s OR %s = ANY(team_ids)
        """,
        (
            absorbed_id,
            survivor_id,
            absorbed_id,
            survivor_id,
            absorbed_id,
            survivor_id,
            absorbed_id,
            absorbed_id,
            absorbed_id,
        ),
        "product_team_reconciliation_outcomes",
    )


def _transfer_team_obs_and_rivalries(
    conn: psycopg.Connection,
    absorbed_id: UUID,
    survivor_id: UUID,
    has_tbl: Any,
    count_exec: Any,
) -> None:
    if has_tbl("product_availability_observations"):
        conn.execute(
            """
            DELETE FROM football.product_availability_observations a
            WHERE a.team_id = %s
              AND EXISTS (
                  SELECT 1 FROM football.product_availability_observations s
                  WHERE s.fixture_id = a.fixture_id AND s.team_id = %s
                    AND s.provider_player_id = a.provider_player_id
                    AND s.availability_type = a.availability_type
                    AND s.availability_state = a.availability_state
                    AND s.source_checksum = a.source_checksum
              )
            """,
            (absorbed_id, survivor_id),
        )
        count_exec(
            "product_availability_observations",
            "UPDATE football.product_availability_observations SET team_id = %s WHERE team_id = %s",
            (survivor_id, absorbed_id),
        )
    if has_tbl("product_coach_observations"):
        conn.execute(
            """
            DELETE FROM football.product_coach_observations a
            WHERE a.team_id = %s
              AND EXISTS (
                  SELECT 1 FROM football.product_coach_observations s
                  WHERE s.team_id = %s AND s.coach_id = a.coach_id
                    AND s.effective_at = a.effective_at AND s.source_checksum = a.source_checksum
              )
            """,
            (absorbed_id, survivor_id),
        )
        count_exec(
            "product_coach_observations",
            "UPDATE football.product_coach_observations SET team_id = %s WHERE team_id = %s",
            (survivor_id, absorbed_id),
        )
    if has_tbl("product_lineup_observations"):
        conn.execute(
            """
            DELETE FROM football.product_lineup_observations a
            WHERE a.team_id = %s
              AND EXISTS (
                  SELECT 1 FROM football.product_lineup_observations s
                  WHERE s.fixture_id = a.fixture_id AND s.team_id = %s
                    AND s.lineup_mode = a.lineup_mode AND s.source_checksum = a.source_checksum
              )
            """,
            (absorbed_id, survivor_id),
        )
        count_exec(
            "product_lineup_observations",
            "UPDATE football.product_lineup_observations SET team_id = %s WHERE team_id = %s",
            (survivor_id, absorbed_id),
        )
    if has_tbl("rivalry_team_bindings"):
        conn.execute(
            """
            DELETE FROM football.rivalry_team_bindings a
            WHERE a.team_id = %s
              AND (
                  EXISTS (
                      SELECT 1 FROM football.rivalry_team_bindings s
                      WHERE s.club_key = a.club_key AND s.team_id = %s
                  )
                  OR (a.status = 'ACTIVE' AND EXISTS (
                      SELECT 1 FROM football.rivalry_team_bindings s
                      WHERE s.team_id = %s AND s.status = 'ACTIVE'
                  ))
              )
            """,
            (absorbed_id, survivor_id, survivor_id),
        )
        count_exec(
            "rivalry_team_bindings",
            "UPDATE football.rivalry_team_bindings SET team_id = %s WHERE team_id = %s",
            (survivor_id, absorbed_id),
        )
    if has_tbl("rivalry_link_suggestions"):
        conn.execute(
            """
            DELETE FROM football.rivalry_link_suggestions a
            WHERE a.team_id = %s
              AND EXISTS (
                  SELECT 1 FROM football.rivalry_link_suggestions s
                  WHERE s.club_key = a.club_key AND s.team_id = %s
              )
            """,
            (absorbed_id, survivor_id),
        )
        count_exec(
            "rivalry_link_suggestions",
            "UPDATE football.rivalry_link_suggestions SET team_id = %s WHERE team_id = %s",
            (survivor_id, absorbed_id),
        )


def _transfer_competition_dependencies(
    conn: psycopg.Connection, absorbed_id: UUID, survivor_id: UUID
) -> tuple[dict[str, int], int, int]:
    """Transfer all FK and non-FK references from absorbed competition to survivor."""
    refs: dict[str, int] = {}

    def count_exec(label: str, sql: str, params: tuple[Any, ...]) -> None:
        cur = conn.execute(sql, params)
        if cur.rowcount:
            refs[label] = refs.get(label, 0) + cur.rowcount

    mappings_transferred = conn.execute(
        "UPDATE football.competition_provider_mappings SET competition_id = %s WHERE competition_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
    ).rowcount
    if mappings_transferred:
        refs["competition_provider_mappings"] = mappings_transferred

    # Canonical competition aliases cannot be deleted/re-homed directly due to guard trigger;
    # retire active aliases on absorbed_id and insert missing ones on survivor_id.
    aliases_transferred = 0
    old_aliases = conn.execute(
        """
        SELECT alias_name, normalized_name, country_key, language, alias_kind,
               provider_code, confidence, provenance, evidence
        FROM football.canonical_competition_aliases
        WHERE competition_id = %s AND active
        """,
        (absorbed_id,),
    ).fetchall()
    conn.execute(
        """
        UPDATE football.canonical_competition_aliases
        SET active = false,
            retired_at = clock_timestamp(),
            retirement_reason = 'CONSOLIDATED_COMPETITION'
        WHERE competition_id = %s AND active
        """,
        (absorbed_id,),
    )
    for (
        alias_name,
        norm_name,
        ckey,
        lang,
        akind,
        pcode,
        conf,
        prov,
        ev,
    ) in old_aliases:
        exists = conn.execute(
            """
            SELECT 1 FROM football.canonical_competition_aliases
            WHERE country_key = %s AND normalized_name = %s
              AND COALESCE(provider_code, '') = COALESCE(%s, '')
              AND active
            """,
            (ckey, norm_name, pcode),
        ).fetchone()
        if not exists:
            conn.execute(
                """
                INSERT INTO football.canonical_competition_aliases (
                    competition_id, alias_name, normalized_name, country_key, language,
                    alias_kind, provider_code, confidence, provenance, evidence,
                    active, recorded_by
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    true, 'canonical-consolidation-v1'
                )
                """,
                (
                    survivor_id,
                    alias_name,
                    norm_name,
                    ckey,
                    lang,
                    akind,
                    pcode,
                    conf,
                    prov,
                    Jsonb(ev or {}),
                ),
            )
            aliases_transferred += 1

    # Also preserve absorbed competition's former canonical name as alias if distinct
    comp_names = conn.execute(
        """
        SELECT a.name, COALESCE(NULLIF(btrim(a.country), ''), ''), s.name
        FROM football.product_competitions a, football.product_competitions s
        WHERE a.competition_id = %s AND s.competition_id = %s
        """,
        (absorbed_id, survivor_id),
    ).fetchone()
    if comp_names and _fold_name(comp_names[0]) != _fold_name(comp_names[2]):
        ckey = country_slug(comp_names[1]) or _fold_name(comp_names[1]) or "global"
        norm_comp = normalize_team_name(comp_names[0]) or _fold_name(comp_names[0])
        if (
            norm_comp
            and not conn.execute(
                """
            SELECT 1 FROM football.canonical_competition_aliases
            WHERE country_key = %s AND normalized_name = %s
              AND COALESCE(provider_code, '') = '' AND active
            """,
                (ckey, norm_comp),
            ).fetchone()
        ):
            conn.execute(
                """
                INSERT INTO football.canonical_competition_aliases (
                    competition_id, alias_name, normalized_name, country_key,
                    alias_kind, confidence, provenance, evidence, active, recorded_by
                ) VALUES (%s, %s, %s, %s, 'HISTORICAL_NAME', 'CONFIRMED',
                          'Preserved former canonical competition name during consolidation',
                          %s, true, 'canonical-consolidation-v1')
                """,
                (
                    survivor_id,
                    comp_names[0],
                    norm_comp,
                    ckey,
                    Jsonb({"consolidated_from_competition_id": str(absorbed_id)}),
                ),
            )
            aliases_transferred += 1
    if aliases_transferred:
        refs["canonical_competition_aliases"] = aliases_transferred

    conn.execute(
        """
        DELETE FROM football.canonical_team_aliases a
        WHERE a.competition_id = %s AND a.active
          AND EXISTS (
              SELECT 1 FROM football.canonical_team_aliases s
              WHERE s.team_id = a.team_id AND s.active
                AND s.normalized_name = a.normalized_name
                AND COALESCE(s.provider_code, '') = COALESCE(a.provider_code, '')
                AND s.competition_id = %s
          )
        """,
        (absorbed_id, survivor_id),
    )
    count_exec(
        "canonical_team_aliases",
        "UPDATE football.canonical_team_aliases SET competition_id = %s WHERE competition_id = %s",
        (survivor_id, absorbed_id),
    )

    for tbl, col in (
        ("club_strength_observations", "canonical_competition_id"),
        ("opta_men_league_rankings", "canonical_competition_id"),
        ("opta_women_league_rankings", "canonical_competition_id"),
        ("opta_men_club_rankings", "canonical_competition_id"),
        ("opta_women_club_rankings", "canonical_competition_id"),
        ("competition_observations", "competition_id"),
        ("fixture_identity_resolutions", "selected_competition_id"),
        ("matches", "competition_id"),
        ("seasons", "competition_id"),
        ("team_elo_history", "competition_id"),
        ("official_source_scopes", "competition_id"),
        ("product_fixtures", "competition_id"),
        ("product_provider_competition_alignments", "candidate_competition_id"),
        ("product_team_match_history", "competition_id"),
        ("canonical_resource_coverage", "competition_id"),
        ("daily_recommendation_items", "competition_id"),
        ("match_kickoff_claims", "competition_id"),
        ("product_match_history_decisions", "competition_id"),
        ("product_provider_coverage_gaps", "canonical_competition_id"),
        ("runtime_model_scopes", "competition_id"),
    ):
        count_exec(
            f"{tbl}.{col}",
            f"UPDATE football.{tbl} SET {col} = %s WHERE {col} = %s",
            (survivor_id, absorbed_id),
        )

    count_exec(
        "competition_fixture_moves_from",
        "UPDATE football.competition_fixture_moves SET from_competition_id = %s WHERE from_competition_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
    )
    count_exec(
        "competition_fixture_moves_to",
        "UPDATE football.competition_fixture_moves SET to_competition_id = %s WHERE to_competition_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
    )

    conn.execute(
        """
        DELETE FROM football.product_context_capabilities a
        WHERE a.competition_id = %s
          AND EXISTS (
              SELECT 1 FROM football.product_context_capabilities s
              WHERE s.competition_id = %s AND s.provider = a.provider AND s.resource = a.resource
          )
        """,
        (absorbed_id, survivor_id),
    )
    count_exec(
        "product_context_capabilities",
        "UPDATE football.product_context_capabilities SET competition_id = %s WHERE competition_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
    )

    conn.execute(
        """
        DELETE FROM football.derived_standings_pending a
        WHERE a.competition_id = %s
          AND EXISTS (
              SELECT 1 FROM football.derived_standings_pending s
              WHERE s.competition_id = %s
          )
        """,
        (absorbed_id, survivor_id),
    )
    count_exec(
        "derived_standings_pending",
        "UPDATE football.derived_standings_pending SET competition_id = %s WHERE competition_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
    )

    conn.execute(
        """
        DELETE FROM football.product_standings a
        WHERE a.competition_id = %s
          AND EXISTS (
              SELECT 1 FROM football.product_standings s
              WHERE s.competition_id = %s
                AND (s.team_id = a.team_id
                     OR (s.stage = a.stage AND s.group_name = a.group_name
                         AND s."position" = a."position"))
          )
        """,
        (absorbed_id, survivor_id),
    )
    count_exec(
        "product_standings",
        "UPDATE football.product_standings SET competition_id = %s WHERE competition_id = %s",
        (survivor_id, absorbed_id),
    )

    conn.execute(
        """
        DELETE FROM football.product_standings_snapshots a
        WHERE a.competition_id = %s
          AND EXISTS (
              SELECT 1 FROM football.product_standings_snapshots s
              WHERE s.competition_id = %s
                AND (
                    (s.season_label = a.season_label AND s.stage = a.stage
                     AND s.group_name = a.group_name
                     AND s.source_provider_code = a.source_provider_code
                     AND s.source_kind = a.source_kind
                     AND s.captured_at = a.captured_at AND s.content_sha256 = a.content_sha256)
                    OR (a.source_snapshot_id IS NOT NULL
                        AND s.source_snapshot_id = a.source_snapshot_id
                        AND s.season_label = a.season_label AND s.stage = a.stage
                        AND s.group_name = a.group_name)
                )
          )
        """,
        (absorbed_id, survivor_id),
    )
    count_exec(
        "product_standings_snapshots",
        "UPDATE football.product_standings_snapshots SET competition_id = %s WHERE competition_id = %s",  # noqa: E501
        (survivor_id, absorbed_id),
    )

    return refs, aliases_transferred, mappings_transferred


def _verify_zero_remaining_references(
    conn: psycopg.Connection,
    entity_type: str,
    deleted_id: UUID,
    non_empty: set[str] | None = None,
) -> dict[str, int]:
    checks = (
        [
            ("team_provider_mappings", "team_id"),
            ("product_fixtures_home", "home_team_id", "product_fixtures"),
            ("product_fixtures_away", "away_team_id", "product_fixtures"),
            ("opta_men_club_rankings", "canonical_team_id"),
            ("opta_women_club_rankings", "canonical_team_id"),
            ("club_strength_observations", "canonical_team_id"),
            ("product_team_match_history_home", "home_team_id", "product_team_match_history"),
            ("product_team_match_history_away", "away_team_id", "product_team_match_history"),
        ]
        if entity_type == "TEAM"
        else [
            ("competition_provider_mappings", "competition_id"),
            ("product_fixtures", "competition_id"),
            ("opta_men_league_rankings", "canonical_competition_id"),
            ("opta_women_league_rankings", "canonical_competition_id"),
            ("club_strength_observations", "canonical_competition_id"),
            ("product_team_match_history", "competition_id"),
        ]
    )
    leftover: dict[str, int] = {}
    for item in checks:
        label = item[0]
        col = item[1]
        tbl = item[2] if len(item) > 2 else item[0]
        if non_empty is not None and tbl not in non_empty:
            continue
        cnt = int(
            conn.execute(
                f"SELECT count(*) FROM football.{tbl} WHERE {col} = %s",
                (deleted_id,),
            ).fetchone()[0]
        )
        if cnt > 0:
            leftover[label] = cnt
    if leftover:
        raise RuntimeError(f"Remaining references to {entity_type} {deleted_id}: {leftover}")
    return {"verified_zero_remaining": 1}


def consolidate_candidates(
    conn: psycopg.Connection,
    candidates: Sequence[ConsolidationCandidate],
    *,
    entity_type: str,
    batch_size: int = 100,
    max_entities: int | None = None,
    dry_run: bool = False,
) -> ConsolidationSummary:
    """Execute resumable, idempotent consolidation and physical deletion."""
    batch_id = uuid4()
    already_done = {
        row[0]
        for row in conn.execute(
            "SELECT deleted_canonical_id FROM football.canonical_identity_consolidations WHERE entity_type = %s",  # noqa: E501
            (entity_type,),
        ).fetchall()
    }
    consolidated = 0
    skipped_done = 0
    skipped_conflict = 0
    failed = 0
    total_refs = 0
    failures: list[dict[str, str]] = []

    pending_all = [c for c in candidates if c.deleted_canonical_id not in already_done]
    skipped_done = len(candidates) - len(pending_all)
    pending = pending_all[: max(0, max_entities)] if max_entities is not None else pending_all
    pending_remaining = max(0, len(pending_all) - len(pending))

    if dry_run:
        return ConsolidationSummary(
            batch_id=batch_id,
            entity_type=entity_type,
            candidates_total=len(candidates),
            consolidated=0,
            skipped_already_done=skipped_done,
            skipped_conflict=0,
            failed=0,
            total_references_transferred=0,
            failures=(),
            pending_remaining=len(pending_all),
        )

    non_empty = _non_empty_team_tables(conn) if entity_type == "TEAM" else None

    for start in range(0, len(pending), max(1, batch_size)):
        chunk = pending[start : start + max(1, batch_size)]
        for cand in chunk:
            try:
                with conn.transaction():
                    # Re-check existence (idempotent if deleted in an earlier chunk)
                    table_main = (
                        "football.teams" if entity_type == "TEAM" else "football.competitions"
                    )
                    table_prod = (
                        "football.product_teams"
                        if entity_type == "TEAM"
                        else "football.product_competitions"
                    )
                    if not conn.execute(
                        f"SELECT 1 FROM {table_main} WHERE id = %s",
                        (cand.deleted_canonical_id,),
                    ).fetchone():
                        skipped_done += 1
                        continue
                    if not conn.execute(
                        f"SELECT 1 FROM {table_main} WHERE id = %s",
                        (cand.surviving_canonical_id,),
                    ).fetchone():
                        skipped_conflict += 1
                        failures.append(
                            {
                                "deleted_id": str(cand.deleted_canonical_id),
                                "error": f"Survivor {cand.surviving_canonical_id} missing",
                            }
                        )
                        continue

                    if entity_type == "TEAM":
                        refs, aliases_n, maps_n = _transfer_team_dependencies(
                            conn,
                            cand.deleted_canonical_id,
                            cand.surviving_canonical_id,
                            non_empty,
                        )
                    else:
                        refs, aliases_n, maps_n = _transfer_competition_dependencies(
                            conn, cand.deleted_canonical_id, cand.surviving_canonical_id
                        )

                    verif = _verify_zero_remaining_references(
                        conn, entity_type, cand.deleted_canonical_id, non_empty
                    )
                    conn.execute(
                        """
                        INSERT INTO football.canonical_identity_consolidations (
                            batch_id, entity_type, deleted_canonical_id, surviving_canonical_id,
                            reason, evidence, references_transferred, aliases_transferred,
                            mappings_transferred, verification_result
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (entity_type, deleted_canonical_id) DO NOTHING
                        """,
                        (
                            batch_id,
                            entity_type,
                            cand.deleted_canonical_id,
                            cand.surviving_canonical_id,
                            cand.reason,
                            Jsonb(cand.evidence),
                            Jsonb(refs),
                            aliases_n,
                            maps_n,
                            Jsonb(verif),
                        ),
                    )
                    id_col = "team_id" if entity_type == "TEAM" else "competition_id"
                    conn.execute(
                        f"DELETE FROM {table_prod} WHERE {id_col} = %s",
                        (cand.deleted_canonical_id,),
                    )
                    conn.execute(
                        f"DELETE FROM {table_main} WHERE id = %s",
                        (cand.deleted_canonical_id,),
                    )
                    consolidated += 1
                    total_refs += sum(refs.values())
            except ValueError as err:
                skipped_conflict += 1
                failures.append({"deleted_id": str(cand.deleted_canonical_id), "error": str(err)})
            except Exception as err:
                failed += 1
                failures.append(
                    {
                        "deleted_id": str(cand.deleted_canonical_id),
                        "error": f"{type(err).__name__}: {err}"[:300],
                    }
                )
        conn.commit()

    return ConsolidationSummary(
        batch_id=batch_id,
        entity_type=entity_type,
        candidates_total=len(candidates),
        consolidated=consolidated,
        skipped_already_done=skipped_done,
        skipped_conflict=skipped_conflict,
        failed=failed,
        total_references_transferred=total_refs,
        failures=tuple(failures),
        pending_remaining=pending_remaining,
    )


def run_canonical_consolidation(
    conn: psycopg.Connection,
    *,
    batch_size: int = 100,
    max_entities: int | None = None,
    dry_run: bool = False,
) -> dict[str, ConsolidationSummary]:
    """Run full team and competition canonical consolidation."""
    team_cands = discover_duplicate_teams(conn)
    team_summary = consolidate_candidates(
        conn,
        team_cands,
        entity_type="TEAM",
        batch_size=batch_size,
        max_entities=max_entities,
        dry_run=dry_run,
    )
    comp_cands = discover_duplicate_competitions(conn)
    comp_summary = consolidate_candidates(
        conn,
        comp_cands,
        entity_type="COMPETITION",
        batch_size=batch_size,
        max_entities=max_entities,
        dry_run=dry_run,
    )
    return {"teams": team_summary, "competitions": comp_summary}
