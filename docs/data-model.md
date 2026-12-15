# Canonical relational data model

## Ownership

PostgreSQL owns provider-neutral identity, source lineage, historical observations, match participation, and the lightweight event catalogue. It does not own raw provider payloads, full analytical event facts, or report bodies; those remain immutable filesystem and Parquet responsibilities.

The acquisition-side filesystem contract is documented in [Source acquisition](source-acquisition.md).

SQL migrations under `infrastructure/migrations/` are the only authority for PostgreSQL shape. Python and Go must not introduce competing ORM migrations.

## Identity chain

Every supported entity follows this chain:

```text
canonical UUIDv7
    → provider mapping
    → immutable source snapshot/resource
    → provider observation history
```

Canonical identities exist for competitions, seasons, teams, players, matches, and events. Provider identifiers remain text within a provider namespace; they are never primary keys.

Some providers reuse one native competition ID for several real competitions and tell them apart only by name (FotMob 147 carries Serie C Groups A–C). A competition mapping may therefore carry `provider_competition_scope`, the provider's competition name normalized by `football.product.competition_identity.competition_scope`. An empty scope covers every name under the native ID. One native ID is scoped or unscoped at any moment, never both, so a lookup by native ID and observed name matches at most one mapping. Scoped mappings are recommended by `identity-discovery` (`ProviderMappingEvidenceV2`: repeated exact-kickoff landings on verified fixtures with agreeing team names and scores) and applied only under an owner decision; competition-name similarity proposes candidates and never admits.

## Shared identity resolver

`football.identity` is the one implementation of identity rules for teams, competitions and seasons. It reads decisions already recorded and adds no identity table:

