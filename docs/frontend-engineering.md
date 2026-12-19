# MatchForge Frontend Engineering Standards

**Scope:** All frontend changes under `./web`. Read alongside the repository's root `AGENTS.md` and applicable contracts. These rules do not authorize new product scope, changes to approved architecture, or bypassing quality gates.

## 1. Authoritative UI Design

- **Use the relevant `./web/ui-designs/*.html` file as the UI source of truth.** Inspect its markup, styling, layout, content, interactions, and responsive behavior before implementing or changing a screen.
- Match the HTML reference's visual structure, spacing, typography, colors, states, and responsiveness. Treat images and screenshots as secondary references, **not** as the source of truth when HTML exists.
- Reproduce the intended design using the approved component system rather than copying static HTML/CSS blindly. Preserve accessibility and app behavior; explicit owner decisions and approved functional/security contracts still take precedence.
- If no corresponding HTML exists, use existing shared design patterns and identify any genuine design ambiguity instead of inventing a conflicting UI.

## 2. UI Framework and Styling

- **Use shadcn/ui and Tailwind CSS as the default and exclusive UI component/styling system.** Prefer existing shadcn/ui components, Tailwind utilities, and shared design tokens over hand-built equivalents.
- Do not introduce another UI framework, component library, CSS-in-JS system, or utility-CSS framework without explicit owner approval. Specialized non-UI libraries may be used under the library-selection rule below.
- Use custom CSS **only when necessary** for a requirement that cannot be expressed cleanly using Tailwind utilities, supported variants, shadcn/ui patterns, or existing design tokens. Keep exceptions minimal, scoped, and documented in code when the reason is not obvious.
- Reuse existing theme variables, component variants, and accessible interaction patterns. Do not hardcode repeated visual values or fork components for minor cosmetic differences.

## 3. Prefer Proven Open-Source Solutions

- Before implementing complex UI behavior or utilities, search the codebase for an existing solution, then evaluate established, actively maintained open-source packages.
- Prefer compatible, accessible, well-tested libraries over reinventing common solutions (for example, forms, validation, date handling, charts, or complex interactions). Check official documentation, maintenance, licensing, bundle cost, security, and compatibility with the project's versions.
- Reuse already-installed dependencies where suitable. Avoid adding a dependency for trivial functionality or introducing packages that duplicate existing capabilities.

## 4. Rendering and Data Fetching

- **Default to server-first rendering wherever the application's existing framework supports it.** In Next.js, keep pages/layouts as Server Components by default; use server-side rendering for request-dependent, SEO-sensitive, or fresh server-data pages when appropriate.
- Prefer static generation/caching for content that can safely be pre-rendered. Choose SSR, static rendering, and revalidation based on actual data freshness, personalization, and caching needs, not a blanket rule that everything must be dynamic.
- Use Client Components only for interactivity, browser-only APIs, or client state. Keep `use client` boundaries as small as practical; do not turn an entire page into a Client Component merely to support one interactive element.
- Fetch and authorize sensitive data on the server where possible. Avoid exposing secrets, duplicating fetches, unnecessary hydration, and client-side waterfalls.
- If the current framework does not support the rendering mode a page requires, report the architectural constraint rather than introducing a new framework or SSR infrastructure without approval.

## 5. Reuse, Quality, and Tests

- Search for existing components, layouts, hooks, utilities, data-fetching logic, and domain rules before creating new ones. Extract shared code when actual duplication warrants it; do not build speculative abstractions.
- Keep a single implementation of shared UI behavior and business logic. Use composition, reusable variants, and existing state/data patterns instead of copied pages or divergent implementations.
- Implement semantic HTML, keyboard and screen-reader accessibility, responsive layouts, and appropriate loading, empty, error, and success states.
- **Do not introduce flaky tests.** Write isolated, deterministic tests with stable fixtures/selectors, controlled time, and reliable mocks or test data. Wait for observable conditions rather than fixed sleeps; do not depend on live external services or test order.
- Investigate and fix intermittent failures at their root. Never silently rerun until green, disable, skip, or weaken tests to make a change pass.

## 6. Verification Before Delivery

- Compare changed screens with the corresponding `./web/ui-designs/*.html` references at relevant viewport sizes and interaction states.
- Run applicable formatting, lint, type checks, component tests, and browser/integration tests according to the root `AGENTS.md` validation policy.
- Check that changes add no unnecessary custom CSS, duplicate UI/logic, avoidable client-side rendering, unused dependencies, or flaky tests. Report any unavoidable design or rendering deviations.

## 7. Admin pages

Admin pages follow one convention; `web/lib/admin-rendering.test.ts` fails when a
page drifts from it.

- **Server first.** Each `app/admin/**/page.tsx` is a dynamic Server Component that
  awaits its data through `lib/admin-server.ts`. The Next server is the trusted Admin
  origin for the private-local API, so authorization happens before rendering and no
  credential, API address or `NEXT_PUBLIC_` secret reaches the browser. Requests are
  `no-store`; responses are private.
