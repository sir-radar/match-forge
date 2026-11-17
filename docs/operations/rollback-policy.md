# Rollback, suspension and incident ownership

**Status:** proposed operating contract. Command names and RPO/RTO/SLO numbers must come from approved operational configuration, not be invented here.

- Each release records a signed/hashed deployment manifest referencing application revision, DB migration, feature/model/calibrator versions, Rust build, validation policy, API version, capability state and rollback target.
- Feature/model/calibrator/engine rollback changes *future* forecast routing only. Previously published forecasts, failed experiment records, simulation sidecars and decision events are immutable and retrievable.
- A broken schema migration requires a rehearsed compatible rollback or roll-forward remediation; never destructively revert immutable raw observations or historical probability artifacts.
- Rust parity/tail/hash failure immediately blocks **new simulation-required publication**, quarantines the offending build/policy and alerts owner. If and only if a separately approved analytic-only exception policy exists, operators may enable it within recorded scope and with visible response labelling.
- A tag parity/integrity failure disables enrichment, not the valid forecast. Alert incident owner and attach hash evidence.
- Provider availability/semantic failure quarantines affected input tier and associated new forecasts rather than silently substituting incompatible values.
- Restoration drills must verify backups, replay, RPO/RTO, artifact hash chain, target firewall and correct current capability flags. Record actual evidence and improvement actions.

See [simulation failure runbook](runbooks/simulation-failure.md), and [capability registry](capability-registry.md).

## Classify the exact release

Run `python -m scripts.release_risk --deployed <sha> --candidate <sha>` from
a trusted checkout. Both arguments are full Git commit SHAs. Use the deployed
build identity, not a local branch name. An unknown release or non-descendant
candidate cannot pass preflight.

Prose changes are low risk. The classifier inspects Goose Up SQL and recognizes
a narrow additive case. Destructive SQL and bulk data mutation are high risk;
modified or removed deployed migrations and unresolved effects block. For
executable and configuration changes, provide `--review <private-json>` from
the release review. It contains `deployed_sha`, `candidate_sha`, an evidence
`reference`, and `changes` (exact paths mapped to `effect` and `reason`).
Review code and its reachable operations, including startup, schedules, writers,
cache persistence, deployment config and filesystem effects. Use `READ_ONLY`,
`DISPOSABLE_CACHE`, `COMPATIBLE_OPERATION`, `ADDITIVE_MIGRATION`,
`DATA_MUTATION` or `DESTRUCTIVE`. Leave unresolved paths unclassified.
Create this file outside candidate-controlled automation. Review is evidence of
observed effects; it does not authorize operating changes.

Run `python -m scripts.release_preflight --candidate <sha> --policy <private-json>
--review <private-json> --json` in the operating environment for a read-only
decision. Omit `--json` for a short operator message. Only the two ready results
exit zero, and neither result authorizes deployment. Keep the policy and review
outside the candidate's control. The policy requires the approval reference,
PostgreSQL `database` identity (`name`, `oid`, `system_identifier`), explicitly
`allowed_scopes`, `max_capture_age_seconds`, and `reserve_bytes`.
`allow_disconnected_low_risk` is opt-in. It permits historical evidence reuse
for low risk with a warning; it does not make an offline backup accessible.

For moderate and high risk, `--compatibility` points to exact-commit isolated
rehearsal evidence: both SHAs, `schema_before` and `schema_after` lists, both
`previous_build_on_expanded_schema` and `candidate_build_on_expanded_schema`
set to `PASS`, and the evidence `reference`. For high risk, `--window` records
both SHAs, database identity, applied migrations, snapshot ID, evidence reference,
`protected_since`, `expires_at` and `nonrelease_writes_fenced: true`.
`--owner` binds the same database, migrations, commits and snapshot ID to an
expiring owner record with operation `DEPLOY_HIGH_RISK_RELEASE` and its reference.
An additional backup requires its own approval.

Goose records applied versions, not applied file checksums. The gate compares
the complete applied set with the deployed commit and rejects any rewrite in the
candidate. A successful worker record binds the enrolled Restic identity, verified
capture and isolated restoration; when mounted, preflight checks current
snapshot metadata without acquiring a repository lock or recopying verified
payloads. Measured database restore time does not establish an end-to-end RTO.
Preflight observes jobs and database locks at a point in time. Recheck under the
existing release and shared-work controls immediately before authorized execution.

