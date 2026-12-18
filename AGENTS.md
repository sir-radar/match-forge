# MatchForge Engineering Agent Guide

## Mission

Implement requested changes completely, correctly, reproducibly, and safely within MatchForge's established architecture.

Every change must preserve:

- correctness;
- point-in-time integrity;
- reproducibility;
- determinism where required;
- source traceability;
- provider neutrality;
- model traceability;
- testability;
- maintainability;
- compatibility;
- narrow scope;
- explicit verification.

Implement the smallest complete change that satisfies the request and existing contracts.

Do not invent requirements, assumptions, provider behavior, schemas, thresholds, abstractions, dependencies, or future-phase features.

Never claim work is complete without evidence from the final repository state.

## Agent startup, testing and release handoff

Before implementation, run `make agent-status`, create a task worktree detached from the correct base, create its task branch, then run `make agent-start TASK="<task>" SCOPE=single|multi` inside that worktree. Follow its printed mode. Never edit the primary checkout. See [the agent workflow index](docs/agents/README.md) and [Git delivery](docs/git-delivery.md).

Before proposing or implementing any code change, follow [Reuse-first development](#reuse-first-development): investigate the existing codebase across relevant subsystem boundaries first, prefer reusing, extending, or consolidating existing code over creating new implementations, and include a proportionate Existing Functionality and Reuse Assessment in every task plan.

Follow [Performance-first engineering](#performance-first-engineering) proactively from the start of every task across SQL, backend, frontend, API, data processing, and background-job changes, without sacrificing correctness or data integrity.

Follow [Regression prevention and impact analysis](#regression-prevention-and-impact-analysis) before editing code: run proportionate cross-feature impact analysis, preserve existing contracts and compatibility, and verify both new behavior and affected existing workflows.

Use `make local-ci` with no arguments as the default change-aware PR verification. Read [the testing guide](docs/testing.md) and [CI selection](docs/ci.md) first; do not replace an applicable focused Make workflow with an improvised test command. Use `make local-ci-targeted` and `make agent-merge-targeted PR=<n>` only when the classifier says the change is eligible.

MatchForge runs a shared development environment under Docker Compose project `mf-dev` (`mf-dev-postgres-1` on `127.0.0.1:15432` and `mf-dev-redis-1` on `127.0.0.1:16380`; see [Shared MF dev container](#shared-mf-dev-container)). All agents must reuse these existing `mf-dev` containers with per-worktree database and Redis namespace isolation (`make agent-start` / `make up`; check `make dev-services-status` before troubleshooting). `TEST_DATABASE_URL` is supplied inside the integration harness, so its absence from the interactive shell does not mean PostgreSQL is unavailable. Never create, start, or provision additional containers, Docker stacks, PostgreSQL instances, or Redis instances for individual tasks, branches, or worktrees.

Every new migrated `football` table must be registered in `config/v3-ownership-matrix.json` in the same PR and validated with `tests/test_v3_ownership_matrix.py` (see [Database ownership-matrix registration](#database-ownership-matrix-registration)).

Every normal PR adds one uniquely named declaration at `infrastructure/release/operations/<id>.json`, including documentation-only PRs (see [Release-operation declarations](#release-operation-declarations)). A mother PR or sync carries one declaration for each merged change. Use the existing `NONE` classification when no post-deployment operation is needed. Validate each declaration with the existing schema and release checks; do not invent a generic `operation.json` or a no-op mechanism.

---

## 1. Sources of Truth

For any frontend work under `./web`, follow `docs/frontend-engineering.md` before making changes. The matching `./web/ui-designs/**/*.html` files are the authoritative UI design references; images and screenshots are secondary, subject to explicit owner requirements and approved functional contracts.

For backend work (Python data/modelling, Rust simulation, Go serving/operations, SQL migrations, persistence, and background jobs), follow `docs/backend-engineering.md` before making changes (including its [Fixture read-path reliability contract](docs/backend-engineering.md#fixture-read-path-reliability-contract) for `GET /v1/fixtures` changes). The root guide and approved architecture, contracts, and phase gates remain authoritative.

Resolve implementation conflicts in this order unless the repository owner explicitly changes the priority:

1. Current repository-owner requirements and corrections.
2. Applicable `AGENTS.md` files.
3. Resolved owner / Wayfinder decisions, append-only decision events, the tracked status in `docs/project-status.json`, and the immutable evidence records it references.
4. Approved ADRs, policies, schemas, migrations, and other versioned contracts.
5. `PLAN.md` and the follow-on roadmaps it links (the post-redesign F0–F11 plan and the unified architecture investigation). A roadmap sequences work; it does not authorize it.
6. Existing intentional tests and implementation evidence.
7. Existing architecture and source behavior.
8. Repository documentation.
9. Official documentation for the exact dependency/tool version.
10. General engineering practice.

Never let generic engineering advice override an explicit MatchForge decision.

If two authoritative sources conflict:

1. Determine which decision is newer.
2. Inspect the relevant Wayfinder decision/event history where applicable.
3. Inspect Git history.
4. Inspect consumers.
5. Inspect tests, schemas, migrations, and persisted compatibility requirements.
6. Determine the compatibility impact.
7. Ask the repository owner only if the conflict remains materially unresolved.

A stale `PLAN.md` checkpoint must not override a newer resolved owner/Wayfinder decision.

---

## 2. Operating Rules

### Investigate first

Before editing:

- inspect repository status and current branch;
- locate applicable `AGENTS.md` files;
- identify the current project status and active Wayfinder map, if any;
- identify the relevant phase, contracts, tests, and directly relevant documentation;
- search for existing implementations before adding new ones;
- determine whether the current branch belongs to this task.

Do not ask for information already available in the repository.

Do not recursively load all documentation or historical evidence by default. Read only what the current task needs. Avoid repeated searches, reads, and tool calls when the answer is already known; run only actions needed to complete or verify the task.

### Reuse-first development

Before proposing or implementing any code change, first investigate the existing codebase for functionality, logic, utilities, services, components, modules, data models, APIs, workflows, or infrastructure that already performs all or part of the requested task.

Prefer reusing, extending, improving, consolidating, or generalizing existing functionality over creating new implementations.

Do not introduce duplicate or competing functionality when an existing implementation can reasonably be extended or adapted to meet the requirement.

This rule applies to every task, including bug fixes, new features, provider integrations, ingestion, identity resolution, fixture and competition management, external predictions, recommendations, background workers, frontend components, API endpoints, database operations, monitoring, and testing.

#### Required codebase investigation

Before implementation:

1. Read applicable repository and directory-level agent instructions.
2. Understand the requested behavior and affected subsystem.
3. Search across relevant subsystem boundaries for existing and partially overlapping functionality (searching for one matching filename or function is not sufficient).
4. Inspect relevant implementations, their callers, interfaces, and tests.
5. Identify shared utilities, services, components, database structures, workers, scheduled jobs, validation, reconciliation, retry, and error-handling logic.
6. Determine whether existing functionality can be extended without breaking current consumers.
7. Identify competing implementations or inconsistent business rules that the task could consolidate.

#### Implementation decision

Choose the least-complex appropriate approach:

- **Reuse:** Existing functionality already meets the requirement.
- **Extend:** Existing functionality is suitable but needs additional capability.
- **Consolidate:** Multiple implementations perform substantially similar work and should be brought under one authoritative implementation.
- **Extract:** Multiple real consumers would benefit from a shared abstraction.
- **Create new:** No suitable existing implementation can reasonably meet the requirement.

Creating something new is permitted when justified, but explain why reuse or extension was unsuitable. Do not introduce speculative frameworks, unnecessary abstractions, or oversized refactors just to satisfy the reuse-first policy, and do not centralize unrelated logic just to reduce file count.

Do not create duplicate logic simply because an existing implementation is located somewhere unexpected or is not immediately obvious.

#### No competing implementations

Avoid creating:

- duplicate helpers or business rules;
- a second service for an existing domain responsibility;
- competing API endpoints or data-access implementations;
- separate workers performing an existing scheduled operation;
- repeated SQL predicates or ranking logic when a shared implementation is appropriate;
- duplicate frontend components;
- new configuration mechanisms when existing ones can be extended;
- new database structures when existing structures can reasonably meet the requirement.

When multiple implementations already exist, investigate whether they should be consolidated while preserving legitimate provider-specific or domain-specific differences.

#### Preserve domain correctness and cross-system consistency

Reuse must not weaken existing domain rules. Before extending or consolidating functionality, verify:

- correct domain semantics and support for the relevant providers and entity categories;
- appropriate identity and scope rules;
- caller dependencies, backward compatibility, and data integrity;
- absence of unintended side effects, coupling, or performance regressions.

Pay particular attention to MatchForge team, competition, season, fixture, provider-mapping, and external-prediction integrity (for example, extend the authoritative team identity resolver rather than adding another team-name matching system, and extend existing canonical fixture and successor mechanisms rather than adding a competing duplicate-resolution path).

Where functionality is shared across modules or layers:

- establish one authoritative implementation where appropriate and route consumers through it;
- migrate consumers before retiring obsolete implementations;
- maintain consistent interfaces and business rules while preserving legitimate specialized behavior through explicit interfaces or adapters;
- avoid unnecessary coupling to internal implementation details, and ensure shared functionality has clear responsibilities and tests.

#### Required reuse assessment

Every task plan must include a concise **Existing Functionality and Reuse Assessment** (kept proportionate to task size — small bug fixes do not require lengthy architecture investigations):

| Assessment | Required information |
| --- | --- |
| Existing implementation | Relevant files, modules, functions, services, or components discovered. |
| Current responsibility | What the existing implementation already handles. |
| Reuse opportunity | What can be reused, extended, or consolidated. |
| Gaps | What is genuinely missing. |
| Implementation decision | Reuse, extend, consolidate, extract, or create new. |
| Duplication risk | How the proposed change avoids competing implementations. |

### Performance-first engineering

Proactive performance and efficiency engineering is mandatory for every agent and every task — whether it is a bug fix, feature addition, refactor, optimization, integration, migration, or maintenance change. Do not wait for slow queries or production incidents before considering performance.

This standard applies to:

- SQL queries and database operations;
- backend and application logic;
- API integrations and data-fetching operations;
- data processing, transformations, and synchronization;
- frontend logic and rendering;
- background jobs, scheduled tasks, and workers;
- caching, pagination, filtering, and aggregation;
- any other code that affects latency, throughput, or resource consumption.

#### SQL and database optimization

Whenever writing, modifying, extending, or reviewing database-related code:

- Optimize queries from the initial implementation rather than deferring performance to later fixes.
- Understand the actual database engine, schema, relationships, constraints, indexes, data volume, and access patterns before making changes. Do not assume a database engine or apply engine-specific techniques blindly; follow the database technology actually used by the affected subsystem.
- Avoid unnecessary full-table scans, repeated queries, N+1 queries, inefficient joins, redundant subqueries, and unnecessarily expensive aggregations.
- Retrieve only the columns and rows actually required, and use appropriate filtering, pagination, batching, indexing, and query strategies.
- Check whether existing indexes are sufficient before introducing new ones; avoid redundant or overlapping indexes and account for their write and storage costs.
- Inspect query execution plans and actual query behavior where appropriate using `EXPLAIN` (or the database engine's equivalent), and `EXPLAIN ANALYZE` where safe and appropriate.
- Account for transaction boundaries, locking, concurrent writes, connection usage, and database resource consumption.
- Do not mask poor queries with unnecessary caching, denormalization, or infrastructure complexity when a better query or existing capability solves the problem.
- Preserve correctness, consistency, data integrity, reliability, and maintainability above superficial performance gains. Do not introduce unnecessary indexes, caching, abstractions, or refactoring.

#### Evidence for performance claims

Whenever a performance improvement is claimed, support it with evidence appropriate to the change (for example, query plans, query counts, benchmarks, or latency and resource measurements). Do not claim an implementation is optimized based solely on assumptions or code appearance, and do not invent arbitrary performance targets.

### Regression prevention and impact analysis

Adding, changing, optimizing, or removing functionality must not unexpectedly break existing functionality. Every change must account for its effects on the wider application.

#### Protecting existing functionality

Before changing code:

- Identify affected modules, dependencies, callers, consumers, APIs, data flows, and downstream workflows.
- Search for indirect dependencies and interactions with existing features, including features sharing database tables, services, business logic, APIs, or background jobs.
- Understand existing behavior before changing its implementation.
- Preserve existing contracts, data formats, API behavior, and expected outputs unless an intentional, justified change is explicitly required.
- Consider migrations, existing records, historical data, and compatibility with previously stored data.
- Consider concurrent operations, partial failures, retries, timeouts, network outages, and recovery after interruption where relevant.
- Ensure new features coexist safely with existing features and that optimizations preserve existing behavior: a faster implementation that produces incorrect results or breaks another workflow is not acceptable.

#### Proportionate impact analysis before implementation

Before writing code, establish the answers to these questions at a depth proportionate to the task's risk and complexity (do not turn simple changes into oversized architectural exercises):

- What already exists?
- What can be reused?
- What needs to change?
- Which other parts of the application depend on it?
- Could the proposed change duplicate existing logic?
- Could it introduce additional database load, latency, memory usage, or unnecessary work?
- Could it change existing behavior or break another feature?
- What is the simplest efficient implementation that satisfies the requirement?

### Shared MF dev container

MatchForge already has an existing, running shared development container environment referred to as the **MF dev container** (Docker Compose project `mf-dev` in `compose.dev.yaml`, managed by `scripts/dev_services.py` and `scripts/compose-project.sh`, with containers `mf-dev-postgres-1` on `127.0.0.1:15432` and `mf-dev-redis-1` on `127.0.0.1:16380`).

All agents must use this existing MF dev container for their normal development and testing work.

Agents must not independently create, start, or provision another container, Docker environment, database container, PostgreSQL instance, Redis instance, or equivalent development infrastructure just because they are handling a separate task, branch, worktree, or parallel assignment.

Reuse the existing development environment and its available services. The default approach is to share the infrastructure, not create more infrastructure.

#### Mandatory environment discovery at task start

At the start of every task, after reading instructions and before setting up development infrastructure:

1. Locate `compose.dev.yaml`, `README.md#compose-projects`, and `docs/agents/README.md`.
2. Check `make dev-services-status` (and `docker ps --filter "label=com.docker.compose.project=mf-dev"` if needed) to confirm `mf-dev-postgres-1` and `mf-dev-redis-1` are running and healthy.
3. Confirm available shared services (`postgres`, `redis`) and established connection workflows (`<worktree-git-dir>/matchforge-dev.env` loaded by repository Make targets; `TEST_DATABASE_URL` supplied by the integration harness).
4. Confirm how the current task or worktree accesses its isolated development data (`mf_dev_<folder>_<id>` PostgreSQL database and `mf:<id>:` Redis namespace provisioned by `make agent-start` / `make up`).

Never guess container names, connection details, database names, or ownership, and never create replacement infrastructure merely because connection instructions were not immediately found.

#### Prohibited container practices

For ordinary development work, do not:

- create a new Docker container for an individual agent;
- create a separate PostgreSQL or Redis container for an individual task;
- start another Docker Compose stack that duplicates `mf-dev` services;
- provision a separate VM or equivalent development environment when `mf-dev` can serve the task;
- recreate `mf-dev` because an agent prefers a clean environment;
- duplicate existing development infrastructure for separate branches, worktrees, or parallel agents.

#### Database and development data operations

Agents share the `mf-dev` infrastructure, not necessarily the same mutable dataset. Follow MatchForge's worktree isolation conventions (`mf_dev_<folder>_<id>` database with a non-superuser role, `mf:<id>:` Redis ACL namespace, and disposable integration databases managed by `scripts/integration.sh` and `scripts/storage-integration.sh`):

- Permitted on `mf-dev` using task/worktree isolation: task-specific databases/schemas, task-owned table DDL, `make migrate` against isolated dev databases, seeding/resetting task-specific data (`make dev-reset`), running integration tests, development queries/troubleshooting, and cleaning up task-owned resources (`make clean`).
- Before any destructive operation: (1) identify the exact database, schema, table, or resource; (2) establish that it belongs exclusively to the current task or worktree; (3) check whether another agent, worktree, or ongoing test may be using it; (4) confirm the operation cannot damage shared development data or another task's work; and (5) restrict destructive cleanup to verified task-owned resources.
- Never assume a development database, table, volume, or service is disposable; never drop or reset shared databases, shared schemas, shared tables, container volumes, or resources owned by another agent without explicit authorization; and never run destructive migrations against the operating/production stack (`football-forecasting`) for ordinary development verification.

#### Shared container lifecycle and concurrency

Because `mf-dev` is shared infrastructure:

- do not stop, delete, recreate, or restart `mf-dev` containers for an individual task (`make down` in a worktree leaves `mf-dev` running);
- do not remove `mf-dev` volumes (`postgres-data`, `redis-data`) to obtain a clean environment;
- do not change global service configuration in a way that breaks other agents;
- do not interrupt another agent's running tests or database operations, and do not assume exclusive access to shared services;
- avoid conflicting migrations, test resets, and destructive database operations against resources used by other tasks;
- use task/worktree-specific resource names and coordinate operations that require shared service configuration changes;
- on locks, unavailable resources, or connection failures, diagnose the issue and use safe retries or isolation — never create another container.

#### Unavailable or unhealthy MF dev container

If `mf-dev` is stopped, unreachable, or unhealthy:

1. Diagnose why it is unavailable.
2. Inspect actual status, logs (`make dev-services-status`, `docker ps`, `docker logs`), and documented recovery procedures (`compose.dev.yaml`, `README.md#compose-projects`).
3. Determine whether the existing containers can be safely recovered.
4. Avoid deleting or recreating them.
5. Do not create a replacement container or duplicate services to bypass the problem.

If recovery requires an operation that could disrupt other agents or damage persistent data, stop before that operation and report the issue. Only provision replacement infrastructure when the existing environment is demonstrably unusable and the user has explicitly authorized that exception.

#### Environment reporting

Every task report involving development or testing must briefly identify:

| Item | Required reporting |
| --- | --- |
| Development environment | Whether the existing `mf-dev` container environment was used. |
| Container status | Whether `mf-dev-postgres-1` and `mf-dev-redis-1` were running and healthy when checked. |
| Shared services | Which existing development services were reused (`postgres`, `redis`). |
| Database isolation | Which established task/worktree isolation method was used. |
| New containers | Confirm that no additional container or duplicate development service was created. |
| Cleanup | Identify any task-owned resources removed or retained. |

For documentation-only tasks that do not require the development environment, do not start containers unnecessarily.

### Preserve user work

Never:

- reset or discard uncommitted user changes;
- overwrite unrelated files;
- reformat unrelated code;
- stash changes without authorization;
- include unrelated work in a commit;
- amend or rewrite commits unless explicitly requested.

Register every task first (`make agent-start`, [Concurrent agents](docs/git-delivery.md#concurrent-agents)). Start every new task in its own Git worktree, created detached from the latest base for its delivery mode (`origin/main` as primary, the integration branch otherwise) under `.local/worktrees/<task>` (or `.claude/worktrees/<task>`), and keep each task on its own branch. Never edit, switch branches or commit in the primary checkout. See [docs/git-delivery.md](docs/git-delivery.md#one-worktree-per-task).

### Clean up temporary dumps and backups

When a task creates a temporary dump or backup, set up automatic cleanup before
creating it. Delete the task's copy as soon as it is no longer needed for the
operation, verification, or rollback. Handle failed runs too: remove partial or
unused copies, and keep any copy still needed for recovery until that need ends.
Verify cleanup and report any copy that could not be removed.

Put a dump or backup made in the primary checkout in `.local/tmp/pr-<number>-<purpose>/`
or `.local/tmp/<branch with / replaced by ->/`. Storage lifecycle removes those
directories, and the PR's worktree with everything Git ignores in it, after the
PR deploys.

Apply cleanup only to temporary files created by the task. Backups kept under a
retention policy, protected recovery copies, and evidence follow their existing
rules. See [storage lifecycle management](docs/operations/storage-lifecycle.md).

### Keep scope narrow

Do not add speculative:

- abstractions;
- helpers;
- interfaces;
- flags;
- configuration;
- schema fields;
- dependencies;
- fallback paths;
- future-phase scaffolding;
- duplicate implementations.

Every new production symbol must have a current consumer or an explicit contract reason.

Remove task-introduced dead, obsolete, duplicate, debug, placeholder, or commented-out code before commit.

Do not delete unrelated pre-existing code merely because it appears unused.

### Protect quality gates

Never weaken or disable:

- tests;
- assertions;
- validation;
- linting;
- typing;
- static analysis;
- complexity checks;
- migration checks;
- leakage checks;
- reproducibility checks;
- phase gates;
- frozen evaluation criteria.

Do not hide unfinished work behind TODOs, placeholders, skipped checks, suppressed errors, fake implementations, or silent fallbacks.

Correctness and evidence take priority over speed.

---

## 3. Writing and Naming

Write like an experienced engineer communicating with another engineer.

Prefer simple, concrete language over academic, legalistic, consultancy-style, or AI-generated specification prose.

Do not invent abstract terminology such as:

```text
X surface
X substrate
X authority
X evidence layer
X semantic layer
X decision topology
```

unless the repository already defines that exact term and using it is necessary.

Do not invent a new `SomethingV1` contract merely because a concept appears in a ticket. Create a named contract only when it needs a stable machine-readable or code-level interface.

Use repository-defined technical names exactly when they already exist.

Before finalizing prose, ask:

> Would a senior engineer naturally say this during a code review?

If a shorter normal word preserves the technical meaning, use it.

For detailed writing rules and examples, read `docs/writing-style.md` when producing substantial plans, research, ADRs, PR descriptions, or durable documentation.

---

## 4. Language and Ownership

MatchForge has deliberate language boundaries:

```text
Python  = football data and modelling
Rust    = deterministic high-volume simulation
Go      = serving and operations
SQL     = database schema and persistence
Schemas = cross-language contracts
```

### Python

Python owns:

- provider adapters;
- ingestion and normalization;
- point-in-time reconstruction;
- football features;
- model fitting;
- forecasting;
- calibration;
- walk-forward evaluation;
- analytical reports;
- model artifact creation.

Do not move football modelling into Go or Rust for symmetry.

### Rust

Rust owns:

- pure deterministic simulation;
- Monte Carlo execution;
- simulation-specific numerical performance.

Rust must not own provider ingestion, database access, historical reconstruction, model training, or HTTP serving.

Do not expand the Rust workspace before simulation is authorized.

### Go

Go owns:

- HTTP serving;
- request validation;
- authentication and authorization;
- rate limiting;
- cache coordination;
- job submission;
- health and readiness;
- observability;
- retrieval of generated forecasts.

Go must not reimplement football models.

Do not add prediction endpoints before forecasting contracts are stable.

### SQL

SQL migrations are the sole schema authority.

Use the repository's approved migration mechanism. Do not introduce a competing ORM migration system.

Migration release safety is mandatory for every change that adds or changes a migration or any `.sql` file, whether or not GitHub Actions runs:

1. Create migrations with `make migration-new NAME=<name>`. Its declaration is `UNCLASSIFIED` and fails until you replace it.
2. Classify by what the SQL does, not by whether it adds a table or column. A CHECK, NOT NULL, FOREIGN KEY or UNIQUE constraint, a unique index on an existing table, a trigger, function or default, or anything else that restricts or changes writes is at least `BEHAVIOR_CHANGE`. Updates, inserts, deletes and backfills are at least `DATA_MUTATION`. Set `previous_build_compatible` to `true` only after checking the running build's writes against the new schema, and give a concrete `reason`.
3. A `BEHAVIOR_CHANGE` migration needs `tests/integration/test_migration_<version>.py`, registered once as `storage` or `critical` in `scripts/storage-integration-tests.txt`, proving the previous build's writes and the new constraints or triggers on a disposable database.
4. After committing and integrating `origin/main`, and before opening or updating the PR, run `make migration-safety-check` and fix every failure. Record its base and head SHAs, its result and the behavior-change test in the PR's Verification Performed section.

Never edit an applied migration, weaken `scripts/release_risk.py` or `scripts/release_sql.py`, or declare a lower effect to make the check pass. Details: [backend engineering, section 4](docs/backend-engineering.md#4-data-identity-and-persistence).

For detailed boundaries and storage ownership, read `docs/architecture.md`.

### Database ownership-matrix registration

Whenever an agent creates a new `football` database table through a SQL migration, it MUST add the corresponding entry to `config/v3-ownership-matrix.json` in the same PR and changeset. A migration that creates a table without its ownership-matrix entry is incomplete and must not be considered ready for review, merge, or deployment. Never leave ownership registration for a later PR, deployment follow-up, or another agent, and never create a competing ownership registry, metrics JSON file, or manifest.

#### Required ownership fields

Every new migrated table must have an entry under `tables` in `config/v3-ownership-matrix.json` declaring at minimum `domain`, `kind`, and `writer`. Use existing values from `config/v3-ownership-matrix.json` (never invent new domains, kinds, or writers to make a check pass), and determine the authoritative writer from actual application writes, migrations, routines, triggers, and ownership contracts:

- **Runtime-owned tables:** use the appropriate existing runtime writer (`matchforge_api` or `matchforge_worker`).
- **Routine-owned tables:** use `writer: "routine"` (with `direct_writes: false` where required for definer-routine tables written only through owner-defined routines or triggers).
- **Separately authorized owner-written tables:** use `matchforge_owner` only when the table genuinely belongs to a separately authorized owner action under existing governance rules.
- **Legacy transitions:** use `legacy_writers` and `legacy_removal_phase` only where a documented transition requires them (`writer` must not appear in `legacy_writers`).

#### Object ownership vs logical writer ownership

Do not confuse PostgreSQL object ownership with logical writer ownership, and do not invent a new per-table PostgreSQL ownership model:

- **PostgreSQL object ownership** is governed by the non-login `matchforge_owner` role (migrations run via `matchforge_migrate`; see `docs/adr/0006-v3-ownership-and-roles.md`).
- **Ownership-matrix `writer`** identifies which authorized runtime or routine is allowed to write to the table.

#### Required migration and ownership workflow

For every task creating, renaming, removing, replacing, or materially changing the writer of a migrated table:

1. Check whether the table already exists or whether an existing table can be extended.
2. Create the migration using `make migration-new NAME=<name>`.
3. Determine the table's `domain`, `kind`, and authoritative `writer`.
4. Add or update its entry in `config/v3-ownership-matrix.json` in the same changeset (and update or remove stale entries on table renames, removals, replacements, or writer changes).
5. Verify application writers and routines against the declared `writer` and any approved `legacy_writers`.
6. Run `tests/test_v3_ownership_matrix.py`.
7. Run `make migration-safety-check` and applicable focused verification checks.
8. Review the complete diff to confirm the migration and ownership declaration travel together.

#### Mandatory ownership invariant test

Run `tests/test_v3_ownership_matrix.py` whenever you add, rename, remove, or materially change a migrated table or its writer. It verifies that every migrated table has a matrix entry, the declared and migration-discovered table sets match, entries use valid `domain` and `writer` declarations, detected Go, Python, and SQL runtime writers match declared writers or approved `legacy_writers`, routine-only tables obey `direct_writes: false`, and undeclared migration tables are caught. Never weaken or bypass this test; if the scanner misses a legitimate migration or write pattern, fix the detection gap rather than leaving registration incomplete.

#### Preventing ownership-related deployment blocks

Ownership-matrix completeness is part of the definition of done for every schema change. A successful migration does not prove ownership configuration is complete: `scripts/release_agent.py` checks database objects and permissions against `config/v3-ownership-matrix.json`, so an undeclared table can block deployment even after the migration has been applied. Do not claim release readiness while ownership-matrix checks fail or a newly migrated table remains undeclared.

#### Required database ownership checklist

For schema-changing task plans (and only for tasks that modify database tables), include this concise checklist:

| Check | Required result |
| --- | --- |
| Migration | Correct migration exists and follows established rules. |
| Matrix registration | Every new migrated table has an entry in `config/v3-ownership-matrix.json`. |
| Domain | Valid and appropriate domain. |
| Kind | Classification follows existing conventions. |
| Writer | Matches actual authoritative write paths. |
| Legacy writers | Justified and have an appropriate removal phase. |
| Ownership invariants | `tests/test_v3_ownership_matrix.py` passes. |
| Migration safety | Applicable migration and compatibility checks pass. |
| Release readiness | No ownership declaration or grant-related blocker remains. |

---

## 5. Phase and Authorization Discipline

MatchForge is phase-gated.

Before implementation, identify:

- current phase;
- requested phase;
- prerequisites;
- unresolved decisions;
- gate status;
- authorized scope;
- active Wayfinder map and ticket, if applicable.

Implementation completion is not phase completion.

A phase is complete only when its required evidence passes, such as:

- acceptance tests;
- leakage checks;
- walk-forward evaluation;
- calibration analysis;
- reproducibility checks;
- artifact validation;
- model-quality gates;
- operator workflow checks.

When a phase gate completes:

1. Produce the required evidence.
2. Record `PASS`, `PASS_WITH_WARNINGS`, or `FAIL`.
3. If a standing owner authorization covers the programme (the V3 programme, #575, has one), continue with the next eligible phase in its frozen dependency graph. Otherwise stop and return control to the repository owner before later-phase work begins.

### Autonomous execution

Under a standing programme authorization, routine execution decisions belong to the agent: which eligible phase to start, running independent phases in parallel, architecture and implementation choices inside the approved contracts, testing, merging a validated PR, deployment and verification. Make them from the programme, the dependency graph, the evidence and engineering judgment. Do not ask the owner whether to start the next phase, merge, deploy or continue, and do not end a report with such a question.

Ask the owner only when:

- an essential business or product requirement is genuinely ambiguous and existing instructions do not resolve it;
- a step needs separate scientific authorization under the approved governance contract (protected holdout or outcome access, champion promotion);
- irreplaceable production data is at a material risk that cannot be safely mitigated;
- a blocker needs physical intervention, credentials or permissions only the owner holds;
- owner requirements conflict and section 1 does not reconcile them.

Engineering, migration, database-protection and scientific safeguards still apply in full. A blocked phase does not stop other eligible work.

Do not tune thresholds after observing authoritative results.

Do not reopen, reclaim, or mutate tickets from terminal, failed, abandoned, or superseded Wayfinder routes unless a new explicit owner decision authorizes revisiting that work.

Historical tickets may be read as evidence only. Newly authorized work should normally use new tickets in the current route.

---

## 6. Data, Identity, and Time

### Storage ownership

Use the established storage layer for each type of data:

- Raw provider bytes: immutable files or object storage.
- PostgreSQL: structured relational state and registrations.
- Parquet: high-volume analytical data.
- Object storage: immutable model artifacts.
- Redis: cache and ephemeral job state only.

Do not duplicate authoritative data without an explicit reason.

### Identity

Never use mutable names as authoritative identity.

Use stable MatchForge IDs for matches, teams, players, competitions, and seasons.

Provider IDs and names are source details and mapping inputs. They are not MatchForge model keys.

Cross-provider data must not be merged by name similarity alone. Identity mapping must be explicit, deterministic, and traceable.

### Point-in-time integrity

Historical forecasts may use only information legitimately available before the prediction time.

Keep these concepts separate:

```text
football_cutoff
knowledge_cutoff
knowledge_mode
```

Do not replace them with an ambiguous `as_of` field.

Historical queries must not rely on current-state shortcuts such as:

```sql
WHERE known_to IS NULL
```

by themselves, or on "latest" records without an explicit historical contract.

Use separate contracts for:

- historical training labels;
- pre-match forecast context;
- post-prediction outcomes.

The target match's outcomes and post-match statistics must be structurally absent from forecast inputs.

### Same-kickoff matches

When matches could not observe each other's outcomes:

1. Build all forecasts for the time batch.
2. Persist/freeze all forecasts.
3. Reveal outcomes.
4. Update sequential state.

When ordering is uncertain, exclude the observation conservatively.

Any confirmed future-data, target-outcome, or same-batch leakage is blocking regardless of predictive performance.

For detailed temporal/evaluation rules, read `docs/backtesting.md`.

---

## 7. Provider Neutrality

Models consume provider-neutral MatchForge contracts.

Acquisition follows the provider-wide standing research decision and access
register in `docs/source-acquisition.md`. Keep provider-specific restrictions,
credentials and entitlements distinct from project-owner authorization. Ordinary
research acquisition within that decision requires no additional owner
approval. Use actual resource capabilities, preserve quotas and access controls,
and evaluate identity, score basis and model eligibility separately. Operating
deployment and consequential database changes keep their existing approvals.
All new provider integrations and significant provider remediations or
expansions must also follow `docs/source-acquisition.md#hybrid-provider-acquisition-standard`:
evaluate all viable pathways, adopt hybrid acquisition where beneficial, justify
any single-path choice, and never treat multiple pathways from one provider as
independent corroboration.

Provider adapters may differ in coverage, granularity, terminology, event detail, and update timing.

Do not force providers into a shape they cannot support.

Preserve:

- provider identity;
- provider IDs;
- source snapshots/resources;
- original values;
- mapping decisions;
- quality findings.

Unknown provider values must be surfaced or quarantined according to the quality policy. Do not silently coerce them.

---

## 8. Model Boundaries

Models consume eligible MatchForge inputs. They do not decide which historical facts they are allowed to observe.

Preferred flow:

```text
point-in-time dataset provider
        ↓
eligible MatchForge history
        ↓
model
        ↓
forecast
```

Do not let models query providers or databases for their own history.

Centralize temporal eligibility rather than duplicating it in Elo, Dixon-Coles, corner models, calibrators, or evaluators.

Simple approved baselines remain the benchmark. Complexity must earn its place through compatible leakage-safe out-of-sample evidence.

Related goal probabilities must derive from one coherent joint score distribution.

Reject materially invalid probabilities. Do not silently clip or renormalize invalid distributions unless the approved mathematical contract explicitly defines that behavior.

Bookmaker data remains outside baseline model features unless explicitly authorized.

For detailed artifact, model, evaluation, calibration, and promotion rules, read `docs/model-governance.md`.

---

## 9. Artifacts and Reproducibility

Published fitted artifacts are immutable.

Keep these concepts separate:

```text
fit run
model artifact
human version label
promotion event
forecast
```

Every authoritative artifact must record or resolve the applicable:

- model family;
- algorithm version;
- artifact schema version;
- serializer version;
- configuration;
- training dataset version;
- feature versions;
- football cutoff;
- knowledge cutoff;
- knowledge mode;
- code Git SHA;
- dependency lock hash;
- file checksum;
- logical model-state checksum;
- compatibility declaration.

Prefer transparent portable formats such as JSON or Parquet.

Do not use pickle, joblib, or cloudpickle as the canonical production artifact format.

Corrections create new artifacts. Published bytes, manifests, lineage, and configuration must not change.

A deterministic specification must reproduce the same logical result within the documented numerical tolerance.

Do not claim reproducibility merely because the command can be rerun. Verify the result.

---

## 10. Testing and Complexity

Use red-green-refactor for behavior changes where practical:

1. Write a focused failing test, or extend an existing one.
2. Implement the smallest complete change.
3. Refactor without changing behavior.
4. Add only the boundary, regression, integration or failure coverage the change's risk requires.

### Test governance

The goal is the most meaningful defect detection from the smallest sufficient suite. Test count and coverage percentage are not achievements.

1. Every test protects a behavioral contract, invariant, regression or credible failure mode.
2. Look for existing coverage first. Extend or reuse a suitable test, fixture or helper before adding one.
3. Add the minimum coverage proportional to the change's risk ([risk table](docs/testing.md#risk-based-verification)). Do not test every function, branch or speculative scenario by default.
4. Assert observable behavior, not implementation details. Do not test standard-library behavior, trivial accessors, mock call sequences without contractual meaning, or the same fact twice.
5. Create a test file only when no existing file fits. Cover a behavior at a second layer only when that layer catches a different material failure.
6. Remove or consolidate tests a later change made redundant, in the same PR.
7. Never delete a failing test, weaken an assertion, add a skip, or change discovery or coverage settings to get past verification.

A PR that adds a test file, removes tests or adds a skip explains it in the PR's Test Footprint section; `make test-footprint` reports the change and delivery checks it ([docs/testing.md](docs/testing.md#test-footprint)).

### Regression and performance verification

Verify both the new requirement and existing behavior, escalating verification in proportion to risk rather than requiring full-suite runs for every minor change:

- Run focused tests covering the changed functionality and regression tests for important existing consumers and dependent workflows.
- Verify affected SQL queries and database behavior where applicable.
- Check relevant edge cases, including empty data, large datasets, duplicate records, and unexpected inputs.
- Check failure and recovery paths where the change affects state, persistence, synchronization, or background processing.
- Provide evidence appropriate to the change for any claimed performance improvement.
- Review the final diff for unnecessary duplication, complexity, resource consumption, and unrelated changes.

Use the repository's configured cyclomatic complexity threshold.

If no threshold exists, target cyclomatic complexity of 10 or less for new or materially changed executable units.

Do not disable checks, hide branches in meaningless helpers, or split code mechanically to game complexity metrics.

Decision-heavy code requires branch-oriented tests.

Read `docs/testing.md` for the detailed test matrix, artifact tests, leakage tests, migration tests, concurrency tests, and final verification expectations.

---

## 11. Documentation

Documentation is required for durable changes to:

- architecture;
- public or cross-module contracts;
- data rules;
- storage ownership;
- time/eligibility rules;
- security boundaries;
- provider mapping policy;
- model or evaluation governance;
- operational procedures.

Prefer existing documents. Make the smallest targeted edit that keeps the document accurate; avoid rewriting whole files, duplicating context, or generating extra documents and evidence unless required.

Do not create documentation for ordinary bug fixes, routine refactors, tests, or normal ticket completion.

Prefer executable and machine-readable sources of truth:

```text
schemas/contracts
        ↓
code
        ↓
tests
        ↓
machine-readable evidence
        ↓
human-readable documentation
```

Maintain current project state in the repository's tracked project-status authority, currently `docs/project-status.json` where that contract remains applicable.

Do not scan all historical evidence by default.

### Documentation lifecycle

Follow the lifecycle in `docs/README.md#documentation-lifecycle`. In short:

- **Before starting:** find the canonical document for the area in `docs/README.md` and plan to update it. Do not start a new plan, checklist or report beside it.
- **While working:** keep scratch notes, agent output, generated reports and JSON results in `.local/tmp/` (git-ignored). Record progress in the PR description, not in new tracked files.
- **When a feature is finished:** confirm it is merged, tested and, where applicable, deployed. Move its lasting facts into the canonical document as a short section, delete its temporary plans, checklists and reports, fix the links, and list what was retired in the PR's Documentation section.
- **Never retire** evidence, decision events, source archives, files cited by `docs/project-status.json` or by a current evidence record, contracts, schemas, migrations or fixtures without an owner decision.
- Run `make docs-check` before every commit that adds, moves or deletes documentation.

A task that leaves temporary documentation behind is not delivered.

---

## 12. Git and Delivery

Complete the self-review in the [Git delivery guide](docs/git-delivery.md#mandatory-pre-pr-self-review)
before opening a ready PR. Check the actual code, generated reports, test
evidence, operational requirements and actionable follow-ups. Fix blocking
defects first. After committing, fetch and integrate the latest `origin/main`
once in the task worktree, rerun affected checks, and persist the final
assessment for the exact integrated head. Publish it after opening the PR.
The coding agent merges its own validated PR ([Merging](docs/git-delivery.md#merging)).

### Pull request delivery

This is the one current delivery policy (owner decisions in Issues
[#446](https://github.com/sir-radar/match-forge/issues/446) and
[#448](https://github.com/sir-radar/match-forge/issues/448), enforced by
[#463](https://github.com/sir-radar/match-forge/issues/463), and the standing
[agent merge directive](docs/evidence/owner-decision-agent-merge-2026-11-28.json)
of 28 November 2026): implement → validate → merge → deploy → verify → continue.

Concurrent agents (owner authorization
`AUTHORIZE_PERMANENT_CONCURRENT_AGENT_DELIVERY_V1`,
[Concurrent agents](docs/git-delivery.md#concurrent-agents)): before
implementing, every agent checks `make agent-status` and registers with
`make agent-start`. Scope decides the mode: every single-PR or unknown-scope
task (`SCOPE=single` or omitted) is `PRIMARY` and follows the steps below with
one PR into `main`, whatever else is running. Exclusive ownership applies only to
multi-PR programmes (`SCOPE=multi`, or a second PR): one is the primary
programme; a competing programme works in `INTEGRATION` mode with child PRs into
its integration branch, merged by the agent, and a draft mother PR that merges
into `main` only after the owner adds the `integration-authorized` label. A
`PENDING` task (GitHub could not confirm ownership) works locally and delivers
nothing until a later agent command confirms its mode.

1. The coding agent implements the change, runs the relevant local tests,
   reports their real results and opens a PR. Its body says `Closes #N` for each
   Issue the PR completes and `Refs #N` for partial or evidence-gated work
   ([Issue closure](docs/git-delivery.md#issue-closure)).
2. When the PR's exact head is integrated with the latest `main` and its
   checks pass (or every failure is shown to be pre-existing and unrelated),
   the coding agent merges it with `make agent-merge PR=<n>` (which checks the
   delivery mode and runs `gh pr merge --merge`), without asking. A change the
   CI classifier can narrow may instead merge with
   `make agent-merge-targeted PR=<n>` on `make local-ci-targeted` evidence,
   which records that full CI was not run
   ([pathways](docs/git-delivery.md#full-ci-and-targeted-ci-pathways)). It
   never uses `--admin`, bypasses branch protection or merges a PR with a
   failing required check, a conflict or a newly introduced regression. The
   owner may still merge with GitHub's **Merge pull request** button.
3. The launchd release agent detects the merged commit and deploys it after its
   technical checks: source and SHA identity, migration classification, backup,
   database protection, API and web health, and rollback. The agent then verifies
   the deployed SHA and health (`/version`, `/readyz`, the release ledger) before
   continuing; a `BLOCKED` release is an engineering blocker to fix.

Merge authority does not extend to scientific access (holdouts, protected
outcomes), protected operating actions or model promotion; those keep their
separate formal authorizations.

Never ask the owner or an agent to run `make owner-approve`,
`make pr-review-refresh`, `make owner-merge` or `make ci-window`, to use
Admin → Approvals, or to provide a passkey, SSH signature or review packet.
Those steps are retired; the Make targets now only print this policy. Do not add
a replacement approval step, controller or manual merge gate.
Historical issues, evidence and older comments that ask for them are records,
not instructions.

Verification is focused (owner directive of 6 December 2026). Before opening a
PR run the unit and integration tests the change affects (`make local-ci` with
no arguments, which integrates `origin/main` and renumbers out-of-order
migrations first; `python3 scripts/ci_selection.py <base> pr --explain` lists
them), not full integration shards or `make local-ci-full`. `make local-ci`
runs concurrently across independent worktrees, omits unaffected subsystems
and environment setups, and reuses compatible signed evidence per job. When
`main` moves, rerun `make local-ci` rather than restarting from scratch: it
reuses unchanged signed results, resumes interrupted runs and verifies only the
new delta ([PR-delta verification](docs/ci.md#pr-delta-verification)). Signed local CI runs exactly that plan, including
compilation, `release-safety` and migration checks, and its success satisfies
the merge requirement for standalone, child and mother PRs alike. Go,
migrations, storage, scripts, contracts and release paths select their affected
tests per shard; a shard runs in full only where the impact cannot be
determined, and the plan names each such reason before jobs start. Never narrow
them by hand, never report an unexecuted test as passed, and keep writing regression
tests. The comprehensive regression (`make local-ci-full` / nightly) runs overnight
or on explicit owner request, isolated at low heavy-job priority so routine
development proceeds ([Focused integration verification](docs/ci.md#focused-integration-verification)).
When `make agent-status` or the session start reports `NIGHTLY REGRESSION`,
investigate and fix it before other work, in its own PR.

Technical checks still apply. If a PR adds or changes a migration or `.sql`
file, run `make migration-safety-check` before opening it. That command
classifies the SQL; it is not an approval. A failed release safety check or a
merge conflict needs an engineering fix, never an approval step.
`tests/test_delivery_policy.py` fails if an active instruction for a retired
step returns.

Use targeted reads and focused checks. Reserve roughly 15–20% of available
context for verification, final review and delivery where practical. Reuse
unchanged findings after integration. Keep per-PR evidence outside tracked
files. GitHub Issues hold actionable follow-ups.

Use a dedicated task branch unless the user explicitly requests another delivery mode.

If already in the task's worktree on the correct task branch, continue there.

Otherwise create a new detached worktree from the task's base (`make agent-base`), then create a task branch in it using the repository convention before the first commit.

Do not mix unrelated concerns.

For changes limited to prose documentation (`*.md`, `*.mdx`, or `*.rst`), skip `make check`, integration, build, lint, type, static-analysis, and code-test commands. Review the changed text and run `git diff --check`; run a documentation-specific validator only when the changed document has one. Treat machine-readable contracts and project-status files as code-related for verification. If any code-related file changes, run the applicable checks below.

Before every commit:

1. Review repository status, the complete task diff, and the staged diff.
2. Confirm every staged file belongs to the task.
3. Check new symbols for current consumers or explicit contract reasons.
4. Search for duplicate or superseded implementations.
5. Remove task-introduced dead or obsolete code.
6. Run configured lint, type, static-analysis, and unused-code checks when code-related files changed.
7. Run `git diff --check`.
8. Run focused tests and relevant quality gates when applicable to the changed files.
9. Check for secrets, local files, generated junk, and debug artifacts.
10. Confirm the diff is the smallest complete implementation.

Do not use `--no-verify` without authorization.

Follow repository policy and the user's requested delivery mode.

If the task's delivery mode requires a PR, implementation is not fully delivered until the verified task changes are committed, pushed, and represented by a reviewable PR.

Never claim a command ran unless it actually ran.

For the complete branch, commit, push, PR, blocker, and handoff procedure, read `docs/git-delivery.md`.

For PR structure, read `docs/pr-template.md`.

### Release-operation declarations

Every normal PR must add one uniquely named post-deployment operation declaration at `infrastructure/release/operations/<id>.json` in the same PR and changeset, even when the change requires no post-deployment work. Never open or submit a PR without it, and do not wait for CI, the release agent, or a deployment blocker to report that it is missing.

This requirement applies to every PR type: application features, bug fixes, refactorings, database and migration PRs, provider integrations, frontend PRs, configuration changes, test-only PRs, documentation-only PRs, and infrastructure/operational PRs.

#### Filename and `NONE` vs `REQUIRED` declarations

- **Unique filename:** There is no fixed `operation.json` and no generic declaration generator. The filename stem must match `^[a-z][a-z0-9-]{0,79}$`. Inspect `infrastructure/release/operations/` before choosing a name, and never overwrite or reuse an existing filename.
- **`NONE` declaration:** When investigation establishes that no historical backfill, reconciliation, recovery, data correction, or independent verification is required, use this exact JSON object (never invent alternative no-op formats or use `NONE` to skip evaluating operational impact):

```json
{
  "version": 1,
  "classification": "NONE",
  "operations": []
}
```

- **`REQUIRED` declaration:** When post-deployment work is needed, use top-level `classification: "REQUIRED"` with 1–20 valid entries in `operations` conforming to `infrastructure/release/post-deployment-manifest.schema.json`. Each operation must include `id`, `handler` (`handler-name@version`), `classification` (`AUTOMATIC`, `APPROVAL_REQUIRED`, or `MANUAL`), `lifecycle` (`PERMANENT` or `TEMPORARY`), `resources` (`{"read": [...], "write": [...]}`), `purpose`, `environment: "operating"`, `database: "football"`, `migrations` (12–14 digit migration versions), `depends_on`, and optional `completion_condition` and `issues` (1–5 positive integers). Reference only handlers already registered and deployed in `scripts/release_operations.py` and documented. Never invent handler names or versions; if required work has no registered handler, report the missing capability rather than marking the rollout `NONE` or submitting an invalid `REQUIRED` declaration.

#### Mandatory operational standards for post-deployment operations

Every agent creating or modifying a MatchForge post-deployment operation (handler, worker step, CLI runner, or declaration) must satisfy all 12 rules below; a new operation is not complete until every rule is met and verified:

1. **Explicit lifecycle classification:** Declare `lifecycle` as `"PERMANENT"` (standing/recurring maintenance capability; red badge in UI) or `"TEMPORARY"` (bounded campaign that completes and retires; green badge in UI). Never infer lifecycle from names or omit it.
2. **Resource read/write claims:** Declare exact `resources` (`read_resources` and `write_resources` on the `Handler` and `resources: {"read": [...], "write": [...]}` in new `REQUIRED` declarations). Shared reads run concurrently; conflicting writes wait; unknown/unverified paths default to `database_conservative_all`.
3. **Shared conflict-aware scheduler:** Route execution through `scripts/release_operation_scheduler.py` (`OperationScheduler` backed by `football.release_operation_resource_claims`). Never bypass the scheduler or introduce a second scheduler, queue, or global one-operation-at-a-time lock.
4. **Measurable progress stages:** Declare ordered `progress_stages` on the `Handler` and emit stage transitions via `scripts/release_operation_progress.py` (`ProgressTracker.start_stage` / `complete_stage`).
5. **Real counters:** Report `completed_units`, `successful_units`, `failed_units`, `skipped_units` (with explicit `skipped_reasons`), and `remaining_units` per stage and overall. Never count failed attempts as successful completions.
6. **Genuine percentages / honest indeterminate:** Compute `progress_percent` only from verified denominators (`completed_units / total_units * 100`, reaching `100.0` only after final verification succeeds). When total workload is unknown, leave `progress_percent` as `null` (`None`) and provide `indeterminate_reason`.
7. **Current activity and transitions:** Report human-readable `current_activity` and `next_stage`, and record meaningful events in `recent_events` without generic `"Processing data"` placeholders.
8. **Durable persistence:** Persist progress at meaningful batch boundaries and stage transitions via `ProgressTracker` / `Worker.save` so progress survives worker restarts, container restarts, pauses, and retries without double-counting or degrading database load.
9. **Operational UI and CLI visibility:** Expose lifecycle, progress, stage breakdown, waiting/blocking reasons, and stall status through the existing Admin API (`go/api/internal/app/admin_release_operations.go`), Admin UI (`web/components/release-admin.tsx`), and CLI (`scripts/operating_services.py`)—never build duplicate dashboards.
10. **Explicit completion conditions:** Declare `completion_condition` and verify all declared work before calling `complete()` (`TEMPORARY` operations reach `100.0%` `COMPLETED`; `PERMANENT` operations record per-cycle completion via `record_cycle_complete` and remain registered).
11. **Failure, pause, crash, and recovery:** Support safe interruption, lease expiry recovery, checkpoint-preserving failure recording, and safe resource reacquisition on retry/resume.
12. **Required tests:** Add concurrency/scheduling tests (conflicting wait + auto-resume, independent concurrency, crash/stale-lease recovery), progress tests (stage transitions, genuine denominators, restart/retry preservation), and lifecycle classification tests.

#### Multi-PR, mother-PR, and sync-PR workflows

- **Ordinary single-PR task:** add one unique declaration for that PR.
- **Mother PR or sync PR:** carry one declaration for each merged child change in the final PR tree, preserving each child declaration and its relationship to the change it describes. Never replace multiple child declarations with one generic `NONE` declaration, and never omit a declaration because a child PR targeted an integration branch rather than `main`.

#### Immutability after merge

Once a declaration has been merged, never modify it, remove it, reuse its filename for another PR, silently change its operation or classification, or rewrite historical declarations to accommodate new handler logic. Exceptional corrections or exemptions may use `infrastructure/release/undeclared-merges.json` or `infrastructure/release/adopted-operations.json` only where the documented conditions apply and required owner approval is obtained.

#### Mandatory declaration validation before opening a PR

Validate the declaration against the exact full committed base and head SHAs (never guessed branch names or stale revisions):

```bash
python3 -m scripts.release_operations <base> <head>
```

Before opening a PR, verify that:

1. At least one new declaration exists in the PR diff under `infrastructure/release/operations/`.
2. The filename is unique and valid, and the JSON is valid and conforms to `infrastructure/release/post-deployment-manifest.schema.json`.
3. Operation handlers and versions are registered, migration versions and dependencies are accurate, and classification matches the actual required follow-up work.
4. `python3 -m scripts.release_operations <base> <head>` and `make local-ci` release checks pass on the exact committed PR head.

A PR is not ready merely because application tests pass; its release declaration must also be valid.

#### Required pre-PR release assessment

Every task plan that may produce a PR must include a concise **Post-Deployment Operations Assessment** (for a simple change with no follow-up, a brief statement that `NONE` is appropriate suffices):

| Assessment | Required information |
| --- | --- |
| Historical follow-up | Does the change require backfill, reconciliation, recovery, or independent verification? |
| Classification | `NONE` or `REQUIRED`, with the reason. |
| Handler | Exact registered handler and version, where required. |
| Migrations | Exact relevant migration versions. |
| Declaration | Unique path under `infrastructure/release/operations/`. |
| Validation | Exact base/head release-operation validation result. |

---

## 13. Completion

Do not declare completion until applicable items are true:

- requested behavior is implemented;
- contracts and architecture are respected;
- existing functionality and compatibility are preserved;
- point-in-time integrity is preserved;
- failure paths are handled;
- relevant tests pass;
- claimed performance improvements are backed by appropriate evidence;
- quality gates pass;
- complexity is acceptable;
- no task-introduced dead, duplicate, speculative, placeholder, or obsolete code remains;
- migrations are validated where applicable;
- artifacts and reproducibility are validated where applicable;
- documentation is updated where required, and the task's temporary documents are retired (`make docs-check` passes);
- the final diff contains no unrelated work;
- final Git status is understood;
- required delivery steps are complete or explicitly blocked.

Never claim "tests passed", "migration succeeded", "model reproduced", or "evaluation passed" without evidence.

Before final handoff on substantial engineering work, use `docs/review-checklist.md`.

---

## 14. Wayfinder Maps

When working from a Wayfinder map, track the whole current map, not only the current ticket.

After each implementation ticket, report one of:

```text
Wayfinder map: IN PROGRESS
Wayfinder map: BLOCKED
Wayfinder map: COMPLETE
```

Before reporting `COMPLETE`, verify:

- the map destination;
- all tickets in the map;
- authorized implementation scope;
- remaining open or blocked work;
- frozen requirements;
- acceptance tests;
- required evidence and reports;
- repository checks;
- whether remaining blockers are inside or outside the map.

If the map is incomplete, report:

```text
WAYFINDER MAP IMPLEMENTATION NOT COMPLETE

Blocker:
<exact blocker>

Next required action:
<exact action>
```

If all implementation work and acceptance requirements are complete, report:

```text
WAYFINDER MAP IMPLEMENTATION COMPLETE
```

Then include:

```text
Map:
<map name or destination>

Status:
COMPLETE

Delivered:
- ...

Verification:
- ...

Acceptance evidence:
- ...

Remaining work inside this map:
NONE
```

After reporting map completion, stop, unless a standing owner authorization covers the next work (see [Autonomous execution](#autonomous-execution)); then continue in that programme's dependency order.

Without such an authorization, do not begin another map, phase, ticket, provider route, refactor, cleanup, or enhancement; a completed map is an owner handoff point, not permission to start the next logical task.

---

## 15. Risk Classification and Escalation

Match reasoning depth and review rigor to correctness risk rather than artificial vendor tiers or per-call effort caps. See `docs/engineering/model-routing.md` for risk boundaries.

Treat work as **high-risk** (requiring deeper review, explicit invariant verification, and no shortcuts) when it affects:

- model mathematics;
- point-in-time or knowledge-time rules;
- historical leakage;
- same-kickoff batching;
- authoritative evaluation;
- phase gates or thresholds;
- model promotion/governance;
- MatchForge identity resolution;
- bitemporal behavior;
- immutable artifact or forecast identity;
- security-sensitive architecture;
- difficult concurrency or transaction correctness;
- schema migrations and database protection.

Escalating rigor never authorizes scope expansion. Never throttle or weaken quality gates, tests, or invariant checks for token savings.

---

## Core Principles

```text
Raw source is immutable.
Identity is provider-neutral.
Historical forecasts are point-in-time safe.
Target outcomes stay sealed until prediction.
Models do not choose their own historical universe.
Related probabilities come from one coherent distribution.
Artifacts are immutable.
Forecasts bind exact artifacts.
Raw probabilities are never overwritten.
Calibration uses prior out-of-sample predictions only.
Retries converge.
Lineage reaches the source.
Evaluation is chronological.
Simple baselines remain the benchmark.
Complexity must earn its place.
Every production abstraction must earn its place.
Task-introduced obsolete code is removed.
Phase gates are real gates.
Wayfinder completion returns control to the owner.
Evidence is required for completion.
Investigate first; reuse, extend, or consolidate before creating new code.
Optimize proactively from the start without sacrificing correctness or data integrity.
Protect existing functionality; analyze impact before changing code.
Share the existing mf-dev infrastructure; isolate task-owned data.
```

## Supporting Documents

Load these only when relevant to the current task:

```text
PLAN.md
docs/README.md
docs/project-status.json
docs/status/current-state.md
docs/architecture.md
docs/data-model.md
docs/temporal-model.md
docs/source-acquisition.md
docs/backtesting.md
docs/model-governance.md
docs/git-delivery.md
docs/engineering/model-routing.md
docs/pr-template.md
docs/review-checklist.md
docs/testing.md
docs/writing-style.md
docs/frontend-engineering.md
docs/backend-engineering.md
docs/engineering/code-intelligence.md
```

`docs/README.md` is the index of every supporting document. `PLAN.OLD.md` is a git-ignored local copy of the original 21 September plan; the tracked archive is `docs/references/supplied-plan-2026-09-21.md`.

## Token-Efficient Validation Policy

- Review the Makefile's dependency graph before choosing validation commands.
- Never independently run targets already covered by a planned aggregate command.
- Use `make local-ci` (automatic change-aware verification) for routine PR and delivery verification; reserve `make local-ci-full` and `make check integration` for scheduled nightly regression, explicit owner requests, or exceptional system-wide verification.
- During development, run only relevant checks for modified files.
- Run change-aware `make local-ci` once after the final code changes (reusing valid signed evidence for unaffected jobs).
- Do not repeat successful tests unless relevant code changes or a failure requires it.
- Never skip required validation or release gates just to save tokens.

### Long-running commands

This is the default execution policy for every task and every delegated agent.
It applies to tests, builds, `make check`, `make integration`, migrations,
evaluations, syncs, backfills and any command expected to take more than about
30 seconds or print more than about 100 lines.

1. **Run it in the background.** Start it with the agent's native background
   execution (see the agent mappings below) and continue independent work.
   Run in the foreground only when the command is short, or when the next step
   cannot start without its result and nothing else can proceed.
2. **Send output to a log.** Redirect stdout and stderr to a file under
   `.local/logs/` (git-ignored), for example
   `make check integration > .local/logs/check-integration.log 2>&1`, or rely on
   the agent's native task-output file. Never stream a full test or build log
   into the conversation.
3. **Wait for completion, do not poll.** Use the agent's completion
   notification or a blocking wait. Do not loop on `sleep`, `tail` or status
   checks. If waiting must be polled, use one long wait per check, not many
   short ones.
4. **Summarize the result.** Report the command, exit status, test counts,
   duration and each failure with its file, test name and error. Read the log
   only when the exit status is non-zero or the summary is unclear, and then
   read the failing section (`tail`, `rg -n 'FAIL|Error|panicked'`), not the
   whole file.
5. **Run independent work concurrently, safely.** Independent checks may run in
   parallel when they share no state. Do not run two invocations that both
   reach the same Docker PostgreSQL service, `.local/` build outputs or Cargo
   and uv caches (for example two `make integration` runs, or `make build`
   beside `make check`). Keep at most two heavy builds or suites running at
   once.
6. **Preserve correctness.** Never mask an exit code (`|| true`, `; exit 0`,
   piping through `tail` without `set -o pipefail`), drop a required test,
   lower a threshold or report a process as passed before it has exited with
   status 0. A timed-out or killed process is a failure; report it as one. Keep
   the log of any failed run until the failure is explained.
7. **Isolate databases.** Integration suites use the disposable databases that
   `scripts/integration.sh` and `scripts/storage-integration.sh` create and
   drop. Never point a test, migration rehearsal or experiment at the
   operating `DATABASE_URL`; follow `docs/testing.md` for isolated targets.
8. **Survive interruptions.** A run that must outlive the agent session (local CI
   before a merge) starts detached: `make local-ci DETACH=1`. Local CI saves its
   signed record after every job, so a rerun after an interruption resumes at the
   first unfinished job instead of repeating finished ones.
9. **Delegate the same rules.** A brief to a subagent or another session must
   require this policy and ask for the summary in rule 4, not raw logs.

Before starting or continuing programme work, every coding agent MUST read and resume from `CURRENT_TASK_2.md`, `CURRENT_TASK_STATUS.md`, and any applicable handover documents (`CURRENT_TASK.md`, `CURRENT_TASK_3.md`, `config/v3-programme.json`, `docs/project-status.json`). Track active state in `CURRENT_TASK_STATUS.md` using its compact checkpoint structure (active authorizations, workstreams, blockers, pending verifications, open findings, and unique evidence pointers) without accumulating obsolete historical execution logs. Local `CURRENT_TASK*.md` files are git-ignored and are never committed.

### Independent Research & Decision-Making

- **Research before deciding:** Proactively use internet search, official documentation, and codebase inspection to resolve unclear requirements, verify data accuracy, and identify best practices.
- **Make independent technical decisions:** Choose and implement well-supported, secure, efficient, and maintainable solutions without unnecessary user intervention.
- **Limits of autonomy:** Independently decide implementation details, architecture, algorithms, tooling, and routine fixes within the established project scope. Do not independently change business requirements, core product behavior, or previously approved architectural decisions.
- **Require approval for high-impact actions:** Escalate decisions involving irreversible or destructive operations, significant costs, security compromises, legal or compliance risks, or major scope changes.
- **Handle uncertainty:** Prefer evidence-backed decisions over assumptions. Ask questions only when research cannot reliably resolve an issue or when explicit user authorization is required.
- **Document significant decisions:** Briefly record important findings, trade-offs, sources, and reasoning. Continue working on independent tasks while awaiting required approvals.

## Token-Efficient Codebase Navigation

Direct source navigation (`rg`, `git grep`, `git ls-files`, and focused source reads) is the default.

1. Start with task requirements and applicable repository instructions. Search exact symbols, paths, references, or filenames in relevant directories before widening the search. Read the smallest useful code sections, not entire large files.
2. Reuse discoveries from the current task. Avoid repeated scans, dependency exploration, and re-reading unchanged instructions or files. Keep concise notes without creating redundant summaries or documentation.
3. Consult existing architecture docs, neighboring implementations, interfaces, schemas, contracts, and tests when a change spans modules; do not reconstruct known architecture.
4. Before frontend UI changes, locate and read the relevant authoritative `web/ui-designs/<design>/code.html` reference rather than guessing layout from screenshots.
5. Optional local code-intelligence setup (`codebase-memory-mcp`, disabled by default) is documented in `docs/engineering/code-intelligence.md`. Always verify critical facts in actual SQL migrations, JSON schemas, serializers, code, and tests.
6. Avoid broad exploration of known areas, oversized outputs, complete directory trees, and verbose logs/reports. Token savings never justify weaker investigation, testing, correctness, reproducibility, determinism, source traceability, point-in-time integrity, or MatchForge's quality and phase gates.

## Token Efficiency and Execution Rules

- **Context budget:** Limit active context to 400,000 tokens for every context window where supported. Compact proactively before hitting that ceiling and preserve essential execution state.
- **Subagent discipline:** Keep at most **one active subagent per primary agent** at a time, **batch subagent assignments** into cohesive briefs, and use **no nested subagents** (subagents never spawn child subagents). Avoid spawning a subagent for trivial lookups.
- **Tool-call batching:** Batch related read, search, and independent edit tool calls in the same turn where appropriate to minimize round trips.
- **Resume over restart:** Always resume existing work from `CURRENT_TASK_2.md`, `CURRENT_TASK_STATUS.md`, and applicable handover documents; reuse existing implementations, investigations, evidence, and checkpoints.
- **Effort hooks and model routing:** Leave model routing (`docs/engineering/model-routing.md`) unchanged. Introduce or restore effort-throttling hooks only when independently verified to provide net benefit without race conditions, broken risk floors, or vendor lock-in.
- **Minimum sufficient tests and documentation:** Protect behavioral contracts, invariants, and regressions with the smallest sufficient test and documentation footprint (Sections 10 and 11). Prioritize end-to-end and real PostgreSQL integration tests over excessive unit testing; run focused regressions and required broader acceptance checks.
- Implement only outstanding requirements; reuse existing architecture, contracts, utilities, and infrastructure.
- Use targeted searches and file reads; avoid repeated repository scans and rereading unchanged files.
- Do not repeat successful verification unless relevant code, dependencies, or execution conditions change.
- Summarize logs, test outputs, and investigations; avoid verbose tool output. Keep documentation, PR descriptions, commits, and progress reports concise.
- Maintain a compact, authoritative `CURRENT_TASK_STATUS.md` checkpoint and prune superseded execution logs once verified.
- After merging a PR, immediately proceed to the next eligible task without waiting for or continuously monitoring deployment; collect production evidence only when required for activation, safety, or acceptance.
- Continue independent eligible work when another task is blocked; do not request redundant approvals for already authorized actions.
- Avoid unnecessary alternative implementations, speculative refactoring, and parallel architectures; follow the shortest safely executable critical path.
- Never sacrifice correctness, data integrity, security, required verification, or permanent recurrence prevention for token efficiency.
- Automatic post-merge cleanup: Immediately after confirming a successful PR merge, delete its associated Git worktree, worktree-owned database and Redis namespace, temporary databases, and redundant temporary artifacts (and obsolete local branches unless the owner specifies otherwise). Never delete or stop the shared `mf-dev` containers or volumes; remove an isolated container stack only if one was explicitly authorized. Preserve unmerged work, shared infrastructure, persistent data, and required verification evidence.

# Mandatory Finding-to-Resolution Accountability

Every agent must durably record all discovered defects, bottlenecks, architectural weaknesses, edge cases and incomplete requirements in the existing task or programme register.

For every finding, record:

- Root cause, supporting evidence and system-wide impact.
- Required corrective action and recurrence-prevention mechanism.
- Owning task, implementation PR, regression tests and dependencies.
- Implementation, deployment and production-verification status.
- Remaining blockers and recovery path.

Automatically implement safely actionable findings within the current authorized scope. Register out-of-scope findings as linked actionable tasks without losing them.

Resume unresolved findings from durable checkpoints across sessions and agents. Avoid duplicate investigations, tickets and implementations.

Do not consider a finding resolved merely because it was documented, a fix was proposed, tests passed or a PR merged. Closure requires verified effectiveness in the applicable environment and actual production remediation where necessary.

Before completing any programme, reconcile all findings against their implementation and verification evidence. No finding may silently disappear, remain indefinitely deferred or exist solely in conversation logs.

Reuse existing GitHub issues, execution registers and checkpoint mechanisms. Do not introduce unnecessary tracking infrastructure.

# Standings Integrity Rules

- Canonical team identity in standings must use `football.identity` (`IdentityResolver`, `product_team_merge_at`, and competition/country-scoped `canonical_team_aliases`); never build standalone name-similarity matchers or bypass category guards.
- All provider, backfill, and derived standings paths must enforce `validate_snapshot_promotion` and `allows_latest_standings_promotion` under `lock_competition_for_standings` (`product_competitions FOR UPDATE`).
- Rejected snapshots must persist as `INCOMPLETE` or `INVALID` and must never replace valid canonical `COMPLETE` standings.
- Preserve `(competition_id, season_label, stage, group_name)` boundaries across ingestion, promotion, and Go API serving.
- Team merges, canonical alias registrations, and team identity corrections must call `invalidate_standings_after_identity_change` so backoff clears and `product_standings` stays consistent.
- Reuse existing standings tables (`product_standings`, `product_standings_snapshots`, `product_standings_snapshot_entries`) and services; new persistent tables require a demonstrated architectural need.
