# Identity-mapping evidence rehearsal, 14 November 2026

Dated record, not an owner decision. Nothing was applied to the operating database.

## What was rehearsed

`identity-backlog` (`python -m football.product.cli identity-backlog`) scores provider
mappings under `ProviderMappingEvidenceV1` and plans Resolution Center `RESOLVE_DUPLICATE`
requests. The rehearsal ran on a disposable copy of `pre_p03_m0100_restore` through the
same `resolution_center` preview and apply code the API uses, with the history identity
guard enabled.

A team mapping is ADMIT only when its provider ID appears at the exact kickoff of at least
three verified fixtures, on the same side, against at least two opponents, with at least
two of those opponents already trusted, at least one in the same competition, and no
verified fixture naming a different team or a different score. Names and dates are never
evidence. Mappings recommended in one round can anchor opponents in the next, so every
recommendation is rooted in mappings trusted before scoring. A competition is ADMIT when
at least three trusted team pairs land in verified fixtures of one competition and none
land elsewhere. Every planned request is screened: each competition and team it rebinds
must keep its current target or move to the target of an ADMIT record. Multi-way
duplicates and history-guard conflicts are held for the owner.

## Results on the copy

| Measure | Before | After |
| --- | --- | --- |
| FotMob team mappings scored (149) | ADMIT 52, REVIEW 76, REJECT 21 | all 52 ADMIT now trusted |
| Tier-2 FotMob competitions (20) | ADMIT 9, REVIEW 11 | all 9 now trusted |
| Duplicate cases (tier 1 / 2 / 3) | 395 (28 / 63 / 304) | 293 (8 / 23 / 262) |
| Qualified history rows | 538,692 | 538,762 (+70) |
| Verified recovery candidates (same instant) | 2,108 | 2,038 (−70) |
| Unresolved history identity conflicts | 6,610 | 6,610 |

104 requests were applied in two passes (9 competition admissions, 41 team admissions,
54 tier-1 duplicates). One tier-1 request was refused by the existing reviewed-context
check. P02 preservation hashes were unchanged. Across the 21 protected tables only
appends and the expected rebinding changes occurred: 18 changed fixtures, all of them
applied candidates; 97 closed provider match mappings; 11 superseded quarantine
resolutions; 10 observations bound to their verified fixture.

REVIEW reasons: 41 with too little repeated evidence, 34 with strong evidence but fewer
than two trusted opponents (mostly the National League, where no opponent is trusted
yet), one with none. REJECT: 19 closed mappings superseded by a current one, and 2 whose
verified fixtures name a different team.

PitchAPI, estimate only: 94 of 1,128 untrusted team mappings and 10 of 74 competitions
score ADMIT, which would raise PitchAPI matches with fully trusted identity from 61 to 567
of 3,816. The same approach can bootstrap a partial crosswalk; most PitchAPI teams have no
anchored evidence yet.

## Still needs owner judgement

- 40 cases where the verified fixture has no score and the twin has one; no case had
  contradicting scores.
- 15 verified pairs whose kickoff differs by 30 to 120 minutes.
- Multi-way duplicates: `m_1hdWAG` / `16964f8a` / `fotmob:1000014606`,
  `m_0V2Cm4` / `fed5885f` / `fotmob:5803626`, and two more of the same shape
  (`m_3xh6Zh`, `m_1inyoQ`), all held by the history-guard pre-check.
- The 76 REVIEW team mappings, especially the 34 with strong unanchored evidence.

Applying on operating is owner-run with
`scripts/identity/apply-identity-backlog.sh <OWNER_DECISION_ID>`, which rebuilds the plan
from live data and re-previews every request before apply.
