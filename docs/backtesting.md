# Backtesting and Point-in-Time Evaluation

## Purpose

This document defines MatchForge's durable rules for historical forecasting, leakage prevention, chronological evaluation, and calibration fitting.

Specific Sprint/phase corpora, thresholds, metrics, and current decisions live in their versioned policies/evidence and owner/Wayfinder decisions.

## Two time axes

Every historical forecast must respect:

```text
football_cutoff
knowledge_cutoff
knowledge_mode
```

### Football time

A training observation must be football-historically eligible for the target.

No event/result after the approved football cutoff may enter training or features.

### Knowledge time

A fact must also satisfy the approved rule for when MatchForge could know it.

Where historical provider availability cannot be proven, use the approved weaker retrospective knowledge mode rather than pretending strict historical availability is known.

Do not collapse these concepts into one vague `as_of`.

## Contract separation

Use distinct contracts for:

```text
historical labelled training rows
label-free pre-match forecast context
post-prediction evaluation outcomes
```

The pre-match forecast context must structurally exclude target:

- score;
- result;
- corners;
- shots;
- possession;
- post-match statistics;
- any other outcome-derived field.

Do not rely on model code to ignore forbidden fields.

## One point-in-time dataset authority

Historical eligibility belongs to one provider-neutral point-in-time dataset layer.

Conceptually:

```text
PointInTimeMatchDatasetProvider
        ↓
eligible MatchForge history
        ↓
Elo / Dixon-Coles / corner models / challengers / evaluator
```

Models must not independently query current database state for "previous matches".

Retained product history must pass `make canonical-history-audit` before a new
evaluation corpus is selected. `football.history.fixture_identity` resolves exact
home-team, away-team, and kickoff candidates into `RealFixtureIdentityV1` records.
Provider-ID contradictions, unsupported competition disagreements, and remaining
team/kickoff conflicts are quarantined. Source rows and provider lineage remain intact.

### Regulation-time scores

Goal models read 90-minute results. `football.history_regulation_score(fixture,
competition, knowledge)` decides, using only evidence known by the knowledge cutoff,
whether an eligible history row is a regulation-time score. The champion history
readers, the V3 family views and the three `science_*` history routines all apply it.

- A provider observation that states extra time or a penalty shootout excludes the row.
- A fixture's score basis is read as it stood at the knowledge cutoff: the
  `product_fixture_effects` journal (from 28 November 2026) gives the value
  before any later change.
