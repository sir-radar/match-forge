# Rivalry Definition V1

> **Document status:** implemented as a display-only registry on the owner's instruction of 15 November 2026 (see [Implementation](#implementation)). The field contract below is the original proposal from the supplied 21 September PLAN. Derby membership is always display-only and must never adjust forecast or simulator inputs.

---

### 6.1 `RivalryDefinitionV1`

Required fields:

```text
rivalry_id
unordered_team_pair
valid_from
valid_to
rivalry_type
geographic_scope
competition_scope
source_references
review_status
reviewed_by
reviewed_at
notes
```

Allowed `rivalry_type` values initially:

```text
SAME_CITY
REGIONAL
HISTORIC
CULTURAL_OR_POLITICAL
INSTITUTIONAL
```

Rules:

- geographic proximity may nominate a candidate but cannot automatically declare a derby;
- a pair may have more than one type;
- all entries need temporal validity because club identity, location, and rivalry relevance can change;
- friendly matches are excluded unless a research contract explicitly includes them;
- neutral venues and shared stadiums are stored separately from rivalry type;
- unreviewed candidates cannot become production features.

## Implementation

Schema: migration `202611170100_rivalry_registry.sql`. Bulk import format:
[`rivalry-registry-v1.schema.json`](../../schemas/contracts/rivalry-registry-v1.schema.json),
seeded by [`data/rivalries/registry-v1.json`](../../data/rivalries/registry-v1.json).

- **Clubs, not teams.** A pair names two clubs (`wikidata:Q…`, or `team:<uuid>` for an
  Admin-created club). Each club binds to one or more canonical `product_teams`, because
  providers can create several canonical identities for one club. A team belongs to at
  most one club. Fixtures match through these bindings in either home/away order, so
  provider ids, name spellings and home/away order never decide membership.
- **Binding rule `name-country-v1`.** A team binds automatically only when one of its
  normalized names (product name or provider alias, `normalize_team_name`) equals a
  curated club alias and the club's country is among the team's countries (product team,
  provider aliases, or league competitions it played in; UK nations corroborate one
  another). Women's, youth and reserve sides and teams matching two clubs stay unbound
  and are reported. Admin bindings and rejections are never changed automatically.
- **Verification.** `VERIFIED` needs a reviewer and at least one linked reference
  (database check). The seed verifies entries with a dedicated English Wikipedia rivalry
  article or a cited press report; everything else is `CANDIDATE`. `REJECTED` and
  `DISABLED` entries are never shown.
- **Fields beyond the proposal.** `display_kind` (`DERBY` or `RIVALRY`, the badge label),
  `competition_scope` (`LEAGUE`, `CUP`; `FRIENDLY` only by an owner-approved correction),
  `origin`, `revision`, and an append-only `rivalry_events` audit log. `valid_to` is
  exclusive; validity uses the UTC kickoff date. Seed `valid_from` is the later club
  founding date, or 26 October 1863 when Wikidata has none.
- **Classification.** `football.fixture_rivalry(home, away, kickoff, competition_type,
  competition_name)` returns at most one verified, temporally valid, in-scope rivalry.
  It reads no forecast, so fixtures without a forecast are classified too.
- **Maintenance.** `RIVALRY_MAINTENANCE` runs `rivalry-maintenance` through the existing
  sync runner in its own `RIVALRIES` lane: idempotent registry import (Admin decisions
  win), binding refresh (retires stale automatic bindings) and, weekly, candidate
  discovery from Wikidata (raw response kept immutably) and shared league home venues.
  Discovery never verifies anything.
- **Forecast firewall.** Only `football.rivalries` and the CLI read the registry; tests
  check that maintenance leaves every other table byte-identical. Rivalry is not a
  `ForecastEnrichmentV1` sidecar and does not touch forecast hashes.
- **Uncertainty.** `DERBY` never implies `UNPREDICTABLE`. The Phase 2 study
  ([evidence](../evidence/rivalry-uncertainty-study-2026-11-15.json),
  `scripts/rivalry_uncertainty_study.py`) found 19 qualified rivalry fixtures against a
  frozen minimum of 300: `INSUFFICIENT_EVIDENCE`, so no indicator is published.
