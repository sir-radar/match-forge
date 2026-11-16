# Global identity and result recovery: investigation (16 November 2026)

Phases 0 and 1 of the global competition, provider-link, external prediction and
recovery programme. Read-only: every operating query ran with
`default_transaction_read_only=on` in one `REPEATABLE READ` snapshot per census,
no provider was called and nothing was written. Counts are from that snapshot and
move as synchronization runs; rerun the census
for current figures.

## Phase 0: operating state and ownership

| Item | Value |
| --- | --- |
| Code | `main` at `92ac1ea` (PR #267). No open PRs. |
| Applied migrations | Through `202611180100_committed_product_events`; nothing on `main` is pending |
| Running | FotMob and PitchAPI `--date` syncs and the Go API watcher, from the main checkout at `main` |
| Programme PRs | #230, #231, #239, #241, #244, #246, #249, #255, #256, #257, #258, #260 and the P04 PRs #265–#267 are merged and deployed with the migrations above |

Merged does not mean every path is exercised: the census below shows which
recovery paths do not reach the cases this programme targets.

### Owners reused, not replaced

| Concern | Owner (module under `football.product`) | Consumers |
| --- | --- | --- |
| Native ID → canonical fixture | `operational_identity` (`_resolve_fixture`, `_reconcile_retained_members`, `_resolve_reviewed_member`) | FotMob, PitchAPI, API-Football syncs; result recovery replay |
| Schedule revisions | `fixture_schedule`, `reviewed_schedule`, `operational_reviewed` | resolver, Resolution Center `RESOLVE_DUPLICATE` |
| Duplicate display | `fixture_identity_resolutions` (`DUPLICATE_RESOLVED`, `ProductFixtureCrosswalkV1`), `fixture_reconciliation`, `product_effective_fixtures` | serving views, history, recovery |
| Duplicate review | `identity_worklist`, `fixture_duplicate_audit` (read-only) | Resolution Center, `identity-backlog` |
| Mapping trust | `identity_trust`, `product_mapping_trusted()`, `identity_admission`, `identity_evidence` | resolver, `apply-identity-backlog.sh` |
| Competition crosswalks | `competition_provider_mappings` (one provider competition → one canonical competition), `identity_crosswalks`, `competition_geography` | resolver, backlog |
| Result recovery | `result_recovery` (`due_fixtures`, `discover_unmapped_fixtures`, `_replay_retained`), P03 scheduler lanes | Go scheduler |
| External association | `external_match_context`, `external_prediction_matching` (policy V2), `external_prediction_association`, `external_prediction_recovery`, `external_match_audit` | `/predictions`, settlement, Resolution Center |

File overlap between the proposed PRs: `operational_identity.py` is shared by
stale-link repair (PR A) and provider linking (PR C); `result_recovery.py` by
historical recovery (PR E) and coverage automation (PR F); the `external_*`
modules are touched only by External V3 (PR D). Each phase below therefore
lands as its own commit so later PRs can be cut along these boundaries.

