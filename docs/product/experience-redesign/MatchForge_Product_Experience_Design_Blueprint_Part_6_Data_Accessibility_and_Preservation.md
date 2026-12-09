# MatchForge — Complete Product & Experience Design Blueprint

**Part 6 of 7 — Cross-page data semantics, accessibility and feature preservation.** Read with Parts 1–5 and 7.

## 11. CROSS-PAGE SEMANTICS, DATA CONTRACTS AND STATE MATRIX

The UX must make states operationally and scientifically distinct. Use a common status vocabulary with context-specific labels and short explanation. Do not collapse everything into a single green/red badge. All data sections have scope and timestamp; preserve old scope visibly when a new request fails. A read-only state must not accidentally submit work.

| Domain | Required states / rules |
|---|---|
| Football lifecycle | Upcoming, live, half-time, awaiting result/checking final/recovery blocked, finished, not played; postponed, suspended/interrupted, abandoned, awarded, extra time, shootout as applicable. Use accepted basis, no time-based final inference. |
| Score and events | Verified 0–0, no score/FRO, withheld identity, conflicting/partial provider events, corrected revision, unknown minute, stoppage; fresh/stale/unknown independent of sporting status. |
| Forecast publication | Published original, pending/invalid/not available/retired artifact, supported, analytic-only approved, shadow/research-only, insufficient/unsupported, suspended/failed; native/adapted/shared/fallback/cold-start. No probability when not qualified. |
| Resource coverage | Expected, accepted, unknown, stale, disputed, partial, unsupported/not applicable, excluded, missing, failed/uninspected; explicit reason, no missing-to-zero. |
| Scientific evidence | Descriptive, actually used validated feature, reconstructed, as-issued, observed live, hypothetical, eligible, preregistered, pending, pass, inconclusive, rejected, blocked, retained Champion, promoted only with authority; protected no access. |
| External consensus | Eligible consensus, tie, insufficient, conflict, no selections, unmatched/blocked, source unavailable, scheduled/live/final/void; denominator and policy version; internal agreement separate. |
| Settlement | Pending, eligible, held, settled, void, correction revision, blocked; immutable accepted result except qualified correction. No historical read side effect. |
| Operation | Queued, running, succeeded, failed, cancelled, blocked, retry/cooldown, checkpoint/resume, stale lease; committed effect vs progress, partial outcomes and downstream verification. |
| Identity/decision | Open contradiction, awaiting evidence, qualified, held, closed/reopened, verified, pending downstream; effective decision not latest routine observation; exact preview/expected revision, correction append. |
| Storage/recovery | Protected/review required/eligible, pending/incomplete/complete/not measured; dry run vs actual effect; last verified vs last attempt, full vs governed vs recoverable-only, active protection. |
| Release | Desired/running/queued SHA, gate state, migration compatibility, deployed vs operating verified vs post-deploy outstanding; retired approval route separate. |
| Generic loading | First load, section loading, refreshing last good, partial, empty/no filter matches, retryable failure, invalid contract, offline/reconnect/resnapshot/reset, timeout/rate limit, unauthorized/denied, unavailable/incompatible, conflict/stale preview. |

### Time and evidence semantics

- Display civil date (existing default Africa/Lagos); clearly label UTC collection/operation timestamps, actual kickoff timezone and source clock precision. Date filters must not shift fixtures into wrong day on timezone changes.
- Distinguish event/effective time, observed/acquired/accepted knowledge time, forecast issue/horizon/cutoff, actual corrected result, as-known-at-time and as-published. Recovery does not backdate knowledge. A later correction changes qualified current evidence, not the old forecast.
- Canonical identity references include occurrence, teams/club sides, person, competition edition/stage and accepted result basis, with aliases and merge/split redirects. No silent duplicate suppression or joining multiple provider records as multiple matches.
- Evidence drawer fields: resource type/definition/unit/period, source and native identifier where safe, observation/accepted timestamps, canonical reference, revision/generation, qualified/held reason, freshness, data rights and scope, model/feature/cutoff/artifact lineage if applicable, original vs current. Only show authorized fields. Advanced IDs can collapse; meaningful basis and reason cannot.

### SSR, SSE, URL and permissions (design and engineering handoff)

