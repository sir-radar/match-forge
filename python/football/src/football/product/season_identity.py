"""Competition calendar evidence for cross-year season labels and history."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.history.fixture_identity import RESOLUTION_VERSION as LEGACY_IDENTITY_VERSION
from football.product.domain import sha256_json, stable_id

_RESOLUTION_VERSION = "ProductSeasonCalendarV1"
SEASON_CALENDAR_SUPERSESSION_VERSION = "ProductSeasonCalendarV2"


def _range_labels(start: int, end: int) -> tuple[str, ...]:
    return (
        f"{start}/{end}",
        f"{start}-{end}",
        f"{start}/{end % 100:02d}",
        f"{start}-{end % 100:02d}",
    )


def _covering_season(
    connection: Connection[Any], competition: UUID, kickoff: datetime
) -> tuple[UUID, date, date] | None:
    day = kickoff.astimezone(UTC).date()
    rows = connection.execute(
        """SELECT s.id,s.start_date,s.end_date
           FROM football.seasons s
           JOIN football.product_competitions c USING (competition_id)
           WHERE s.competition_id=%s AND c.metadata_status='VERIFIED'
             AND %s BETWEEN s.start_date AND s.end_date
           LIMIT 2""",
        (competition, day),
    ).fetchall()
    return rows[0] if len(rows) == 1 else None


def competition_season_label(
    connection: Connection[Any], competition: UUID, kickoff: datetime, label: str
) -> str:
    """Use the registered season key only when its unique dated period proves the alias."""
    if re.fullmatch(r"\d{4}[/-](?:\d{4}|\d{2})", label) is None:
        return label
    covering = _covering_season(connection, competition, kickoff)
    if covering is None:
        return label
    season, begins, ends = covering
    labels = _range_labels(begins.year, ends.year)
    if ends.year != begins.year + 1 or label not in labels:
        return label
    for candidate in (str(begins.year), *labels):
        if stable_id("season", competition, candidate) == season:
            return candidate
    return label


_HISTORY_COLLISIONS = """
SELECT h.fixture_id,f.competition_id,m.season_id,legacy.season_id,
       legacy_season.start_date,legacy_season.end_date,h.source_snapshot_id,
       f.home_team_id,f.away_team_id,
       CASE WHEN prior.member_fixture_id IS NOT NULL THEN jsonb_build_object(
         'canonical_real_fixture_id',prior.canonical_real_fixture_id,
         'resolution_version',prior.resolution_version,
         'evidence_sha256',prior.evidence_sha256) END AS previous,
       h.competition_id=f.competition_id AND legacy.competition_id=f.competition_id
           AND h.home_team_id=f.home_team_id
           AND h.away_team_id=f.away_team_id AND h.source_kickoff_precision='EXACT'
           AND (h.home_goals,h.away_goals)=(f.home_score,f.away_score)
           AND h.home_xg IS NULL AND h.away_xg IS NULL
           AND s.status='validated' AND op.code<>incoming.code
           AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                           WHERE q.fixture_id IN (f.fixture_id,h.fixture_id)
                             AND q.released_at IS NULL)
           AND NOT EXISTS (SELECT 1 FROM football.product_fixtures served
                           WHERE served.fixture_id=h.fixture_id)
           AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                           WHERE r.member_fixture_id=h.fixture_id
                             AND r.resolution_version=ANY(%(versions)s))
           AND (prior.member_fixture_id IS NULL OR
                (prior.representative_fixture_id=h.fixture_id
                 AND prior.resolution_status='UNIQUE'
                 AND prior.resolution_version=%(legacy_policy)s
                 AND prior.selected_competition_id=f.competition_id
                 AND prior.resolution_reason='ONE_CANONICAL_FIXTURE_ROW'
                 AND prior.evidence_json->'member_fixture_ids'=jsonb_build_array(h.fixture_id)
                 AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                                 WHERE r.representative_fixture_id=h.fixture_id
                                   AND r.member_fixture_id<>h.fixture_id AND r.active)))
           AND NOT EXISTS (SELECT 1 FROM football.product_fixtures other
                           WHERE other.fixture_id<>f.fixture_id AND other.kickoff_at=f.kickoff_at
                             AND (other.home_team_id IN (f.home_team_id,f.away_team_id)
                               OR other.away_team_id IN (f.home_team_id,f.away_team_id))
                             AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                                 WHERE r.member_fixture_id=other.fixture_id AND r.active
                                   AND r.resolution_status='DUPLICATE_RESOLVED'
                                   AND r.representative_fixture_id=f.fixture_id)) AS compatible
FROM football.product_effective_fixtures f
JOIN football.matches m ON m.id=f.fixture_id
JOIN football.product_team_match_history h ON h.kickoff_at=f.kickoff_at
 AND h.fixture_id<>f.fixture_id
 AND (h.home_team_id IN (f.home_team_id,f.away_team_id)
   OR h.away_team_id IN (f.home_team_id,f.away_team_id))