- `REGULATION_90` admits the row. `UNKNOWN` admits it only with a regulation-time
  provider observation or official result decision, or when the competition is a
  `LEAGUE`. League matches are not played to extra time. Promotion play-offs
  registered as leagues are the known exception and remain an open policy question
  (#1607).

This filter is interim protection, not a fix. Rows it excludes stay in the
database with all their evidence, and they return to eligibility as soon as a
provider's regulation-time evidence for them is recorded.

The V1.3 evaluator reads admitted `ResolvedHistoricalMatchV1` records from
`football.fixture_identity_resolutions`. Qualification counts, snapshots, Elo,
champion forecasts, and competition priors use those same real fixtures. Selected
target real-fixture IDs are excluded in SQL before historical outcome columns are
loaded. Each sealed target batch is admitted once after its forecasts are frozen.

`make v2-final-readiness` checks the frozen models without opening target outcomes.
A failed rehearsal records `PREEXECUTION_DATA_INTEGRITY_BLOCK` and leaves
`logical_executions = 0` and `outcomes_loaded = false`. A frozen ensemble that needs
an unavailable champion component fails readiness; changing its weights or
substituting another component requires a separate owner decision.

## Same-kickoff batching

Matches that could not legitimately observe each other's outcomes must be forecast as one batch.

Correct:

```text
state before batch
→ fit/update only from previously known history
→ forecast every target in the batch
→ persist/freeze every forecast
→ reveal outcomes
→ update state for future batches
```

Forbidden:

```text
forecast A
→ reveal A
→ update model/calibration
→ forecast simultaneous B
```

When temporal ordering is ambiguous, prefer conservative batching or exclusion.

Any confirmed same-batch leakage is blocking regardless of metrics.

## Walk-forward evaluation

Authoritative football evaluation is chronological walk-forward evaluation.

The evaluator owns:

- training-window policy;
- target selection;
- minimum-history policy;
- retraining cadence;
- chronological batching;
- target-outcome release;
- metrics;
- calibration comparison;
- reporting.

Models must not implement independent backtest loops.

Do not use random train/test splitting as authoritative football forecasting evidence.

## Reference models

Complex models must be compared against compatible simpler references on the same governed targets.

A model does not earn promotion because its standalone metric "looks good".

Complexity must earn its place.

## Proper scores

Use the versioned evaluation policy.

Common primary metrics include:

- Log Loss;
- Brier Score;
- RPS;
- NLL;
- CRPS.

Accuracy, MAE, and RMSE are supporting metrics unless a frozen policy says otherwise.

Do not change the scoring policy after seeing authoritative results.

## Paired comparison

When uncertainty intervals are required, use the frozen paired resampling policy.

Candidate and reference forecasts must use the same target blocks/samples.

Do not use a different resampling design to rescue a failed candidate after results are known.

## Calibration

Calibration is a separate model layer.

Never overwrite raw probabilities.

Keep:

```text
MODEL_RAW
MODEL_CALIBRATED
```

as distinct forecast variants.

Calibration may train only on:

```text
previously generated out-of-sample predictions
+
outcomes already known before the next calibration fit cutoff
```

Never fit calibration on:

- base-model in-sample predictions;
- future outcomes;
- the target match;
- the full season retrospectively and apply it as historical.

Calibration follows the same same-kickoff batching rules.

If calibration does not improve out-of-sample evidence, retaining raw probabilities is valid.

## Leakage tests

Historical modelling changes should test applicable cases:

- future match excluded;
- target match excluded;
- target outcome inaccessible before forecast;
- same-kickoff matches isolated;
- historical corrections obey knowledge time;
- current-state shortcuts cannot enter historical evaluation;
- calibration target excluded;
- feature lookbacks use prior history only.

A leakage defect is a hard failure.

## Authoritative target firewall

When a Wayfinder route or owner decision forbids access to an authoritative target population:

- do not load it;
- do not inspect it;
- do not join against it;
- do not forecast it;
- do not score it;
- do not derive new target-level diagnostics from it;
- do not tune against it.

A feasibility or training-only route must remain isolated from forbidden target material.

If the route defines `AUTHORITATIVE_TARGET_ACCESS` as a hard failure, any such access stops the route even if the model is technically correct.

## Frozen admission protocols

When a challenger has a precommitted training-only admission protocol:

- keep target/fold definitions unchanged;
- fit only from each fold's training history;
- do not use validation outcomes for tuning;
- apply the exact frozen inequalities;
- do not round or add tolerance after seeing the result;
- stop when a hard condition fails.

Passing feasibility does not imply admission.

Passing admission does not imply authoritative evaluation unless a later owner decision explicitly authorizes it.

## Sprint 2 walk-forward and scoring

`PointInTimeScopeV1` binds the exact dataset, source, feature version, policy,
two cutoffs, knowledge mode and target-set hash. The planner freezes one
outcome-complete population, including governed corner labels, before applying
warm-up. `WalkForwardTargetPlanV1` checks at least 10 prior completed matches per
team and 100 per competition using state from earlier batches. All targets at
one kickoff see the same history. Duplicate appearances by one team at a
kickoff fail. The plan contains label-free contexts and prior-history counts.

For the fixed retrospective EPL snapshot, regulation-time results become
available two hours after kickoff. Strict modes use governed claim timestamps.
Both planning and history require `outcome_known_at < football_cutoff`.
`Sprint2WalkForwardExecutor` fits and persists all four raw model forecasts
before requesting outcomes. `reveal_outcomes` requires explicit frozen target
IDs and exact lifecycle, kickoff, corner-label, dataset and cutoff lineage.
Reference forecasts use the same prior history and common targets.

### Corner outcome labels

`statsbomb-pass-type-61-corner-v1` counts only events with type ID/name
`30 / Pass` and pass-type ID/name `61 / Corner`. Partial ID/name matches
fail publication. Every counted event must have a unique canonical ID for the
exact match and home or away team. Zero is valid for a complete event stream.
The label binds match/team IDs, the scored observation and completed lifecycle
claim, dataset/snapshot/resource/file IDs, validator run, physical and logical
Parquet checksums, and the ordered qualifying event IDs and counts. Publication
verifies file bytes and is atomic and idempotent. The label inherits
`known_from` from the lifecycle claim and is absent from forecast contexts.
See [corner resolution commands](cli.md#commands).

### Frozen plan and metrics

The plan stores `WalkForwardTargetPlanV1.json` at
`target-set=<target-sha256>/plan=<full-plan-sha256>/`. The first hash covers
ordered label-free target contexts. The second also binds dataset specification
and history counts. The [JSON Schema](../schemas/contracts/walk-forward-target-plan-v1.schema.json)
validates the plan. Exact retries verify the original bytes.

The approved StatsBomb EPL 2015/16 corpus contains 380 resolved matches,
100 warm-up exclusions, 280 targets and 146 batches, with full outcome
coverage. The target set SHA-256 is
`c5b9ff5860d9d00d55ab58fe3dc044d41d95af49501d27275fdc2e0831bff362`.
The authoritative [phase gate](sprint2-phase-gate.md) records the executed
result and frozen acceptance policy.

Score 1X2 with log loss, multiclass Brier, RPS, accuracy and calibration
diagnostics. Score goals with joint NLL, total-goal CRPS, MAE, RMSE and Poisson
deviance. Score home, away and total corners with NLL, CRPS, MAE and RMSE.
Count support must capture `1 - 1e-12` mass within 1,000,000 counts or fail.
Calibration uses earlier out-of-sample predictions with outcomes known
strictly before the fit cutoff. Multiclass vector calibration preserves the
simplex. Over 2.5 and BTTS use Platt and isotonic challengers. Raw probabilities
stay immutable. The frozen policy requires ECE improvement within the locked
log-loss and Brier regression allowances.

Uncertainty uses 2,000 paired chronological moving-block resamples, block
size 10, 95% intervals and seed `20260831`. Retain resample deltas, artifact and
forecast UUIDs for each target, initial and final football cutoffs, and
`subgroup_diagnostics.parquet`. Subgroups use overall, month, team, competition,
home/away role, realized 1X2, realized-probability decile, and exact goal or
corner totals. Compare reruns only under equivalent target, code, dependency,
bootstrap, calibration and clean-worktree provenance.

## Reproducibility

An authoritative run must bind the applicable:

- dataset/source snapshot identities;
- build specification;
- model artifact identities;
- feature versions;
- cutoffs;
- knowledge mode;
- evaluation policy;
- code Git SHA;
- dependency lock;
- configuration;
- random seed where used.

A run is reproducible only when the same semantic specification reproduces the same logical target set and metrics within the documented tolerance.