Server-first initial data where required, independent streaming section boundaries, minimal client islands. Shared commit-safe SSE checkpoint and scoped updates with monotonic revision, reconnect and bounded resnapshot. A connected stream is delivery status; don't show live freshness from it. Old requests cannot overwrite newer selected scope. No recurring browser provider acquisition, training, page-triggered settlement or recalibration. API handlers already include `/api/version` (no-store build identity), `/api/events` (same-origin authorized replay), `/admin/api/[...path]` (allowlisted bridge) and `/admin/api/owner-session` (governed session). Preserve current private server authorization, same-origin and CSRF/Origin/Host safety; owner-session expiry and denial, precise confirmation, no credential in design artifact or public UI. Existing direct browser/SSR paths must be reconciled in engineering, not copied into new designs blindly. Use exact backend-supported capabilities and typed states; no frontend rule overriding canonical score/model/settlement truth.

---

## 12. RESPONSIVE, ACCESSIBILITY AND CONTENT DESIGN

Create desktop reference at 1440/1600 px, dense desktop comparison at 1187 px, tablet at ~768–1024 px, mobile at 390 px and narrow 320 CSS px. These are design targets, not measured viewport limits. Responsive design is task-specific: matchday stacked teams and compact score/probability, match tabs horizontally scrollable with keyboard, filters accessible sheet/accordion, chart legends/text alternatives, tables with intentional labeled horizontal scroll or row detail, Admin confirmation single-column with accessible action sequence. Keep page-level horizontal overflow absent at 320 px; no loss of columns without alternate detail path, no hidden whole-day records, no sticky nav covering focus. On mobile maintain primary navigation and direct Admin/Predictions access; avoid excessive drawers inside drawers.

WCAG 2.2 A/AA target: contrast normal/large text and non-text controls; visible focus and focus-not-obscured, skip link, logical reading order, single main, semantic table/caption/headers, meaningful button names, native controls or full tab/combobox keyboard behavior, accessible expanded/collapsed state, live regions with restrained announcements, status not color-only, forced colors, 200% text/zoom and 320 reflow, reduced motion, touch target sizes, error association, dialogs return focus and avoid traps. Use keyboard support for date/select/slider/filter/compare/table horizontal scroll, tabs Arrow/Home/End, destructive preview and bulk workflows. Keep row selection and pagination accessible; if virtualized, expose full loaded rows for screen readers/printing. Ensure hover text is optional enhancement, stable accessible action name and no layout shift. Test actual populated/error/partial/action states, not just loading screen or axe-only pass.

Content style: direct, precise, compact. Examples: `Score unavailable — provider supplies final result only`; `Last verified 12:41 UTC · reconnecting`; `No qualified corners forecast for this edition`; `Forecast issued 25 Nov · 3D horizon · original unchanged`; `Result corrected — settlement revision appended`; `Report pending · previous scope shown`; `Blocked — identity evidence conflicts`; `Queued — waiting for compatible worker capacity`; `No qualified challenger; current Champion retained`. Do not use `100% confidence`, `Guaranteed win`, `AI knows`, `Safe pick`, `Recalibrated` on page refresh, `All resolved` on partial outcome or `Live` from socket status alone.

---

## 13. FEATURE PRESERVATION MATRIX AND SCREEN REGISTER

Use stable IDs in Figma/Claude Design screen names, prototypes and handoff. The following register covers existing source-grounded page groups and major subviews; every listed state/action in §§5–12 requires a design variant or explicit link to reusable component state. A P item is optional pending owner decision. R is compatibility, not a nav item.