## Record the decision and choose the recovery operation

Run preflight before the existing operating release review. Retain its JSON in
the protected release evidence directory alongside the compatibility proof and
the owner decision. The JSON records both commit SHAs, the applied migration set,
the risk, recovery-point identity and hashes of any supplied decision records.
Record the adopted build SHA and applied migration set again after release.
A ready result means another backup is unnecessary for that reviewed rollout;
it does not replace the release decision. A blocked result cannot be used to
proceed under this policy.

1. **Application rollback.** Confirm the previous build still supports the
   applied schema and current data formats, then use the existing service restart
   procedure to restore that build. Keep PostgreSQL, registered files and valid
   writes made after release. Stop if the earlier writer could reintroduce the
   defect or the current schema is incompatible.
2. **Migration recovery.** Prefer a rehearsed forward fix. Fence affected writers
   and obtain separate approval for consequential steps. Do not run `goose down`
   automatically. For an expand–migrate–contract change, rehearse old and new
   application readers on the expanded schema before any contract step.
3. **Data recovery.** Select the qualified point and scope for the incident,
   confirm repository and independent key access, and restore to isolated
   database and file roots first. Verify data, lineage and artifacts using
   [the recovery runbook](../recovery.md). Review data written since capture
   before choosing adoption. Operating replacement always needs a separate
   owner decision.

To show a recorded decision in Admin → Backup & Recovery, publish the JSON
from the trusted local preflight into `.local/release-readiness.json` at the
running API's repository root. Use a temporary file with mode `0600` and
rename it into place. The Admin route exposes only the risk, result, time,
reason and PITR observation. It blocks a ready record for a different running
build and labels all results as recorded observations. The release decision
and the full evidence stay in the protected operator release records.

## Prepare and start a controlled application release

Keep the operating processes outside the development checkout. `make dev` is a
development command. Its Go watcher and Next development server can reload
changed files immediately. Until an approved cutover replaces both operating
processes, do Git work that changes files in an isolated checkout.

From a trusted checkout with the pinned toolchain installed, run
`scripts/prepare_release.sh FULL_COMMIT RELEASES_ROOT RUNTIME_WORKSPACE`. Use
the existing protected releases directory and pass the operating workspace
that contains the existing `.local` state as the third argument. It builds
a detached copy at `RELEASES_ROOT/FULL_COMMIT` and leaves an incomplete copy unusable if
the build fails. It does not read operating secrets or start any service.
Keep prepared copies under operator control. Never pull into a release copy.
Backups continue to read previously registered originals and private policy
files from the operating workspace. Their application archive comes from the
detached release, and the backup still verifies every captured checksum.
Storage inventory and cleanup review continue to use the operating workspace.
Retain the previous approved copy until application rollback has been verified.

Run the documented preflight against the intended database. An unidentified
legacy binary blocks the normal gate. An initial cutover from that binary
requires an explicit owner decision and a separately identified, compatible
rollback artifact. A checkout SHA or process start time cannot establish the
legacy build's identity.

After approval, run `scripts/start_release.sh api RELEASE_DIR RUNTIME_ENV
OWNER_APPROVAL` and `scripts/start_release.sh web RELEASE_DIR RUNTIME_ENV
OWNER_APPROVAL` as the operating service user. Start one instance of each on
the designated operating ports. Use the existing absolute data and storage
policy paths in the protected runtime environment. Keep the existing Compose
project identity so the backup worker resolves the same database and volume.
The runtime environment is a trusted owner-only shell file. The separate
owner-only JSON approval includes `operation` set to `DEPLOY_APPLICATION`,
the full `candidate_sha`, the owner decision `reference` and an offset-aware
`expires_at`. The launcher authorizes starting that artifact within the
recorded window. Arrange any later restart under the approved operating
procedure. The launcher does not migrate the database, apply a backup or
change archive settings.

Immediately check API `/healthz`, `/readyz`, and `/version`, plus web
`/api/version` and the Admin Backup & Recovery page. Both version responses
must report the approved SHA and version. Each reports its own UTC launch
timestamp in `deployed_at`. Record the responses with the release manifest.
Check the applied migration set, verified backup scope and sync health against
the preflight. Stop on mismatch or regression. For application rollback, use
an independently approved prior prepared release and the same checks with the
current schema.