| Module | Owns |
| --- | --- |
| `identity.names` | The one name fold, `normalize_team_name`, `similar_names` and `team_category` (senior, women's, youth, reserve). |
| `identity.countries` | Country keys: spelling variants, UK nations, clubs in a neighbour's league. |
| `identity.resolver` | `IdentityResolver`: batched provider bindings (`TeamBinding`, `CompetitionBinding`: mapped team, team after merges, confidence, admission); the canonical team of a stored or provider team ID (provider mapping and operator corrections, provider alias, origin ID, then merges in force at a knowledge time); the canonical competition (mappings, scope, redirects); the canonical season row (season redirects). `team_names`: the names a team is known by, every stored name and provider alias of every identity merges join to it, each alias on the team identity corrections now give its provider team. Batched and cached per resolver; create one per unit of work. |
| `identity.evidence` | Rule `same-identity-v1`: whether two stored team IDs are one team, from a merge in force or settled duplicate fixtures, with the refusals below. |
| `identity.decisions` | `Decision`: outcome, basis, reason, evidence and rule version. |
| `identity.audit` | Read-only diagnostics, `uv run python -m scripts.identity_audit` on the operating database. |

Evidence ranks, strongest first: operator decision (an Admin binding, a manual mapping or an identity correction), provider mapping, provider alias, provider origin ID, team merge, settled duplicate fixtures. A name is never a basis: similar names only propose candidates in background or Admin work. Outcomes are `CONFIRMED` (an operator decided), `RESOLVED` (evidence in force), `AMBIGUOUS` (held by a safety rule), `CONFLICTING` (equal evidence names several entities) and `NO_MATCH`. Only `CONFIRMED` and `RESOLVED` carry a canonical ID; an automatic decision records its rule, so a later run can withdraw it when its evidence goes.

A team is never its club: a club's women's, youth and reserve sides are different teams, and `same-identity-v1` never joins different kinds of side, teams that played each other, teams whose known countries disagree, or a pair whose merge was reversed. A competition is never its season or stage: competitions resolve through `competition_identity_redirects`, season rows through `season_redirects`, and competition names are read by `product.competition_identity`, which keeps season labels, stages, markers and confederations apart.

A new row stores a provider team's mapped team (after identity corrections, before merges), so reversing a merge restores it; comparisons with stored fixtures use the team after merges, as `product_effective_fixtures` does. A competition name proposes a candidate competition and binds only when the row's teams already play in it: a mapped team of the row, or both clubs by name or alias. One club's name or a shared kickoff time never does. The rule applies when a binding is made: a stored full-confidence mapping is read first and is never re-evaluated, retired or retargeted by it. Stored bindings made under the earlier rule are listed in the [13 December census](evidence/identity-competition-bindings-2026-12-13.json); those without enough evidence go to Admin review (stage 4), never to automatic retirement.

Consumers move onto the resolver in stages ([plan and status](#identity-consumer-migration)).

### Identity consumer migration

| Stage | Consumers | Status |
| --- | --- | --- |
| 1 | Derby links (`rivalries.identity`, `bindings`, `linking`), API-Football and football-data.org sync (`product.sync_identity`) | On the resolver |
| 2 | Operational provider sync (`operational_identity`, `operational_support`, `soccerway_details`): provider team and competition bindings, candidate comparison, name matching and competition corroboration | On the resolver |
| 3 | Duplicate detection (`fixture_duplicate_reports`, `fixture_matchday_duplicates`, `schedule_corroboration`, `competition_redirects`) and standings: one team-names rule, trusted provider teams after merges, derived standings per merged team, provider standings served as the merged team. `fixture_same_event` and result recovery already compare through the database identity functions | On the resolver |
| 4 | External predictions and recovery (`external_prediction_association`, `external_match_recovery`): candidate and held-row names from `team_names`, provider teams and competitions from bindings, reviewed aliases across merge members (`canonical_alias_entries`). Name rules are imported from `identity.names` everywhere; the `product.domain` re-exports are gone. Unadmitted name-bound competition mappings are listed in the Resolution Center identity view as `UNRESOLVED` | On the resolver |
| 5 | Reconciliation of existing records (R08 team identity reconciliation): read-only dry run of the planned merges, reviewed by the owner before R08 resumes; pairs the owner excludes are held (see below) | Dry run reviewed; R08 resumes with two pairs held |

Team statistics follow one path through merges and their reversals. Recording a merge or a `REVERSED` decision re-records the eligible history of both teams (`record_product_team_merge_change`). The new append-only decisions name each side's team as it is then, and readers take each fixture's latest decision. That history feeds:

- form, results and goals in fixture context;
- head-to-head, clean-sheet and other forecast inputs;
- derived standings, which the re-recorded history queues for recalculation.

So no total is split across a merged pair, none is counted twice, and a reversal returns each match to the team it was played under. Recent form (`product_official_team_results_at`) reads every member of a merged team directly. Fixture context lists each side's pending and next fixtures across its merge members too (`public_context_source_v2`, migration `20261214001000`); `public_context_source` is kept unchanged for earlier readers.

### Owner-held team pairs

`python/football/src/football/product/team_merge_holds.json` lists team pairs the owner has held. R08 treats each like a quarantined merge that never happened: every plan (`plan`, `targeted_plan`) holds a unit that would join the two teams into one club, directly or through other teams, with reason `OWNER_HELD_TEAM_PAIR`, and `apply` refuses such a merge on current roots (`REFUSED_OWNER_HOLD`), so a plan made before the hold is refused too. A malformed file stops planning instead of being ignored. Removing a pair from the file, in a reviewed change, lets the next plan judge it again under every gate.

Every consumer imports name rules from `identity.names`. Searches that only propose candidates for review, such as the Resolution Center's mapping search (`resolution_identity`), keep their own queries: a match there never links.

## Dependency lineage

`DependencyEdgeV1` records immutable directed links between source resources,
observations, datasets, model artifacts, forecasts, and evaluations.
`dependency_edges` has a logical unique key, so retries return the same link.

`derived_state_events` records only specific correction results:
`REBUILD_REQUIRED`, `AFFECTED_BY_SOURCE_CORRECTION`, and `SUPERSEDED`. No event
means `VALID`. Both tables reject updates and deletes. A state event must name a
trusted real-provider `CanonicalChangeSetV1`; fixture change sets cannot start
this path. A replacement is a new object and a new `DERIVED_FROM` link; old
objects and their recorded bytes remain available.

Season provider identity is composite:

```text
provider + provider_competition_id + provider_season_id
```

This permits the same provider season identifier under different competitions without ambiguity.

## Source lineage

`source_snapshots` identifies one immutable acquisition-manifest scope at a provider revision. The manifest scope path is its `source_identity`; `source_revision` and `git_sha` retain the pinned provider revision. This permits several deterministic resource scopes at one Git revision without losing any manifest registration. `source_resources` records each preserved resource path, SHA-256, size, media type, acquisition time, and processing state. Composite foreign keys prevent an observation from claiming a resource belonging to another snapshot or provider.

Source paths must be relative and cannot contain parent traversal. Checksums use a constrained 64-character lowercase hexadecimal domain.

Contract fixtures are explicit source records, not a provider alias or a naming
convention. A fixture snapshot has `source_kind = CONTRACT_FIXTURE` and a
required `fixture_id`; a real source has `source_kind = REAL_PROVIDER` and no
fixture ID. The fixture registry binds processing attempts to that source class.
Normal analytical dataset creation rejects fixture snapshots, so fixture rows
cannot become model input through the dataset path.

## Rich resource observations

`resource-observations-v3.schema.json` adds richer team/player statistics, shot
context and xGOT, explicit period scores, referee assignments and dated source
ratings. The V1/V2 schemas and serialized artifacts remain unchanged. Existing
resource scopes and `ObservationArtifactStore` retain acquisition, source hashes,
native/source-record references, processing versions and separate football/known
times; no competing table or migration mechanism is introduced.

Optional measurements remain null when unreported; zero is an observed value.
V3 checks compatible shot/count subsets, complete shot score context, explicit
period/score basis and meaningful referee references. A referee name is retained
as source data with a source-field reference, never converted into a MatchForge
identity. Period observations do not manufacture halves from full-match totals.

`semantic_version` is nullable. Neither a populated field nor a non-null version
claim grants identity, semantic, historical or market qualification; the existing
owners must establish that separately. Shot categories remain source-reported
until qualified. Provider terminology is not assumed equivalent to sportsbook
settlement definitions.

A rating's `rating_date` is a calendar date, separate from acquisition and
knowledge time. It does not imply an exact publication or football event time.
The existing temporal reader excludes unknown event ordering when football
history is requested; a dated rating cannot bypass that rule. Models continue to
consume centrally eligible inputs, not source observations directly.

## Canonical and historical records

Canonical tables contain stable identity and relationships only. Mutable names, match status, scores, provider metadata, and similar source facts live in observation tables.

Observation uniqueness prevents the same immutable snapshot from publishing the same provider entity twice. GiST exclusion constraints prevent overlapping system-knowledge intervals for one canonical entity and provider.

Concurrent first-seen identity creation must place canonical-row creation and provider mapping in one transaction. Under contention, PostgreSQL may abort the losing transaction with an exclusion violation or deadlock detection; both preserve one committed canonical identity. The ingestion layer must classify that outcome as retryable and read the winning mapping on retry.

Cross-provider identity decisions are append-only `ResolutionDecisionV1` records.
They retain evidence references, candidate canonical IDs, versioned rule and
confidence, actor/reason, status, and optional supersession. Similar names do
not auto-merge entities; unresolved ambiguity remains review-required or
quarantined, and corrections supersede prior decisions instead of rewriting
history.

Provider corrections append `BitemporalCorrectionV1` records linking the prior
and replacement observations, exact source lineage, football-valid range, and
knowledge time. Existing observations remain immutable, so historical queries
continue to reproduce what was known at each cutoff.

`DataResolutionPolicyV1` is scoped to one domain/resource/field. It records
eligible providers, explicit precedence, freshness/completeness requirements,
accepted validation states, conflict tolerance, and escalation action. Provider
precedence is never global; losing observations remain preserved and every
selected fact resolves against this versioned policy.

Conflicts are append-only `ConflictRecordV1` records. Every source observation
reference is retained; policy evaluation records `RESOLVED`, `REVIEW_REQUIRED`,
or `QUARANTINED` without averaging or silently dropping values. A resolved
record names the selected observation explicitly, while unresolved conflicts
remain blocked from canonical publication.

`reconcile_field_observations` records agreement as `CORROBORATED` only when
all eligible provider observations are within the field policy's tolerance. A
disagreement never picks a source from precedence implicitly: it records a
`REVIEW_REQUIRED` or `QUARANTINED` conflict with no winner. The bounded
Football-Data score route uses quarantine, retaining StatsBomb's pre-existing
Sprint 2 authority and both provider observations.

Match resolution requires canonical competition, season, home-team, away-team,
and timezone-aware kickoff context. A single context-qualified candidate may be
auto-accepted; ambiguity is review-required and no candidate is quarantined.
Names or date similarity alone never merge provider matches.

## Match and lineup structure

Lineups are decomposed into:

```text
match_team_participations
    → match_team_participation_observations
    → match_player_participations
    → match_player_participation_observations
        → player_position_stints
        → player_cards
```

Team side and player lineup attributes remain historical observations. `player_source_facts`
preserves each distinct provider player variant with exact snapshot/resource lineage. Canonical
player observation fields contain only same-snapshot consensus; disputed fields are null and
`fact_status = 'conflicting'`. Position rows preserve StatsBomb's provider-reported period/clock
spans. End period and clock are either both present or both absent; non-monotonic source spans
remain intact for later quality classification.

## Event catalogue boundary

`event_catalog`, `event_provider_mappings`, and `event_observations` retain event identity, match linkage, provider IDs, source ordering, minimal football time, and lineage. Detailed event facts and coordinates remain owned by normalized Parquet datasets.

Within one source snapshot, provider event IDs and `(provider_match_id, event_index)` are unique. Canonical traversal uses `event_index ASC`.

## Dataset registry

`dataset_versions` registers immutable normalized dataset identity, schema and normalizer versions, source snapshot, manifest checksum, optional `DatasetBuildSpecV1` checksum, and publication state. `dataset_inputs` binds each version to source resources from the same snapshot through composite foreign keys. `dataset_files` records relative Parquet paths, physical and logical SHA-256 checksums, row counts, sizes, and schema checksum. The optional build-spec checksum applies only to new explicit rebuilds; null on older rows means the original exact build request was not available and has not been invented.

Filesystem publication precedes database registration. A registration rollback therefore cannot erase an already published immutable artifact; an identical rerun verifies the files and manifest, then reconciles missing PostgreSQL rows. See [Event datasets](event-datasets.md).

## Validation registry

`validation_runs` identifies one immutable execution by dataset version, dataset manifest, quality-policy checksum, and validator version. `validation_findings` records policy-derived severity, action, scope, evidence, and optional file and source-resource lineage. Composite foreign keys prevent cross-dataset files and cross-snapshot resources. See [Data validation](data-validation.md).

`match_lifecycle_claims` records derived football completion separately from provider observations.
Each claim binds an exact match observation, dataset version/file/input resource, validation run,
terminal-event evidence, deterministic checksum, and knowledge time. Composite foreign keys prevent
cross-match, cross-dataset, and cross-snapshot lineage. See [Match lifecycle claims](lifecycle-claims.md).

`match_kickoff_claims` records derived UTC chronology separately from timezone-naive provider
observations. Each row binds exact lifecycle, match, and competition evidence; local date/time;
timezone policy and TZif checksum; UTC kickoff; deterministic identity; and knowledge time. Raw
`match_observations.kickoff_at` remains nullable and unchanged. See
[Match kickoff claims](kickoff-claims.md).

## Migration policy

Production migrations are forward-only. The initial canonical migration has no destructive Down section. Corrections require a new migration.

`202608291335_preserve_provider_position_spans.sql` removes the original normalized-interval ordering assumption after verification against the pinned StatsBomb fixture. Other position shape and non-negative clock constraints remain enforced.

`202608291500_event_datasets.sql` adds normalized dataset versions, source-resource lineage, and file metadata.

`202608291530_data_validation.sql` adds immutable validation runs, policy-classified findings, and exact dataset/source lineage constraints.