| ID | Baseline location / contract | Target disposition | Priority |
|---|---|---|---|
| FI-01 | `web/app/page.tsx`, fixture-explorer, fixture-filters, use-fixture-day | RETAIN + EXTEND: matchday dates/groups/status/filter/inline/back-to-top/banner | Core E/V |
| FI-02A–I | expanded-fixture, market-explorer, forecast-history, resource-state, API/contract hooks | RETAIN + EXTEND all nine tabs and independent resource states | Core E/V/S |
| FI-03 | competition catalog/standings/context, #513 geography/tier, #402 | PROPOSE entity detail, reuse existing research | V/P |
| FI-04 | team context/standings/identity, #513/#574 | PROPOSE team detail; no duplicate data | V/P |
| FI-05 | qualified player/squad features, #402/#513/#651 | PROPOSE player detail | V/P/S |
| FI-06 | #402 MI/V4 manager and tactical context | EXTEND required context; standalone route P | V/P |
| FI-07 | canonical fixtures/history #513 | CONSOLIDATE historical explorer with matchday reader | V/P |
| PI-01 | fixture filters A01, forecast bundle #402 | EXTEND filter view; separate route P | E/V/P |
| PI-02A–E | market-explorer, interpretation, capability registry; #402/#651 | EXTEND independent family charts, rules and unavailable states | E/V/S |
| PI-03 | #574 FVI, #651 D | EXTEND Overview/Diagnostics/filter; separate route P | V/S/P |
| PI-04 | `web/app/predictions/page.tsx`, predictions-page, settlement-panel, external-association, chunk/window hooks | RETAIN full day, independent consensus, settlement invariants; unify shell | Core E/V |
| RS-01 | existing inline H2H/team context and #513 match research addendum | RETAIN + EXTEND; comparison workspace P | E/V/P |
| RS-02 | Simulation evidence unavailable, AFI SIM-A–E | EXTEND gated scenario/validation views; standalone lab P | V/S/P |
| RS-03 | #651 descriptive cohort research | PROPOSE trends workspace with qualified data | S/P |
| RS-04 | #574 diagnostics, #651 D | EXTEND existing Diagnostics/Performance/Admin | V/S/P |
| PS-01 | `web/app/performance/page.tsx`, performance-page | RETAIN rating and pages; EXTEND calibration/cohorts | E/V/S |
| PS-02 | market reliability API and explorer | RETAIN + EXTEND matched scope reporting | E/V/S |
| PS-03 | #513 specialization addendum; #402 M11/M14 | EXTEND existing performance/model health | V/S |
| PS-04 | forecast-history | RETAIN immutable match history; global index P | E/V/P |
| AD-01 | current Admin nav; existing owners | PROPOSE read-only operations overview | P |
| AD-02 | `/admin/data-sync`, data-sync-admin, soccerway-sync-operation, result-recovery-panel, sync-audit-log | RETAIN + EXTEND; consolidate duplicate commands only with proof | Core E/V |
| AD-03 | `/admin/live-sync`, live-sync-admin, live update hooks | RETAIN + EXTEND; distinct source/score/delivery state | Core E/V |
| AD-04 | `/admin/data-sync/official-sources`, official-sources components/lib | RETAIN registry, discovery, all five tabs, editor/actions/revisions | Core E/V |
| AD-05 | `/admin/resolution`, resolution-url, case-workspace/review/bulk/recovery/overview | RETAIN all seven tabs/subviews, guided/batch/identity/history | Core E/V |
| AD-06 | `/admin/external-sources`, external-sources components, owner session | RETAIN four views and source workflow | Core E/V |
| AD-07 | `/admin/market-readiness`, market-readiness-admin | RETAIN + EXTEND diagnostic capability matrix | Core E/V/S |
| AD-08 | `/admin/rivalries`, rivalry components | RETAIN four views, evidence and context-only badge | Core E/V/S |
| AD-09 | coverage, geography, readiness projections | PROPOSE Atlas presentation; existing data owners | V/S/P |
| AD-10 | #402 M14, #574, specialization/learning addenda | EXTEND planned Model Health & Learning, no competing registry | V/S |
| AD-11 | `/admin/storage`, storage-admin/management/lifecycle/backup summary | RETAIN all five tabs, comparison/protection, plans and history | Core E/V |
| AD-12 | `/admin/backup`, backup-admin/lib | RETAIN readiness, scope, preview/progress/history and due proof | Core E/V |
| AD-13 | `/admin/releases`, release-admin/lib | RETAIN automatic deployment, gates/retry/caches/operation evidence | Core E/V |
| AD-14 | `/admin/approvals` | RETIRE from navigation; preserve compatibility/explanation | R |
| SYS-01 | app-shell, admin-navigation, CSS, icon/logo, input/slider, table-scroll | REPLACE visual composition with approved design system; retain all behavior | Core E/V |
| SYS-02 | resource-state, section-state, admin-errors, use-resource, contracts, SSE, owner session | RETAIN semantic states/auth and strengthen reusable presentation | Core E/V |

**State screen minimum:** one fully populated screen for each existing route and tab, one representative degraded/empty/partial/denied variant wherever applicable, all major mutation previews and outcomes, mobile main journeys, shared components with complete variant matrix. For optional proposed workspaces, deliver at least an overview and representative detail or explicit integration alternative. Do not assert an arbitrary number of screens as evidence of coverage; use the register and linked interactions. Mark all intentional removals or merges, exact replacement location and owner decision. Never discard a legacy workflow because it is visually complex.

---
