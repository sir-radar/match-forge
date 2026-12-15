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

Schema: migrations `202611170100_rivalry_registry.sql` and
`202611170300_rivalry_automation.sql`. Bulk import format:
[`rivalry-registry-v1.schema.json`](../../schemas/contracts/rivalry-registry-v1.schema.json),
seeded by [`data/rivalries/registry-v1.json`](../../data/rivalries/registry-v1.json).

- **Clubs, not teams.** A pair names two clubs (`wikidata:Q…`, or `team:<uuid>` for an
  Admin-created club). Each club binds to one or more canonical `product_teams`, because
  providers can create several canonical identities for one club. A team belongs to at
  most one club. Fixtures match through these bindings in either home/away order, so
  provider ids, name spellings and home/away order never decide membership.
- **Binding rule `name-country-v1`.** A team binds automatically only when one of its
  normalized names (product name, provider alias or active `canonical_team_aliases` row,
  `normalize_team_name`) equals a curated club alias and the club's country is among the
  team's countries (product team, aliases, or league competitions it played in; UK
  nations corroborate one another, and Canadian and New Zealand clubs also match teams in
  the USA and Australian leagues they play in). Registry aliases therefore need the
  common name providers use ("Lazio"), not only the formal label ("SS Lazio"); one name
  may belong to only one club per country. Women's, youth and reserve sides and teams
  matching two clubs stay unbound
  and are reported. Admin bindings and rejections are never changed automatically.
- **Binding rule `name-variant-meeting-v1`.** For clubs still without a team, a team
  links when every word of its name is a word of a club name (with a few city spellings
  such as Prague/Praha), its country evidence agrees, it matches no other club, and it
  has played a league or cup match against a team of the club's rival (linked, or the
  rival's own unambiguous name match). A name whose only distinctive word also appears
  in another team's name in that country (a city) never fits. A team whose known
  country contradicts the club's is dropped; every other near-match becomes one review
  suggestion with a plain reason, and a decided team is never suggested again.
- **Binding rule `same-identity-v1`** (shared: `football.identity.evidence`). A club that has a linked team still needs every
  other canonical team providers created for it, because fixtures keep the team they were
  written with. An unlinked team takes a linked team's club when a merge decision in
  force joins them, or when both stand on the same side of fixtures settled as
  `DUPLICATE_RESOLVED` (twice, or once when the names agree). Fixture evidence never
  links a women's, youth or reserve side to a senior team, a team whose country
  contradicts the club's, a team that has played the club, or a pair whose merge was
  reversed. Evidence for two clubs links nothing. The run summary lists `conflicts` and
  `held` teams with the reason, for an Admin decision. A link is withdrawn when its merge
  is reversed or its anchor team loses its own link; removing settled duplicate fixtures
  withdraws nothing.
- **Verification.** `VERIFIED` needs a reviewer and at least one linked reference
  (database check). The seed verifies entries with a dedicated English Wikipedia rivalry
  article or a cited press report; everything else is `CANDIDATE`. Weekly discovery
  applies rule `wikidata-rivalry-article-v1`: a candidate whose Wikidata derby or rivalry
  item, with exactly two club participants, has a dedicated Wikipedia article in any
  language is verified by `system:rivalry-verification` and the article is stored as a
  reference. Candidates an Admin decided are never changed; the rest get a review hint.
  `REJECTED` and `DISABLED` entries are never shown. An entry a newer registry file
  drops is disabled (`REGISTRY_RETIRED`) unless someone decided it.
- **Fields beyond the proposal.** `display_kind` (`DERBY` or `RIVALRY`, the badge label),
  `competition_scope` (`LEAGUE`, `CUP`; `FRIENDLY` only by an owner-approved correction),
  `origin`, `revision`, `review_hint`, and an append-only `rivalry_events` audit log. `valid_to` is
  exclusive; validity uses the UTC kickoff date. Seed `valid_from` is the later club
  founding date, or 26 October 1863 when Wikidata has none.
- **Classification.** `football.fixture_rivalry(home, away, kickoff, competition_type,
  competition_name)` returns at most one verified, temporally valid, in-scope rivalry.
  It reads no forecast, so fixtures without a forecast are classified too.
- **Maintenance.** `RIVALRY_MAINTENANCE` runs `rivalry-maintenance` through the existing
  sync runner in its own `RIVALRIES` lane: idempotent registry import (Admin decisions
  win), weekly candidate discovery from Wikidata (raw response kept immutably) and
  shared league home venues with the article verification rule, team linking by all
  three rules with review suggestions, and the study rerun check. Shared venues never verify
  anything. Admin Derbies & Rivalries shows Needs review, Missing team links, Verified
  rivalries and Automation status, with one-click owner actions (approve, reject,
  link, not this club, disable, correct type, bulk approve with a dedicated source).
  Labels are computed when fixtures are read, so a decision shows on fixtures at once.
- **Forecast firewall.** Only `football.rivalries` and the CLI read the registry; tests
  check that maintenance leaves every other table byte-identical. Rivalry is not a
  `ForecastEnrichmentV1` sidecar and does not touch forecast hashes.
- **Uncertainty.** `DERBY` never implies `UNPREDICTABLE`. The Phase 2 study
  ([evidence](../evidence/rivalry-uncertainty-study-2026-11-15.json),
  `football.rivalries.study`, `scripts/rivalry_uncertainty_study.py`) found 19 qualified
  rivalry fixtures against a frozen minimum of 300: `INSUFFICIENT_EVIDENCE`, so no
  indicator is published. From `rivalry-uncertainty-v2` a fixture counts as a rivalry
  only when the rivalry was verified and both teams linked before its forecast was
  created; later recognition is reported separately as hindsight. Maintenance records
  a run (`STUDY` event) only after 25 more qualifying rivalry fixtures.
