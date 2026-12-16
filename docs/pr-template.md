# Pull Request Template

Use this structure for substantial MatchForge pull requests. Omit sections that are genuinely not applicable rather than filling them with boilerplate.

## Summary

Describe the final behavior change in a few concrete sentences.

## Why

Explain why the change is needed.

Reference, where available:

- task/issue;
- `PLAN.md` phase or milestone;
- resolved owner/Wayfinder decision;
- bug/reproduction;
- architecture requirement.

Link the source Issue with `Closes #N` when this PR completes it, or `Refs #N`
with the pending conditions when it does not
([Issue closure](git-delivery.md#issue-closure)).

## What Changed

Group by responsibility, not just filenames.

### <Area / Module>

- What was added.
- What changed.
- What was removed.
- Important behavior.
- Important invariants.

## Architecture / Contract Impact

Explain any effect on:

- module ownership;
- dependency direction;
- schemas/contracts;
- point-in-time rules;
- provider contracts;
- forecast contracts;
- artifact contracts;
- public/cross-module interfaces.

If none:

```text
N/A — implementation remains within existing contracts.
```

## Data and Point-in-Time Safety

For modelling, ingestion, feature, or evaluation changes, explain:

- football cutoff behavior;
- knowledge cutoff behavior;
- target-match isolation;
- same-kickoff behavior;
- leakage protections;
- source traceability.

If not applicable:

```text
N/A — no historical or point-in-time data path changed.
```

## Model / Statistical Changes

For modelling PRs, document:

- model family;
- mathematical behavior changed;
- parameters/configuration;
- probability behavior;
- assumptions;
- numerical tolerances;
- whether expected predictions intentionally changed.

If not applicable:

```text
N/A — no model mathematics changed.
```

## Persistence / Migrations

Describe:

- migrations added, each with its declared effect and why the SQL warrants it;
- `make migration-safety-check` base and head SHAs and result (required when SQL changed);
- the `tests/integration/test_migration_<version>.py` test for each `BEHAVIOR_CHANGE`;
- constraints/indexes added;
- upgrade behavior;
- compatibility implications;
- rollback/reconciliation considerations.

If none:

```text
N/A — no persistence changes.
```

## Artifact / Serialization Impact

Describe changes to:

- model artifacts;
- manifests;
- serialization;
- checksums;
- reproducibility;
- compatibility versions.

If none:

```text
N/A — no artifact contract changed.
```

## Backward Compatibility

State:

- whether existing callers remain compatible;
- whether adapters were added;
- whether an old path is deprecated;
- whether a breaking change exists;
- how consumers were migrated.

## Test Footprint

Paste the `make test-footprint` summary. Delivery requires this section when the branch adds a test file, removes tests or adds an unconditional skip ([docs/testing.md](testing.md#test-footprint)). For each new file or removal, say in a line:

- the behavior protected, or no longer needing protection;
- the existing coverage considered;
- the expected execution-time effect.

Coverage beyond the [risk-based minimum](testing.md#risk-based-verification) names the failure mode it catches.

## Verification Performed

List exact commands actually executed and actual outcomes.

Example:

```text
make check
PASS

uv run pytest tests/models/test_elo.py
18 passed
```

Never include a command that did not run.

## Evidence / Generated Artifacts

List relevant durable evidence, where applicable:

- evaluation reports;
- validation reports;
- manifests;
- fixture output;
- benchmark output;
- model hashes;
- recovery proof.

Do not add transient evidence documents merely to fill this section.

## Post-Deployment Operations

Every ordinary PR adds one uniquely named declaration at
`infrastructure/release/operations/<id>.json`; mother and sync PRs include one
per merged change. Link the declaration(s) and the
[post-deployment operation procedure](operations/rollback-policy.md#post-deployment-operations).
Use `NONE` when no follow-up operation is needed. For `REQUIRED`, explain each
handler, expected verification, separate owner authorization, prerequisites,
recovery point and compatibility with later
releases. Record `NONE` for a rollout that needs only service deployment.
A change that lets existing data be repaired, recovered, settled, re-qualified
or rebuilt declares that work with a registered handler (for example
`result-recovery-drain@1`) and names the issue that receives the evidence in
`issues`. If no deployed handler can do it yet, add the handler in this PR and
list the operation in `infrastructure/release/adopted-operations.json`, which
the agent reads from the serving release once this PR deploys; never leave it
to a manual command.

## Documentation

Say which canonical documents changed and which files were added or deleted. For a PR that finishes a feature, also confirm:

- the feature is merged, tested and, where it applies, deployed and verified;
- its lasting facts (what, why, where in the code, configuration, limits, PR links) are a short section in the canonical document;
- its plans, checklists, progress notes and generated reports are deleted, and links to them are fixed;
- evidence an owner decision or `docs/project-status.json` cites is kept;
- `make docs-check` passes.

Do not add a separate completion report; this section is the record. See [the documentation lifecycle](README.md#documentation-lifecycle).

## Risks and Limitations

Document known limitations, such as:

- retrospective knowledge-time limitation;
- provider coverage;
- sparse calibration support;
- intentionally deferred behavior;
- numerical assumptions.

Do not hide known limitations.

## Out of Scope

State important work intentionally excluded.

Do not invent speculative follow-up work.

## Checklist

- [ ] Scope matches the requested task.
- [ ] No unrelated files are included.
- [ ] Relevant tests were added/updated.
- [ ] Relevant tests pass.
- [ ] Lint/format/type/static checks pass.
- [ ] Complexity requirements pass.
- [ ] Minimality/dead-code review passed.
- [ ] No task-introduced unused, duplicate, speculative, placeholder, or superseded code remains.
- [ ] Point-in-time/leakage checks pass where applicable.
- [ ] Migrations were validated where applicable.
- [ ] Serialization/reproduction checks pass where applicable.
- [ ] Documentation was updated where required; a finished feature's temporary documents are retired and `make docs-check` passes.
- [ ] No quality gate was weakened.
- [ ] No placeholder implementation remains.
- [ ] PR body matches the final diff.
