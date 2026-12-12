# Score integrity remediation plans, 17 November 2026

Three plans that follow the score-integrity remediation of 17 November
([#290](https://github.com/sir-radar/match-forge/pull/290),
[#301](https://github.com/sir-radar/match-forge/pull/301),
[#302](https://github.com/sir-radar/match-forge/pull/302)). Each is a proposal.
None authorizes an identity merge, a result change or a provider activation;
each names the owner decision it needs. Measurements are read-only queries on
the operating database on 17 November. Times are UTC.

## 1. Global canonical-team duplication

### Finding

About 12,000 forecast-eligible history pairs in 18 competitions (2019–2026) are
one real match recorded twice. Each pair has the same competition, exact kickoff
and score, and a different source provider. Neither row shares a team ID with
its twin. The largest are Championship (1,380), Ligue 1 (1,273), La Liga
(1,190), League Two (1,104) and Bundesliga (999). The pairing matched team names
on a shared word of four or more letters, so the count is approximate.

This is the systemic split recorded in the Gate A–D report:

- A historical canonical team holds openfootball and football-data.co.uk.
- An operational canonical team holds API-Football and FotMob.

Each team ID sees each match once. But each club's form and rating history is
split between two IDs, and competition-level aggregates count each pair twice.

Hoffenheim is the first case:

| | `25a7b6c5…` 1899 Hoffenheim | `1c9a00ff…` TSG 1899 Hoffenheim |
| --- | --- | --- |
| Providers | API-Football 167, FotMob 8226 | openfootball, PitchAPI `t_3xyER9` |
| Fixtures / history rows | 30 / 27 | 251 / 247 |

- **19 duplicate fixture pairs.** All are in the same competition, at the same kickoff to the minute and with the same score.
- **14 pairs from 2024–25:** both copies are forecast-eligible.
- **5 pairs from 2026:** Hamburger SV, Lyon, Leverkusen, Werder Bremen and Crystal Palace. Only one copy of each is eligible.
- **Opponents are split as well.** 15 of the 19 pairs also use different opponent IDs, for example Bayer Leverkusen and Bayer 04 Leverkusen.

### Plan

1. **Contract.** Add an append-only team-merge decision with a survivor ID, an absorbed ID, evidence and an approval reference. Team identity resolves through it at a knowledge time, the way `product_team_identity_at` resolves mapping corrections today. No team or fixture row is deleted or rewritten, so earlier cutoffs keep the identities they saw.
2. **Evidence gate per merge.** A merge qualifies only when all of these hold:
   - every overlapping season has at least N fixture pairs with an exact kickoff and the same score;
   - no pair conflicts on score;
   - provider IDs never both map to different clubs in one fixture;
   - the two IDs never meet each other.

   Anything else stays in review. The gate thresholds are fixed before the census runs.
3. **Fixture reconciliation.** For each pair under a merged team, record a `DUPLICATE_RESOLVED` resolution with the operational fixture as representative. It is ineligible as a member, so history counts each match once.
4. **Preview.** A read-only `team-merge-preview` lists, for each candidate merge:
   - the pairs;
   - the history rows that change eligibility;
   - the affected opponents;
   - the forecasts and predictions on either ID.
5. **Order.**
   1. Hoffenheim alone first.
   2. Then one competition (Bundesliga).
   3. Then the rest, in batches with a backup and restore check before each.
6. **Idempotence and reversal.** Rerunning an applied merge writes nothing. A merge is reversed by a later decision, never by deletion.
7. **Detection.** Add a census metric for eligible same-match pairs across team IDs. It should fall to 0 as merges land, and a new pair alerts.

### Progress

- The owner approved the contract and the thresholds (3 pairs per season, 5
  shared matches) on 17 November 2026
  ([decision](../evidence/owner-decision-approve-team-merge-contract-2026-11-17.json)).
  The Hoffenheim apply and every later batch still need their own decision.
- The contract, guards, resolver, census, preview, apply and reverse commands
  and the reader wiring are implemented; see [CLI](../cli.md).
- Census on the operating database, 18 November 2026 after the Hoffenheim merge,
  at the approved 5 shared matches:
  - 16,197 same-match pairs in eligible history;
  - 692 candidate team-ID pairs, with 458 IDs in more than one pair (clubs with
    three or more IDs);
  - 13,980 pairs consistent on both sides, in 17 competitions.

  This agrees with the finding's estimate of about 12,000. The first census, on
  17 November, read every retained history row, ineligible ones included, and
  overstated the duplication (46,055 pairs, 38,788 consistent).
- Hoffenheim preview at 3 pairs per season (illustrative):
  - gate passed;
  - 19 pairs over three competition seasons;
  - 17 duplicate history rows would leave eligible history;
  - 9 split opponent pairs.

- Hoffenheim was merged on 18 November 2026 after the owner's approval
  ([decision](../evidence/owner-decision-approve-hoffenheim-team-merge-2026-11-17.json),
  [outcome](../evidence/team-merge-hoffenheim-apply-2026-11-18.json)). `25a7b6c5…`
  survives and `1c9a00ff…` is absorbed. 18 duplicate copies were resolved, and the
  survivor's eligible history went from 27 to 254 rows with no duplicate matches.
  Release point `71cd652bd4aa`, verified with a restore rehearsal, was taken first.
- The census now reads eligible history at a knowledge time
  ([#344](https://github.com/sir-radar/match-forge/pull/344)), so retired copies
  leave it; the merged Hoffenheim pair is no longer counted.
- Open after Hoffenheim:
  - Hoffenheim holds two more IDs, `96cb84c5…` (207 shared matches) and
    `14986908…` (34), which need their own decisions.

- Census rerun on 18 November 2026 at 09:30 UTC (5 shared matches, 3 pairs per
  season), read-only. It matches the post-Hoffenheim figures above:
  - 16,197 same-match pairs; 13,980 consistent; 692 candidate pairs.
  - `PAIR_GATE_PASSED` 38, `MULTI_ID_REVIEW` 543, `PAIR_GATE_FAILED` 96,
    `FIXTURE_RESOLUTION_HELD` 15.
  - The candidates form 320 groups: 149 of two IDs, 146 of three, 16 of four,
    6 of five, 2 of six and 1 of eleven. No group of three or more IDs has every
    pair passing the gate.
  - The commonest gate failures are `NO_PAIRED_FIXTURES` (253 candidates) and
    `SEASON_BELOW_THRESHOLD` (225). The census pairs eligible history rows, while
    the preview pairs serving fixtures. A pair whose history has no serving fixture
    therefore fails the preview.
  - 238 candidates touch a fixture held by another resolution. Most of those holds
    are `IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED`.
  - 4 of the 38 passing pairs share no name word (for example `Club Queretaro` and
    `Gallos Blancos`). Under the policy below they stay in review.
- Hoffenheim after the merge, read on 18 November 2026:
  - Form returns 5 of 5 and 10 of 10 matches, newest first.
  - A cutoff before the decision still sees the two IDs separately.
  - Two gaps remain:
    - The 18 October Bundesliga match exists only as `PROVISIONAL` copies, so form
      leaves it out.
    - The 21 and 29 November fixtures exist only on the unmerged `96cb84c5…`.

### Automation policy: `ProductTeamMergeAutomationPolicyV1`

The owner approved this policy as amended on 18 November 2026
([decision](../evidence/owner-decision-approve-team-merge-automation-policy-2026-11-18.json)).
It is **not active**. Until every activation prerequisite below is verified, every
merge still needs its own decision. Code deployment is unaffected: a merge into `main` still
authorizes a release. This policy is the separate boundary for data merges.

#### Activation prerequisites

Unattended merging stays off until each item is merged, deployed (the running
commit on `/version` includes it) and verified on the operating database:

1. **Provider sync through merges**
   ([#356](https://github.com/sir-radar/match-forge/pull/356)). After deployment,
   7 days of sync must create no new serving fixture on an absorbed ID for a match
   the survivor already holds.
2. **Provisional fixture reconciliation.** A verified fixture must exist for a
   match held only as `PROVISIONAL` copies on merged or candidate IDs, such as
   Hoffenheim on 18 October. Until then, form misses that match.
3. **History integrity.** Census and preview must pair the same evidence.
   Today a pair present in eligible history but absent from serving fixtures fails
   with `NO_PAIRED_FIXTURES`. The worker must hold such a pair, never guess it.
4. **The worker.** The worker that applies this policy must be built, reviewed,
   merged and deployed. It reuses `team-merge-apply` and `team-merge-reverse`.
5. **Owner decision.** The owner approves this policy in a recorded decision under
   `docs/evidence/`.

#### Eligibility

A worker may apply a merge without a per-merge decision only when every rule holds:

1. **Census.** The pair is a census candidate at the approved 5 shared matches.
2. **Gate.** `team-merge-preview` passes at the approved 3 pairs per season,
   rebuilt under the identity lock at apply time.
3. **Two IDs only.** Neither ID shares 5 or more matches with any third ID. Every
   multi-ID group stays in manual review until separately approved group rules
   exist.
4. **No earlier decision.** Neither ID has any earlier merge decision. A reversed
   pair is never merged again automatically.
5. **Names.** The normalized names share at least one word apart from generic
   words such as "FC" or "Club". This only adds a hold: a shared name never
   qualifies a pair on its own. Since 29 November 2026
   ([decision](../evidence/owner-decision-team-continuity-merge-2026-11-29.json))
   name similarity is supporting evidence only. It is recorded, never required,
   and no longer holds a pair, so renaming, abbreviations, translations and
   aliases are accommodated.

#### Exclusions

Any one of these holds the pair for review:

- **Unresolved fixture identity.** A paired fixture, or an upcoming fixture of
  either ID, is `PROVISIONAL` or has an open `REVIEW_REQUIRED` or `CONTRADICTORY`
  provider-mapping decision. Since 29 November 2026
  ([decision](../evidence/owner-decision-duplicate-caused-contradiction-scope-2026-11-29.json)),
  this exclusion does not count a `CONTRADICTORY` decision whose only conflict is
  a verified team mapping to one ID of the pair against a fixture of the other ID.
  That contradiction is evidence of the duplicate. Every other rule still applies.
  The amended policy is `ProductTeamMergeAutomationPolicyV1.1`; it is otherwise
  identical to V1, and agents apply it without asking for this authorization again.
- **Missing eligible results.**
  - A paired match has no eligible history copy.
  - A finished paired fixture has no score.
  - The preview reports `NO_PAIRED_FIXTURES`.
- **Conflicting history.**
  - Any `SCORE_CONFLICT`, `SIDE_CONFLICT`, `PAIR_NOT_ONE_TO_ONE` or
    `PROVIDER_ID_CONFLICT`.
  - A paired match whose two copies have different history eligibility for any
    reason other than the duplicate itself.
- **Active quarantine.** Either ID has a fixture under an active resolution other
  than `UNIQUE` or this merge's own `DUPLICATE_RESOLVED`, for example
  `AMBIGUOUS_QUARANTINED` or `IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED`. Either ID
  also has a quarantined result.

#### Survivor selection

Each check must name the same ID, or abstain. If two checks name different IDs,
or if every check abstains, the pair is held. There is no UUID tie-break.

1. **Canonical identity.** An ID with no current verified identity cannot survive,
   for example one under a pending team-identity correction or a provider-scoped
   team.
2. **Provider mappings.** The survivor holds the trusted
   (`product_mapping_trusted`) mappings of the providers that feed scheduled and
   live sync. If both IDs hold such mappings, the check abstains, and rule 3
   decides.
3. **Operational fixtures.** The survivor holds every verified upcoming fixture of
   the pair. If both IDs hold verified upcoming fixtures, the schedule is split
   and the pair is held.
4. **History integrity.** With this survivor, every paired match keeps one
   eligible copy. The survivor's eligible history must not lose a match it
   already has.

#### Batches, checks and failure

1. **Batches.** The first batch holds at most 3 merges, then at most 10. A batch
   starts only after a release backup with a restore rehearsal of `PASS`, captured
   after the last merge decision.
2. **Checks before and after each merge:**
   - the survivor's eligible history has no match twice;
   - the absorbed ID has no eligible history left;
   - form for the survivor returns its limit newest first, with no retired copy;
   - published forecasts and settlements are unchanged in count and content;
   - the census no longer counts the pair.
3. **Failure.** A failed check reverses that merge with a `REVERSED` decision that
   cites the policy, and stops the worker until the owner reviews it. Nothing is
   deleted, and retries reuse the idempotent apply.

Every automatic decision records the policy version and evidence digest in its
`approval_reference`. Candidates outside these rules stay in the Resolution Center
for review.

### Continuity contract: `ProductTeamContinuityMergeV1`

The owner approved this contract on 29 November 2026, alongside
`ProductTeamMergeAutomationPolicyV1.1`
([decision](../evidence/owner-decision-team-continuity-merge-2026-11-29.json)).
It covers one club recorded under two IDs over consecutive periods. Those IDs
share no stored match, so the shared-match gate cannot see them. A pair merges
automatically only when every rule holds:

1. **Two IDs, in sequence.** The histories (eligible history and serving
   fixtures) never overlap in time, the IDs never meet and never play on the same
   day, and neither ID is in another candidate pair.
2. **Boundary.** The last 3 matches of the earlier ID and the first 3 of the
   later share a competition, in the same or consecutive seasons.
3. **Provider continuity.** One provider's single team ID is mapped to one side.
   Its observed matches align with at least 5 verified fixtures of the other side
   on kickoff (within 15 minutes), orientation and opponent. No other canonical
   team claims those fixtures.
4. **Independent corroboration.** A second source family confirms the same
   alignment across the boundary, Soccerway or a verified official source first.
   Soccerway and Flashscore are one family. One provider alone never suffices.
5. **Category.** Women's, youth and reserve markers agree. Competition and season
   boundaries are never crossed.
6. **V1.1 rules.** Every exclusion, the survivor checks, the batches with a
   verified backup, the before and after checks and automatic reversal apply.
   The later ID survives only when it holds every verified upcoming fixture.

A pair that fails any rule, including interleaved and same-day pairs, stays an
explicit exception with its reason. Reconciliation acquires more evidence and
retries. It never forces a merge where identity is uncertain or where the
evidence shows two distinct teams. Both contracts apply to every existing and
future team identity conflict, without per-merge approval.

### Group merges, quarantine scope and survivor tie-break

The owner approved three further rules on 29 November 2026
([decision](../evidence/owner-decision-team-group-merge-rules-2026-11-29.json)).
They apply to every existing and future team identity conflict, without
per-merge approval.

- **`ProductTeamGroupMergeV1`.** Three or more IDs of one club merge into one
  survivor.
  - Each member is validated against the survivor on its own, under V1.1 or the
    continuity contract.
  - All members carry the same category markers. No two members ever meet or
    play on the same day.
  - The member merges are recorded in one transaction, as separate `MERGED`
    decisions that cite the group, so each one can be reversed.
  - If any member fails, the whole group is held.
- **Quarantine scope.** An active fixture quarantine stops blocking a pair only
  when its single conflict is the candidate pair playing the same match twice.
  Every other quarantine still blocks.
- **Survivor tie-break.** When every survivor check abstains, the survivor is
  chosen by the first of these that differs:
  1. a verified, not provider-scoped, identity;
  2. more eligible history;
  3. the longer continuous history;
  4. more downstream dependents (forecasts and fixtures).

  If every criterion is equal, the pair stays held.
- **Identity integrity.** Clubs stay distinct by country, competition, gender,
  age group, reserve status and historical continuity. Name or alias similarity
  never merges on its own, and provider-native mappings must be unambiguous.

### Provisional team admission

The owner authorized prevention on 30 November 2026
([decision](../evidence/owner-decision-provisional-team-admission-2026-11-30.json),
`AUTHORIZE_PROVISIONAL_TEAM_ADMISSION_V1`, contract `TeamProvisionalAdmissionV1`).

- **Every pathway.** A database trigger records each team inserted into
  `football.product_teams` as `PROVISIONAL` in `football.team_identity_admissions`,
  with the inserting runtime as its pathway. Teams that existed before the
  ledger are `CONFIRMED`; teams absorbed by a merge in force are `CROSSWALKED`.
- **Crosswalk.** A provisional team whose provider schedule aligns with exactly
  one `CONFIRMED` team under `schedule_corroborated_crosswalk_v1` is proposed as
  a crosswalk. The standing reconciliation applies it as an ordinary gated,
  backed-up and reversible merge, and the merge trigger marks the admission
  `CROSSWALKED`. A reversal restores the earlier state.
- **Survivor.** A provisional team never survives a `CONFIRMED` one.
- **New club.** A team is confirmed only when none of its observed matches meets
  a canonical team at the same kickoff, it has at least three observed matches
  and it was admitted at least seven days earlier. Any conflicting, ambiguous or
  partial alignment keeps it provisional with the reason and a retry.

### Provider placeholder teams and native bindings

On 30 November 2026 the owner extended admission to the teams FotMob and
PitchAPI minted before the ledger
([decision](../evidence/owner-decision-reopen-legacy-placeholder-teams-2026-11-30.json),
`REOPEN_LEGACY_PLACEHOLDER_TEAMS_V1`).

- **Placeholders.** A pre-ledger `CONFIRMED` team whose ID is the provider-scoped
  identity of exactly one native, and that no other native, provider or trusted
  mapping names, returns to `PROVISIONAL` through
  `football.reopen_legacy_team_admission`, the only path for that transition.
  Provisional admission then settles it as above.
- **Native mappings.** Each FotMob and PitchAPI sync first runs schedule
  corroboration on retained evidence and replays held natives whose teams are
  admitted, within 25 competitions and 60 seconds, before any request. Only
  Soccerway evidence moves a kickoff.
- **One native per fixture.** A provider native last seen unplayed is superseded
  by the provider's reissue of the match; any other second automatic native is
  held as `PROVIDER_NATIVE_COLLISION`. Operator reviews keep precedence. A binding
  resolved again through admitted entities is requalified once.

### Remaining identity holds

On 30 November 2026 the owner authorized further rules for the pairs still held
([decision](../evidence/owner-decision-resolve-remaining-identity-holds-2026-11-30.json),
`RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1`). Every other gate still applies.

- **Own-copy resolution.** An active `DUPLICATE_RESOLVED` that already pairs the
  pair's own two copies of a match, whichever copy it kept, is the same decision.
  It is kept and no longer holds the merge.
- **Resolution discovery.** An active duplicate resolution whose two fixtures
  share competition, kickoff and one side's club makes the two teams on the other
  side a candidate pair, if their category markers agree.
- **Opponent-copy quarantine.** The quarantine scope rule also covers a twin whose
  opponent is an already merged copy of the same opponent.
- **Competition reconciliation (COMP-01).** Provisional and season-named copies
  of one competition are reconciled to the verified competition under the
  `schedule_corroborated_crosswalk_v1` competition thresholds, reversibly and
  without deleting fixtures. Two rules record a redirect:
  - `crosswalk_successor_v1`: every mapping of the copy is closed and the same
    provider IDs are open on exactly one verified competition;
  - `schedule_corroborated_competition_v1`: the copy's fixtures, read as
    observations with its teams as native IDs, align with the root's fixtures.
    The aligned one-to-one team pairs become team identity candidates, which
    settles leagues where both clubs of every match were duplicated.
  The standing reconciliation then moves each redirected copy's product fixtures
  and history rows to the root in journaled batches of 200
  (`football.rehome_competition_batch`), reassesses each moved fixture with the
  scoped same-event resolver, and retires a copy left with no product rows: it
  stays for lineage and provider mappings and leaves the public competition list.
  Canonical `football.matches` keep the competition they were recorded under. A
  fixture waiting in the same-event queue moves in a later batch, and every move
  is reversible (`football.reverse_competition_rehoming`, required before a
  redirect can be reversed).

### Subsequent merges of merged teams

On 1 December 2026 the owner amended the V1 eligibility rule "no earlier merge
decision" ([decision](../evidence/owner-decision-subsequent-team-merges-2026-12-01.json),
`AMEND_TEAM_MERGE_POLICY_SUBSEQUENT_MERGES_V1`). Candidate pairs are first
restated between current merge roots, so a pair an earlier merge already joined
is settled rather than held.

- **Lineage root.** A team whose every decision is a `MERGED` it survived, each
  still in force, may take part in a later merge. A team that was absorbed, or
  whose history holds a reversed or superseded decision, stays held as
  `EARLIER_MERGE_DECISION`.
- **Survivor.** The root survives and counts as a survivor check of its own.
  Chains stay refused by the decision trigger and no redirect is re-pointed:
  `LINEAGE_ROOT_NOT_SURVIVOR` and `MULTIPLE_LINEAGE_ROOTS` hold the pair.
- **Whole lineage.** The other team is checked against every absorbed member:
  `LINEAGE_MEMBERS_MEET`, `LINEAGE_MEMBERS_SAME_DAY`,
  `LINEAGE_UNPAIRED_MEMBER_MATCH` (a match only the member holds, which the
  root's gate cannot pair) and `LINEAGE_CATEGORY_MARKERS_DIFFER`.
- **Gates and apply.** The contract's own gate, the exclusions and the
  after-merge checks are unchanged. The plan records the root's live decisions
  (`merge_lineage`); apply revalidates them under the identity fence and
  refuses a changed lineage (`REFUSED_LINEAGE_CHANGED`). Reversing the later
  merge leaves the earlier ones in force.

### Corrected merge gates

On 5 December 2026 the owner directed that unnecessarily restrictive gates be
corrected without loosening identity accuracy
([decision](../evidence/owner-decision-correct-team-merge-gates-2026-12-05.json),
`CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1`). Every other gate still applies.

- **Settled copies (`SETTLED_DUPLICATE_COPIES_V1`).** Copies that active
  duplicate resolutions already serve as one representative, followed through
  chains, are one match rather than `PAIR_NOT_ONE_TO_ONE`; nothing is resolved
  and retired copies need no score. One further unresolved copy that pairs
  exactly with that representative (or with a copy served as a third ID's copy)
  is resolved into it, unless only that copy is eligible history (see the
  12 December extension below).
- **Season window (`SEASON_OVERLAP_WINDOW_V1`).** A season's threshold counts
  only fixtures in the stretch both IDs cover. A season without overlap asks for
  no pairs if another season shows the full minimum, else
  `SEASON_WINDOWS_DISJOINT` holds the pair.
- **Exclusions.** An `OPERATOR_HOLD` quarantine made only of duplicate-copy
  categories no longer excludes the pair. A provisional or unresolved upcoming
  fixture holds it only when another ID of the club plays in the same
  competition within 36 hours, or its schedule is `CONTRADICTED`.
- **Partial groups.** A group member held only by holds that wait for evidence
  is `GROUP_MEMBER_PENDING`; the passing members merge into the same survivor as
  their own group. A conflict, meeting or category or survivor disagreement
  still holds the whole group.

On 12 December 2026 the owner extended three of these rules after they held
Kasımpaşa, one club under three IDs whose shared matches all agree
([decision](../evidence/owner-decision-extend-team-merge-gates-2026-12-12.json),
`EXTEND_TEAM_MERGE_GATES_FOR_UNRELIABLE_KICKOFFS_V1`):

- **Exclusions.** A duplicate-copy quarantine may also carry `KICKOFF_ERROR`.
  `KICKOFF_ERROR` alone still excludes the pair.
- **Season threshold.** A season in which one ID holds only copies with a
  flagged or date-only kickoff asks for no exact pairs, if another season shows
  the full minimum and no copies on one date disagree on side or score.
- **Settled copies.** When the further copy is eligible history and the
  representative is not, the representative is resolved into that copy, if
  forecast lineage follows every copy it served.

### Owner decisions

- Approve the merge contract.
- Approve the evidence thresholds.
- Approve the Hoffenheim apply.
- Approve each later batch. `ProductTeamMergeAutomationPolicyV1` was approved as
  amended on 18 November 2026. It replaces batch decisions only once its
  activation prerequisites are verified.
- Approve rules for multi-ID groups separately, when they are proposed.
- Decide the other Hoffenheim IDs `96cb84c5…` and `14986908…`, a group of three.

## 2. Verified fixtures stuck LIVE

### Finding

26 verified fixtures were `LIVE` on 17 November.

| Group | Count | Route |
| --- | --- | --- |
| FotMob holds a final, but the match is unbound | 2 | Lanús v Gimnasia M. (FotMob `1000019611`, FT 1-1) and Cúcuta v Santa Fe (`1000014209`, FT 1-0). The observations exist with no canonical fixture. |
| Within API-Football's request window | 1 | Primera Premier, 17 November; normal recovery |
| Conflicting provider status | 1 | Ümraniyespor v Boluspor: FotMob stuck `LIVE` at 0-1, PitchAPI `POSTPONED` |
| Abandoned | 1 | Deportivo Madryn v Maipú: FotMob last showed 3-1 and never finished |
| API-Football only, outside its 1-day window | 21 | Copa Venezuela, Jamaica Premier League and others. FotMob and PitchAPI do not list them. |

### Plan

1. **Bind the two FotMob matches through the existing reviewed-mapping path.**
   - Run `provider-mapping-review` against the verified API-Football twins.
   - Apply only when competition, kickoff and both team names agree.
   - The finished observation then reaches the fixture through the normal correction rules.
   - The result-quarantine triggers hold the result if providers later disagree.
2. **Bounded automatic recovery.** A worker revisits each verified fixture that has been `LIVE` more than 6 hours after kickoff.
   - It checks every enabled provider bound to the fixture.
   - It accepts only a finished regulation-time final from a bound provider. It never infers a score.
   - Each fixture is retried at most once a day for 14 days. After that it becomes `RESULT_UNAVAILABLE` and stays in review.
   - API-Football requests stay inside `MATCHFORGE_API_FOOTBALL_RECOVERY_WINDOW_DAYS`.
3. **Conflicts and abandonment.**
   - Ümraniyespor v Boluspor stays `LIVE` until a second provider confirms a status or an operator records one.
   - Deportivo Madryn v Maipú needs an operator-recorded `ABANDONED` with its evidence reference. It is never given a score.
4. **The 21 API-Football-only fixtures** need either a larger API-Football plan or a provider that covers those competitions (Gate F). Until then they are reported as unavailable, not failed.
5. **Metrics.** Export these counts by reason:
   - verified `LIVE` older than 6 hours;
   - recovered;
   - unavailable.

### Owner decisions

- Approve the two FotMob bindings.
- Approve the abandoned status for Madryn v Maipú.
- Decide between the API-Football plan and Gate F coverage.

## 3. PitchAPI Gate E

### Readiness on 17 November

- **Window:** 18 November 22:15 to 19 November 02:15. Four verified Série A fixtures are bound to PitchAPI and still `SCHEDULED`:
  - Coritiba v Santos 22:30, also bound to FotMob;
  - Remo v Chapecoense 23:00;
  - Cruzeiro v Palmeiras 23:30;
  - Flamengo v Athletico Paranaense 23:30.
- **Flags:** `MATCHFORGE_PITCHAPI_ENABLED=true` and `MATCHFORGE_PITCHAPI_LIVE_ENABLED=false`. The live flag is read at API start, so turning it on or off needs a restart.

### Plan

1. **At 20:15 on 18 November (T−2h)**, re-verify:
   - the four fixtures (status, bindings, kickoff);
   - the PitchAPI token and quota with one dated schedule request;
   - API, SSE and sync health;
   - that a recovery point newer than the last data change exists.

   Record a baseline:
   - live snapshot counts;
   - provider request counts;
   - the result-quarantine count;
   - the refresh queue generation total.
2. **At 22:00 (T−15m)**, with the owner's yes at the window:
   - set `MATCHFORGE_PITCHAPI_LIVE_ENABLED=true` in FotMob-primary, PitchAPI-fallback mode for at most 20 matches;
   - restart the API;
   - confirm `readyz`, SSE `ready` and the flag in the startup log.
3. **During the window**, every 15 minutes check:
   - PitchAPI poll count against the plan;
   - live score agreement with FotMob for Coritiba v Santos;
   - snapshot freshness against `MATCHFORGE_LIVE_STALE_AFTER_SECONDS`;
   - no lock-order or worker-ownership errors;
   - quarantines opened.

   **Stop rule:** turn the flag off and restart on any of these:
   - quota above 80%;
   - a provider error rate above 20% over 15 minutes;
   - a score regression;
   - any unhandled worker error.
4. **At 02:15**, turn the flag off, restart and verify health.
5. **Pass criteria, fixed before the window:**
   - all four fixtures reach `FINISHED` with regulation-time scores;
   - the three PitchAPI-only fixtures are served from PitchAPI within the stale threshold;
   - no quarantine is opened by PitchAPI against FotMob on Coritiba v Santos;
   - no stop rule fires.

   Record `PASS`, `PASS_WITH_WARNINGS` or `FAIL`, then stop.

### Owner decisions

- Activation at the window.
- Accepting the result after the window.
- Any continued enablement, which is a separate decision.

## Release policy

A merge into `main` authorizes its release. The release agent added by
[PR #297](https://github.com/sir-radar/match-forge/pull/297) (merged 17 November)
deploys each merged commit once its required CI checks pass, with no manual
approval, command or restart. It is the only deployment path; see
[Automated releases](rollback-policy.md#automated-releases). Each implementation
PR from these plans is therefore deployed by merging it.

The merge authorizes code and declared migrations only. The data operations and
activations above keep their own owner decisions:

- each team-merge apply and batch;
- the FotMob bindings and the abandoned status;
- the Gate E activation and its acceptance.

The operating state of the agent and of the release policy is recorded in
`docs/project-status.json` under `release_recovery_readiness`.