JOIN football.matches legacy ON legacy.id=h.fixture_id
JOIN football.seasons legacy_season
  ON legacy_season.id=legacy.season_id AND legacy_season.competition_id=legacy.competition_id
JOIN football.source_snapshots s ON s.id=h.source_snapshot_id
JOIN football.providers op ON op.id=s.provider_id AND op.code=h.source_provider_code
JOIN football.source_snapshots source ON source.id=%(snapshot)s AND source.status='validated'
JOIN football.providers incoming ON incoming.id=source.provider_id AND incoming.code=%(provider)s
LEFT JOIN football.fixture_identity_resolutions prior
  ON prior.member_fixture_id=h.fixture_id AND prior.active
WHERE f.fixture_id=%(fixture)s AND f.identity_status='VERIFIED' AND f.kickoff_at=%(kickoff)s
  AND f.status='FINISHED' AND f.result_score_basis='REGULATION_90'
  AND (f.home_score,f.away_score)=(%(home)s,%(away)s)
  AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
      WHERE r.member_fixture_id=f.fixture_id AND r.active AND
          (r.representative_fixture_id<>f.fixture_id OR r.resolution_status<>'UNIQUE'))
  AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
      WHERE r.member_fixture_id=h.fixture_id AND r.active
        AND r.resolution_status='DUPLICATE_RESOLVED' AND r.representative_fixture_id=f.fixture_id)
LIMIT 2
"""


def reconcile_cross_year_history(
    connection: Connection[Any],
    fixture: UUID,
    snapshot: UUID,
    provider: str,
    kickoff: datetime,
    score: tuple[int, int],
) -> None:
    """Retain a unique archive row as an alias of the verified serving fixture.

    The caller holds the identity admission lock and writes the qualified result
    in the same transaction. Any unproven collision still goes to the history guard.
    """
    rows = connection.execute(
        _HISTORY_COLLISIONS,
        {
            "fixture": fixture,
            "snapshot": snapshot,
            "provider": provider,
            "kickoff": kickoff,
            "home": score[0],
            "away": score[1],
            "versions": [_RESOLUTION_VERSION, SEASON_CALENDAR_SUPERSESSION_VERSION],
            "legacy_policy": LEGACY_IDENTITY_VERSION,
        },
    ).fetchall()
    if len(rows) != 1:
        return
    (
        member,
        competition,
        season,
        legacy,
        legacy_start,
        legacy_end,
        archive,
        home,
        away,
        previous,
        compatible,
    ) = rows[0]
    if not compatible:
        return
    covering = _covering_season(connection, competition, kickoff)
    if covering is None or covering[0] != season:
        return
    _, begins, ends = covering
    labels = _range_labels(begins.year, ends.year)
    if ends.year != begins.year + 1 or season not in {
        stable_id("season", competition, label) for label in (str(begins.year), *labels)
    }:
        return
    if legacy == season:
        # Archive occurrence IDs keep their native label even when new imports
        # use the verified canonical season as their foreign key.
        alias = any(
            member
            == stable_id(
                "bulk-history-match",
                competition,
                label,
                kickoff.astimezone(UTC).isoformat(),
                home,
                away,
            )
            for label in labels
        )
    else:
        alias = (legacy_start, legacy_end) == (None, None) and legacy in {
            stable_id("season", competition, label) for label in labels
        }
    if not alias:
        return
    evidence = {
        "representative_fixture_id": str(fixture),
        "member_fixture_id": str(member),
        "competition_id": str(competition),
        "kickoff_at": kickoff.isoformat(),
        "score": list(score),
        "source_snapshot_id": str(snapshot),
        "archive_snapshot_id": str(archive),
        "representative_season_id": str(season),
        "member_season_id": str(legacy),
        "season_start": begins.isoformat(),
        "season_end": ends.isoformat(),
    }
    version = _RESOLUTION_VERSION
    if previous is not None:
        _supersede_legacy_unique(connection, member, previous)
        evidence["superseded_decision"] = previous
        version = SEASON_CALENDAR_SUPERSESSION_VERSION
    connection.execute(
        """INSERT INTO football.fixture_identity_resolutions (
               canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
               resolution_status,selected_competition_id,resolution_reason,
               evidence_json,evidence_sha256,resolution_version,active,created_at)
           VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,
                   'Verified cross-year calendar and independent exact final',
                   %s,%s,%s,true,clock_timestamp())""",
        (
            fixture,
            member,
            fixture,
            competition,
            Jsonb(evidence),
            sha256_json(evidence),
            version,
        ),
    )


def _supersede_legacy_unique(
    connection: Connection[Any], member: UUID, previous: dict[str, str]
) -> None:
    """Retire exactly the verified predecessor in the same result transaction."""
    updated = connection.execute(
        """UPDATE football.fixture_identity_resolutions SET active=false
           WHERE member_fixture_id=%s AND representative_fixture_id=%s
             AND canonical_real_fixture_id=%s AND resolution_version=%s AND evidence_sha256=%s
             AND resolution_status='UNIQUE' AND active""",
        (
            member,
            member,
            previous["canonical_real_fixture_id"],
            previous["resolution_version"],
            previous["evidence_sha256"],
        ),
    ).rowcount
    if updated != 1:
        raise ValueError("verified predecessor changed before supersession")


# --- CanonicalSeasonIdentityV1: one real season, one canonical season row ------------

SEASON_IDENTITY_POLICY = "CanonicalSeasonIdentityV1"
_STAGES = ("", " - Apertura", " - Clausura")

_SEASON_ROWS = """
SELECT s.id,s.competition_id,football.product_competition_root(s.competition_id) AS root,
       s.start_date IS NOT NULL AS dated,
       min(f.kickoff_at)::date AS first_day,max(f.kickoff_at)::date AS last_day,
       count(*) AS fixtures,
       count(*) FILTER (WHERE sw.match_id IS NOT NULL) AS soccerway
