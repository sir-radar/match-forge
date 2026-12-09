"""Canonical manager profile extraction, identity reconciliation, and integrity auditing."""

from __future__ import annotations

import html as html_lib
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from uuid import UUID

from football.product.soccerway_details import canonical_coach_id, normalize_coach_name

_CANONICAL_LINK_RE = re.compile(
    r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']', re.IGNORECASE
)
_OG_IMAGE_RE = re.compile(
    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', re.IGNORECASE
)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_DOB_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_NATIONALITY_RE = re.compile(
    r"(?:Nationality|Country)\s*[:<][^A-Za-z]*([A-Za-z][A-Za-z\s-]{1,40})", re.IGNORECASE
)
_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True, slots=True)
class ManagerTenure:
    team_name: str
    team_id: UUID | None = None
    role: str = "HEAD_COACH"
    start_date: date | None = None
    end_date: date | None = None
    matches_managed: int | None = None
    wins: int | None = None
    draws: int | None = None
    losses: int | None = None


@dataclass(frozen=True, slots=True)
class ManagerProfile:
    canonical_coach_id: UUID
    primary_provider: str
    provider_coach_ids: dict[str, str]
    name: str
    normalized_name: str
    nationality: str | None = None
    date_of_birth: date | None = None
    photo_url: str | None = None
    profile_url: str | None = None
    career_entries: tuple[ManagerTenure, ...] = ()
    achievements: tuple[str, ...] = ()
    preferred_formations: tuple[str, ...] = ()


def extract_soccerway_manager_profile(
    html: str, url: str, native_coach_id: str
) -> ManagerProfile:
    """Extract available Soccerway manager profile metadata without fabricating missing fields."""
    coach_uuid = canonical_coach_id("soccerway", native_coach_id)
    if coach_uuid is None:
        raise ValueError("native_coach_id is required")
    h1_match = _H1_RE.search(html)
    name = (
        " ".join(html_lib.unescape(_TAG_RE.sub(" ", h1_match.group(1))).split())
        if h1_match
        else native_coach_id
    )
    can_match = _CANONICAL_LINK_RE.search(html)
    profile_url = html_lib.unescape(can_match.group(1).strip()) if can_match else url
    img_match = _OG_IMAGE_RE.search(html)
    photo_url = html_lib.unescape(img_match.group(1).strip()) if img_match else None
    dob_match = _DOB_RE.search(html)
    dob = date.fromisoformat(dob_match.group(1)) if dob_match else None
    nat_match = _NATIONALITY_RE.search(html)
    nationality = " ".join(nat_match.group(1).split()) if nat_match else None
    return ManagerProfile(
        canonical_coach_id=coach_uuid,
        primary_provider="soccerway",
        provider_coach_ids={"soccerway": native_coach_id.strip()},
        name=name,
        normalized_name=normalize_coach_name(name),
        nationality=nationality,
        date_of_birth=dob,
        photo_url=photo_url,
        profile_url=profile_url,
    )


def _share_corroborated_identity(a: ManagerProfile, b: ManagerProfile) -> bool:
    for provider, nid in a.provider_coach_ids.items():
        if b.provider_coach_ids.get(provider) == nid:
            return True
    if a.normalized_name != b.normalized_name:
        return False
    if a.date_of_birth is not None and b.date_of_birth is not None:
        return a.date_of_birth == b.date_of_birth
    a_teams = {t.team_id for t in a.career_entries if t.team_id is not None}
    b_teams = {t.team_id for t in b.career_entries if t.team_id is not None}
    return bool(a_teams & b_teams)


def _merge_profiles(primary: ManagerProfile, secondary: ManagerProfile) -> ManagerProfile:
    merged_ids = {**secondary.provider_coach_ids, **primary.provider_coach_ids}
    seen_tenures = {
        (t.team_id, t.team_name, t.start_date, t.end_date) for t in primary.career_entries
    }
    extra_tenures = tuple(
        t
        for t in secondary.career_entries
        if (t.team_id, t.team_name, t.start_date, t.end_date) not in seen_tenures
    )
    return replace(
        primary,
        provider_coach_ids=merged_ids,
        nationality=primary.nationality or secondary.nationality,
        date_of_birth=primary.date_of_birth or secondary.date_of_birth,
        photo_url=primary.photo_url or secondary.photo_url,
        profile_url=primary.profile_url or secondary.profile_url,
        career_entries=(*primary.career_entries, *extra_tenures),
        achievements=tuple(dict.fromkeys([*primary.achievements, *secondary.achievements])),
        preferred_formations=tuple(
            dict.fromkeys([*primary.preferred_formations, *secondary.preferred_formations])
        ),
    )


