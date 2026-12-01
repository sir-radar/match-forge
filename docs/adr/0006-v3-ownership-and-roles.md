# ADR 0006: V3 write ownership, database roles and model boundaries

Date: 28 November 2026.
Status: **ACCEPTED — frozen at G0 (28 November 2026)**. R01/M01 shared contract of the V3 programme ([#575](https://github.com/sir-radar/match-forge/issues/575)).

## Context

The [R00 census](../evidence/v3-r00-census-2026-11-28.json) shows one superuser login, `football`, that owns every football relation and serves all 19 unnamed sessions. Grants therefore cannot enforce who writes what (V3-A01). 22 tables are written from two runtimes, or from code and routines. The [M00 census](../evidence/v3-m00-model-census-2026-11-28.json) shows one live route, the MVP goals Champion, and 5,230 unrouted registry artifacts.

## Decision

[`config/v3-ownership-matrix.json`](../../config/v3-ownership-matrix.json) is the single machine-readable contract:

1. **Tables.** Each table has one domain, a kind and one writer: `matchforge_api`, `matchforge_worker` or `routine`. Tables written today by a second runtime list it in `legacy_writers`, with the phase that removes it (R05 or R06). Writing a table without declaring it there fails `tests/test_v3_ownership_matrix.py`.
2. **Roles.** A non-login `matchforge_owner` owns all objects. Migrations use `matchforge_migrate`. The runtimes use `matchforge_api` and `matchforge_worker`; diagnostics use `matchforge_read`; backup and restore use `matchforge_recovery`; science uses `matchforge_evaluation`, which gets no label access before an M10 pre-access receipt. No runtime session keeps superuser attributes, and every session sets `application_name`. Tables owned by routines are written through owner-defined routines with a fixed `search_path`. R02 rolls this out on a restored copy before any operating change.
3. **Models.** Specialist families (outcome, goals, corners, cards) read qualified facts and the Elo feature provider only, never each other's predictions. As-issued forecasts stay immutable. No route other than the Champion activates before G3 and M16.

The matrix keeps the existing PostgreSQL schema, writers and Go/Python/Rust boundaries (RETAIN/EXTEND). It adds no service, broker or schema move.

## Consequences

- R02: create the roles, transfer ownership and rehearse API, worker, CLI and release entry points with scoped credentials on a restored copy. Prove that denied writes fail and that rollback works.
- R05/R06: remove the `legacy_writers` entries. The invariant test then rejects any reintroduction.
- The writer scan reads literal SQL only. R02's role rehearsal is the authoritative check for composed SQL and routine calls.

External prediction fixture reconciliation uses the existing fixture identity
and settlement writers. The release worker plans with a read-only transaction,
rechecks identity under the established locks and appends through the same
worker publication fence as scheduled settlement. Current fixture projection
changes leave retained prediction, binding and settlement rows under their
existing ownership and immutability rules.