FROM football.seasons s
JOIN football.matches m ON m.season_id=s.id
JOIN football.product_fixtures f ON f.fixture_id=m.id
LEFT JOIN (SELECT DISTINCT mm.match_id FROM football.match_provider_mappings mm
           JOIN football.providers p ON p.id=mm.provider_id AND p.code='soccerway'
           WHERE mm.valid_to IS NULL) sw ON sw.match_id=m.id
GROUP BY s.id,s.competition_id
"""


def _season_label(season: UUID, competition: UUID, first: date, last: date) -> str | None:
    """The label a provider stored this row under: season IDs are
    ``stable_id("season", competition, label)``, so the label is recovered exactly by
    trying the spellings providers use for the years its fixtures cover."""
    for year in range(first.year - 1, last.year + 2):
        for stage in _STAGES:
            for label in (str(year), *_range_labels(year, year + 1), f"{year} - {year + 1}"):
                if stable_id("season", competition, label + stage) == season:
                    return label + stage
    return None


def season_key(label: str, first: date, last: date) -> tuple[int, int, str] | None:
    """(first year, last year, stage) of the real season a row holds, or ``None`` when
    its fixtures do not fit its label (a misassigned or mixed row is never merged).

    A range label ("2025-26", "2025/2026") names its years; its fixtures must lie in
    them. A single year is a calendar season when every fixture lies in that year,
    and a split season (either convention: start or end year) when the fixtures run
    over exactly one year end that includes the label's year."""
    stage = next((s for s in _STAGES[1:] if label.endswith(s)), "")
    body = label.removesuffix(stage)
    found = re.fullmatch(r"(\d{4})(?:(?: - |[/-])(\d{2}|\d{4}))?", body)
    if found is None:
        return None
    start = int(found[1])
    if found[2] is not None:
        end = int(found[2]) if len(found[2]) == 4 else start // 100 * 100 + int(found[2])
        if end != start + 1 or first.year < start or last.year > end:
            return None
        return start, end, stage
    if first.year == last.year == start:
        return start, start, stage
    if last.year == first.year + 1 and start in (first.year, last.year):
        return first.year, last.year, stage
    return None


def _keyed_rows(
    connection: Connection[Any],
) -> tuple[
    int,
    dict[UUID, tuple[UUID, tuple[int, int, str]]],
    dict[UUID, dict[str, Any]],
    int,
    list[dict[str, Any]],
]:
    """Each season row with fixtures: its recovered label, facts and season key."""
    connection.execute("SET LOCAL statement_timeout='300s'")
    rows = connection.execute(_SEASON_ROWS).fetchall()
    keyed: dict[UUID, tuple[UUID, tuple[int, int, str]]] = {}
    facts: dict[UUID, dict[str, Any]] = {}
    unrecovered, mismatched = 0, []
    for season, competition, root, dated, first, last, fixtures, soccerway in rows:
        label = _season_label(season, competition, first, last)
        if label is None:
            unrecovered += 1
            continue
        facts[season] = {"label": label, "first": first.isoformat(), "last": last.isoformat(),
                         "fixtures": fixtures, "soccerway": soccerway, "dated": dated}  # fmt: skip
        key = season_key(label, first, last)
        if key is None:
            mismatched.append({"season_id": str(season), **facts[season]})
        else:
            keyed[season] = (root, key)
    return len(rows), keyed, facts, unrecovered, mismatched