def reconcile_manager_identities(
    profiles: Sequence[ManagerProfile],
) -> tuple[list[ManagerProfile], list[dict[str, object]]]:
    """Consolidate corroborated manager profiles (Soccerway primary), never name-only."""
    ordered = sorted(
        profiles,
        key=lambda p: (0 if p.primary_provider == "soccerway" else 1, str(p.canonical_coach_id)),
    )
    resolved: list[ManagerProfile] = []
    conflicts: list[dict[str, object]] = []
    for candidate in ordered:
        merged = False
        for idx, existing in enumerate(resolved):
            if _share_corroborated_identity(existing, candidate):
                resolved[idx] = _merge_profiles(existing, candidate)
                merged = True
                break
            if existing.normalized_name == candidate.normalized_name:
                conflicts.append(
                    {
                        "reason": "NAME_ONLY_COLLISION_UNCORROBORATED",
                        "normalized_name": candidate.normalized_name,
                        "existing_coach_id": str(existing.canonical_coach_id),
                        "candidate_coach_id": str(candidate.canonical_coach_id),
                    }
                )
        if not merged:
            resolved.append(candidate)
    return resolved, conflicts


def detect_overlapping_tenures(tenures: Sequence[ManagerTenure]) -> list[dict[str, object]]:
    """Detect overlapping managerial tenures for the same team."""
    overlaps: list[dict[str, object]] = []
    dated = [t for t in tenures if t.start_date is not None]
    for idx, first in enumerate(dated):
        first_key = str(first.team_id) if first.team_id else normalize_coach_name(first.team_name)
        first_end = first.end_date or date.max
        for second in dated[idx + 1 :]:
            second_key = (
                str(second.team_id) if second.team_id else normalize_coach_name(second.team_name)
            )
            if first_key != second_key:
                continue
            second_end = second.end_date or date.max
            assert first.start_date is not None and second.start_date is not None
            if first.start_date <= second_end and second.start_date <= first_end:
                overlaps.append(
                    {
                        "team": first.team_name,
                        "first_start": first.start_date.isoformat(),
                        "second_start": second.start_date.isoformat(),
                    }
                )
    return overlaps


def audit_coach_identity_integrity(connection: Any) -> dict[str, int]:
    """Audit coach observations, conflicting team kickoffs, and unbackfilled lineups."""
    obs_row = connection.execute(
        """SELECT count(*), count(DISTINCT coach_id), count(DISTINCT team_id)
           FROM football.product_coach_observations"""
    ).fetchone()
    conflict_row = connection.execute(
        """SELECT count(*) FROM (
               SELECT team_id, effective_at
               FROM football.product_coach_observations
               GROUP BY 1, 2
               HAVING count(DISTINCT coach_id) > 1
           ) c"""
    ).fetchone()
    backlog_row = connection.execute(
        """SELECT count(*)
           FROM football.product_uncontested_provider_resources r
           WHERE r.provider_code = 'soccerway' AND r.resource_type = 'LINEUPS'
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_coach_observations c
                 WHERE c.source_checksum = r.source_checksum AND c.provider = 'soccerway'
             )"""
    ).fetchone()
    return {
        "total_observations": int(obs_row[0]) if obs_row else 0,
        "distinct_coaches": int(obs_row[1]) if obs_row else 0,
        "teams_with_coach": int(obs_row[2]) if obs_row else 0,
        "conflicting_team_kickoffs": int(conflict_row[0]) if conflict_row else 0,
        "unbackfilled_soccerway_lineups": int(backlog_row[0]) if backlog_row else 0,
    }