- **Islands.** Client Components handle only filters, selection, case review,
  approvals and progress. They call the same-origin bridge `app/admin/api/[...path]`,
  which admits same-origin requests to an allowlist and forwards the owner credential
  only to approval endpoints.
- **Navigation.** The shared Admin layout renders its primary navigation once.
  The primary links use automatic Next.js prefetch up to each page's loading
  boundary. Private data requests run when the operator opens a route. Filter
  links that would execute different operational queries remain on demand.
- **URL state.** Tab, filters, page and the open case live in the URL. Navigation is a
  history entry; debounced search replaces its entry. Lists are paginated, filtered and
  sorted by the backend.
- **Streaming.** Independent sections sit in their own `Suspense` boundaries so one slow
  source never blocks the page. A failed section renders its classified failure from
  `lib/admin-errors.ts`; other sections still render.
- **States.** Distinguish data, zero records, no filter matches (with Clear filters),
  loading, stale last-good results, and each classified failure. An invalid response
  shape is a release mismatch, never an empty result.
- **Mutations.** Preview first; apply needs owner approval where governance requires it,
  then refresh the server-rendered view. Never infer eligibility in the browser; render
  the backend's action guidance.
- **Updates.** Committed backend changes arrive over the tab's single event connection
  (`lib/live-events.ts`, `hooks/use-live-events.ts`, the `/api/events` bridge; see
  [committed events](frontend/api-requirements.md#implemented-committed-events-p04)).
  Subscribe from the server-rendered checkpoint, reload only what a change names, and
  reload one snapshot on `reset`. Never add an HTTP refresh timer for data the stream
  covers. Show `LiveUpdateStatus` with a manual Refresh when the stream is off or
  reconnecting. Local clocks may re-render elapsed times but never request data.
  Backup & Recovery follows its own stream, `/v1/admin/backup/events`
  (`hooks/use-backup-stream.ts`): the full view on connect and on every state change,
  progress in between. Storage Management (4 s) still polls; it is outside P04 and keeps
  its timer until its work is published as events.

Resolution Center renders its overview in the shared page layout. Tab, filter
and case navigation reuse the displayed snapshot; reload the page to check for
a newer one. Case evidence still comes from the owning records for each request.

Storage Management requests a compact capacity history and keeps the latest
review in full. If either resource or operation read fails, the browser
retries that read and keeps the other response. Live Sync skips historical
coverage. Market Readiness runs each report on demand.

**Page responsibilities (P05).** Data Sync (`/admin/data-sync`) is the everyday
operations page for overview, what needs attention, result recovery, and the
paginated audit log. External Predictions owns the manual settlement control.
It loads scope counts and progress only when opened. Historical reads use
persisted settlements and comparisons. Bulk and history operations sit
in a collapsed Advanced section. Live Sync (`/admin/live-sync`) owns provider
monitoring, request budgets, cooldowns, provider job history and manual provider
fetches. Providers (`/admin/providers`) is the single provider-management section:
Overview summarizes alerts, registered providers and aggregate coverage; Coverage
(`/admin/providers/coverage`) owns cross-provider coverage audits, gap reconciliation
and matchday coverage; Conflicts & Findings, Incidents and Remediation handle PIC
workflows; History (`/admin/providers/history`) owns coverage and integrity operation
history (distinct from per-provider governance decisions on `/admin/providers/[code]`).
Legacy `/admin/provider-coverage` redirects to `/admin/providers/coverage`. Both Live
Sync and Data Sync read the same backend history (`GET /v1/admin/sync-runs/history`)
through `components/sync-audit-log.tsx`. Official Sources (`/admin/data-sync/official-sources`) is
the Data Sync sub-page for the official-source registry: add or discover sources,
admission, schedules, run now, backfill and per-scope history. An open source
(`?open=`) renders first as a server-rendered workspace with link tabs (`tab=`)
and an editor (`edit=1`, optional `prefill=`) whose preview and save are client
islands; onboarding moves behind a disclosure. Its runs also appear in the Data Sync audit log. Market Readiness (`/admin/market-readiness`), Market Threshold Management (`/admin/market-thresholds`), Resolution Center, External Sources, Backup & Recovery and Storage Management keep their own pages.

## 8. Design Reference Notes

The October 2026 design port (fixtures, expanded tabs, performance, external predictions, admin) is implemented; its per-task review, visual and verification reports were retired in favour of the code, tests and Git history.

- `web/ui-designs/matchforge_desktop_fixtures_list_collapsed/screen.png` is not a valid image. Its `code.html` is the reference. Analytics has only `matchforge_analytics/DESIGN.md`.
- Prototype clubs, model versions, checksums and totals are examples. Production renders API values only.
- The Simulation evidence and Diagnostics tabs render explicit unavailable or restricted states because no public API exposes those records (`web/components/expanded-fixture.tsx`). Do not infer values for them.
- The product brief that accompanied the designs is [web/BRIEF.md](../web/BRIEF.md). It describes intent; the API contract and owner decisions decide behaviour.