def _desired_redirects(
    keyed: dict[UUID, tuple[UUID, tuple[int, int, str]]], facts: dict[UUID, dict[str, Any]]
) -> tuple[int, dict[UUID, tuple[UUID, UUID, str, dict[str, Any]]]]:
    """Every non-canonical row of an equivalence group, with its canonical target."""
    groups: dict[tuple[UUID, tuple[int, int, str]], list[UUID]] = {}
    for season, group_key in keyed.items():
        groups.setdefault(group_key, []).append(season)
    desired: dict[UUID, tuple[UUID, UUID, str, dict[str, Any]]] = {}
    equivalent = 0
    for (root, (start, end, stage)), members in groups.items():
        if len(members) < 2:
            continue
        equivalent += 1
        target = min(members, key=lambda s: (-facts[s]["soccerway"], not facts[s]["dated"],
                                             -facts[s]["fixtures"], str(s)))  # fmt: skip
        name = (f"{start}" if start == end else f"{start}/{end}") + stage
        evidence = {"members": {str(s): facts[s] for s in sorted(members, key=str)},
                    "target": str(target)}  # fmt: skip
        for season in members:
            if season != target:
                desired[season] = (target, root, name, evidence)
    return equivalent, desired


def _write_redirects(
    connection: Connection[Any],
    stale: Sequence[UUID],
    changed: Sequence[UUID],
    desired: dict[UUID, tuple[UUID, UUID, str, dict[str, Any]]],
) -> int:
    """Apply the changes and refresh the lineage of the duplicate decisions they touch."""
    for season in stale:
        connection.execute(
            "DELETE FROM football.season_redirects WHERE source_season_id=%s", (season,)
        )
    for season in changed:
        target, root, key, evidence = desired[season]
        connection.execute(
            """INSERT INTO football.season_redirects
                   (source_season_id,target_season_id,competition_root,season_key,
                    policy_version,evidence)
               VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT (source_season_id) DO UPDATE SET
                   target_season_id=EXCLUDED.target_season_id,
                   competition_root=EXCLUDED.competition_root,
                   season_key=EXCLUDED.season_key,policy_version=EXCLUDED.policy_version,
                   evidence=EXCLUDED.evidence || jsonb_build_object(
                       'previous_target',football.season_redirects.target_season_id),
                   decided_at=statement_timestamp()""",
            (season, target, root, key, SEASON_IDENTITY_POLICY, Jsonb(evidence)),
        )
    touched = sorted({*stale, *changed, *(desired[s][0] for s in changed)}, key=str)
    if not touched:
        return 0
    row = connection.execute(
        """SELECT football.refresh_fixture_successors(coalesce(array_agg(DISTINCT
               r.member_fixture_id),'{}'))
           FROM football.fixture_identity_resolutions r
           JOIN football.matches m ON m.id IN (r.member_fixture_id,r.representative_fixture_id)
           WHERE r.active AND r.resolution_status='DUPLICATE_RESOLVED'
             AND r.member_fixture_id<>r.representative_fixture_id
             AND m.season_id=ANY(%s::uuid[])""",
        (touched,),
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def reconcile_season_rows(connection: Connection[Any], *, apply: bool = True) -> dict[str, Any]:
    """Redirect season rows that hold the same real season of one competition root to
    one canonical row (``football.season_redirects``), so duplicate rules and fixture
    lineage compare one season however each provider spelled its label.

    Rows are equivalent only with the same competition root and the same season key
    (label years corroborated by the row's own fixture span, stage kept apart). The
    canonical row is the one Soccerway's fixtures use, then a dated row, then the
    largest; the choice is deterministic, so reruns are no-ops. A redirect whose
    source's evidence now names another season is withdrawn; a row left without
    fixtures keeps its redirect. Successor lineage of the affected duplicate decisions
    is refreshed. The caller commits."""
    total, keyed, facts, unrecovered, mismatched = _keyed_rows(connection)
    equivalent, desired = _desired_redirects(keyed, facts)
    existing = dict(
        connection.execute(
            "SELECT source_season_id,target_season_id FROM football.season_redirects"
        ).fetchall()
    )
    stale = [season for season in existing if season in keyed and season not in desired]
    changed = [season for season, value in desired.items() if existing.get(season) != value[0]]
    refreshed = _write_redirects(connection, stale, changed, desired) if apply else 0
    return {
        "policy_version": SEASON_IDENTITY_POLICY,
        "season_rows": total,
        "keyed": len(keyed),
        "unrecovered_labels": unrecovered,
        "mismatched_rows": len(mismatched),
        "mismatched_sample": mismatched[:20],
        "equivalent_groups": equivalent,
        "redirects": len(desired),
        "changed": len(changed),
        "withdrawn": len(stale),
        "applied": apply,
        "successors_refreshed": refreshed,
    }
