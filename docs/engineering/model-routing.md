# MatchForge Task Risk Classification and Escalation

MatchForge is agent-agnostic: every coding agent uses its own runtime's native capabilities, parallel subagents, and reasoning depth without vendor-specific model pinning or hook-based effort throttling. Match verification depth and escalation to **correctness risk**, not tool or token budgets.

## Risk Tiers

### Low Risk — Bounded Mechanical Work

Requirements and contracts are frozen, behavior is mechanically verifiable, and no architectural, historical, statistical, or schema invariant changes:

- DTOs, JSON schemas, serializers, and deterministic mapping tables
- Parquet readers/writers and straightforward validation
- Lint, type, formatting, and non-governance documentation updates
- Straightforward refactors and bounded unit tests

### Standard Risk — Production Engineering

Multi-file feature or bug-fix work inside approved contracts requiring engineering judgment:

- Provider adapters, HTTP clients, retry logic, and rate limiting
- Persistence, repositories, and decided migrations
- Integration tests, error handling, idempotency, observability, and CI tooling
- Backup/recovery implementation and frontend UX/state work

### High Risk — Architecture, Scientific, Identity, and Governance Boundaries

Requires deep review, explicit invariant verification, and no shortcuts:

- Architecture decisions and cross-service contract changes
- Statistical models, probability mathematics, forecasting semantics, and chronological evaluation
- Point-in-time / bitemporal integrity (`football_cutoff`, `knowledge_cutoff`, `knowledge_mode`, leakage, same-kickoff batching)
- Authoritative evaluation, gate policies, thresholds, and model promotion/governance
- Cross-provider resolution authority and MatchForge identity-resolution or merge rules
- Immutable artifact, model, or forecast identity
- Schema migrations, database protection, security boundaries, and difficult concurrency or transaction semantics

## Escalation

Pause and widen investigation (or escalate to the repository owner when an architectural or product boundary conflicts) whenever:

- requirements conflict or a resolved contract is unclear;
- implementation requires changing an approved architecture or frozen decision;
- the same substantive failure occurs twice (stop repeating the failing approach and diagnose root cause);
- completing the task would appear to require weakening a test, gate, or invariant.

Infrastructure failures (network errors, GitHub API outages, rate limits, pending CI checks, unavailable Docker daemon) are transient operational conditions, not logic failures — handle them with bounded retry or wait rather than changing code.

## Scope

Escalating investigation rigor never authorizes scope expansion. If deeper analysis reveals that a resolved contract should change, surface the conflict explicitly rather than silently altering the contract.
