# MatchForge — Complete Product & Experience Design Blueprint

**Design destination:** Claude Design (https://claude.ai/design)  
**Version:** 1.0 — target-state design brief, 29 November 2026  
**Product direction:** [GitHub #653](https://github.com/sir-radar/match-forge/issues/653)  
**Frontend baseline:** [main at `286cebe323eae391039753177ccb97297153182e`](https://github.com/sir-radar/match-forge/tree/286cebe323eae391039753177ccb97297153182e/web)  
**Programmes:** Architecture V3 (#513, #402, #557, #572–#575); post-V3 scientific expansion (#651).  
**Audience:** Claude Design, product designers, UX engineers, principal engineers and MatchForge's owner.  
**Purpose:** Produce a coherent, futuristic, responsive end-to-end product design, not just a collection of screens. No implementation, data collection, model fitting, scientific promotion or production release is authorized by this design document.

## Reading guide

- **§0–4:** Master instruction, product vision, capability legend, navigation, design system and interaction rules.
- **§5–6:** Matchday, all nine match-research tabs, competitions, teams, players, managers and historical exploration.
- **§7–9:** Prediction Explorer, all independent market families, External Predictions, simulation, research and performance.
- **§10:** Every Admin route and meaningful subordinate workspace, including future model governance and coverage.
- **§11–12:** Data semantics, shared states, responsive accessibility, and content rules.
- **§13–14:** Screen register, feature preservation and V3/#651 traceability.
- **§15–17:** Prototype acceptance, seven execution batches, sources and limitations.

Start with §0 and Batch 1 in §16; use the remainder as the authoritative specification for design scope and coverage.

---

## 0. MASTER INSTRUCTION TO CLAUDE DESIGN

Act as a senior product designer, UX architect, data-visualization specialist and design-system lead. Redesign MatchForge as a premium professional football intelligence platform that combines the speed of a matchday terminal, the depth of a football research environment, the transparency of a scientific forecasting system and the precision of an operational control center.

**Apply the owner's creative direction throughout every screen:**

> Could you go ahead and elevate the design using best practices that you may know? Let's create better hierarchy and group the elements by relationship. Now it's time to elevate the delight factor a little bit. So take the main primary CTA button and on hovering, let's change the text to something that feels like a win. Fold unimportant content into accordions and base the whole hierarchy on the order of operations. And for any of the nav items we keep, give it an icon for better scannability.

Translate that direction into these mandatory design behaviors:

1. **Elevate visual hierarchy.** Identify the user's most important question and next action for each screen. Make the title, scope, answer, evidence and next action immediately recognizable. Do not make all metrics, cards and buttons visually equal. Group content by football concept, task, source, market, operation or decision—not by whichever API returns it.
2. **Order by the user's workflow.** Matchday: choose scope → scan matches → inspect one → understand → compare. Research: establish context → select forecast and horizon → inspect distribution and evidence → compare → revisit. Operations: see exceptions → inspect scope and evidence → preview safe action → execute if authorized → verify outcome. Where tasks are independent, allow parallel exploration; do not impose unnecessary wizard steps.
3. **Make progressive disclosure useful.** Keep decisive facts, current scope, actionable warnings, reliability, primary navigation, active operations and essential comparisons visible. Put long explanations, advanced filters, technical payloads, historical attempts, identifiers, calculation definitions and nonessential settings into clearly labelled accordions, drawers or detail views. Never hide missing data, restricted states, destructive consequences, model applicability, settlement basis or the reason an action is blocked. Accordions must be keyboard accessible, deep-linkable where relevant, and preserve user context.
4. **Add restrained delight.** The main safe primary CTA may swap its visible copy on hover to an encouraging, outcome-oriented phrase (e.g. `Explore match` → `See the full picture`). Use short transitions, no movement of surrounding layout, no pointer chasing, no distracting pulses. Reserve enough width for both labels. Keep the stable accessible name and action identity; hover text must clarify the same action, not invent success. Provide equivalent meaningful focus/touch behavior, with the normal label always sufficient. Never claim a result occurred before backend confirmation. Destructive, credential, approval, suspension and irreversible actions retain precise labels and explicit confirmations; no gamification. Respect reduced-motion and forced-color preferences.
5. **Give every retained navigation item an appropriate icon and a readable text label.** Use a single outline icon family, e.g. Lucide-style icons, with consistent size/stroke and selected/disabled treatment. Icons assist recognition; they do not replace labels or status. Include primary navigation, Admin subnavigation and meaningful workspace tabs. Avoid arbitrary emoji or ornamental icon clutter.
6. **Make the product feel intelligent, not gimmicky.** Use responsive data visualizations, stable numerical alignment, intelligent empty states, meaningful state transitions and concise context. Avoid casino styling, neon overload, excessive glass effects, huge gradients, 3D chart distortions, large decorative cards and fabricated AI insights. A subtle premium visual language is preferred over novelty.
7. **Protect the existing product.** Every useful existing workflow must have an equivalent in the redesign. Show approved V3 capabilities in the target state; show #651 capabilities as conditional where not scientifically qualified; label entirely new proposals. Do not silently activate unsupported markets, invent model outputs or make private research data public. The visual design is a proposal; do not replace the application's data contracts or remove workflows based on aesthetics.

Create a design system and representative complete screens first; then cover **every route, tab, subview, important interaction and state** specified below. Use the same fictional data and IDs across related screens to demonstrate end-to-end consistency. Design both usable desktop and mobile experiences; include tablet layouts and 320 CSS px reflow. Show actual content, not only attractive shell mockups. Produce a clickable prototype of the critical journeys and a complete screen/state index. If tool limits require batches, use the phased design prompts in §16 and preserve the shared design system and links across batches.

---

## 1. PRODUCT VISION, USERS AND SUCCESS

### 1.1 Vision

MatchForge is a **professional, evidence-led football intelligence, forecasting, research, simulation and decision-support platform**. It should help users find and understand football matches, explore verified evidence, interpret independent probabilistic forecasts, assess historical reliability and investigate predictions without needing to jump between fragmented tools when the relevant data is available in MatchForge.

The product is not a bookmaker, betting slip, affiliate platform, odds-shopping service or promise of winning. Do not introduce wagering CTAs, suggested stakes, profit forecasts or guaranteed outcomes. Existing external predictions are independent source selections; any legitimate external comparison must preserve their own evidence and settlement definitions. Use the term market to describe statistical prediction targets, not financial recommendations. An external no-vig odds benchmark, if ever authorized for research, remains a labelled benchmark and not a wagering experience.

### 1.2 Five interconnected environments

| Environment | Primary job | Design intent |
|---|---|---|
| Football Intelligence | Find, follow and research a match, team, competition or historical event | Fast matchday terminal and consistent football entity navigation |
| Predictive Intelligence | Understand outcome, goals, corners and cards probabilities, risk and limitations | Independent, transparent distribution-first forecasting |
| Research & Simulation | Compare contextual evidence, investigate matchups, explore hypothetical scenarios | Interactive but clearly separate from official predictions |
| Performance & Scientific Intelligence | Understand reliability, cohorts and qualified model performance | Evidence-first scientific reporting, not a winner leaderboard |
| Administrative Command Center | Find and resolve data, model or operational exceptions | Action-first operations with explicit safety and accountability |

These are product domains, not necessarily five applications or five independent page hierarchies. One canonical fixture, one model registry, one source authority, one operational ledger per existing owner; shared UI and deep links make the domains coherent.

### 1.3 Users and permissions

- **Match follower / analyst:** wants fixtures, live scores, trustworthy context, forecast and market details; reads public or locally authorized analytical views.
- **Football researcher:** needs comparisons, historical seasons, team/opponent strength, tactical context, simulation evidence, as-issued forecasts and uncertainty. Advanced descriptive evidence is different from protected scientific access.
- **Data/operations administrator:** needs actionable exceptions, source management, job status, recovery and identity resolution, with precise scope and evidence.
- **Model scientist / authorized operator:** needs qualified dataset manifests, model version/scope, calibration, experiment status and governed lifecycle. Access to protected datasets is not inferred from Admin access.
- **Owner:** needs safe system oversight and authorized decisions where required. Standing policy for automatic deployment and verified automatic official results is retained; do not invent routine manual approvals.

These are proposed task profiles, not a request to implement user accounts or a new authorization scheme. Respect existing local/private access and exact server-side permissions. A disabled or hidden control is not security. Use synthetic sample data only in design prototypes.

### 1.4 Success measures (design acceptance, not invented production SLOs)

Measure whether users can locate a fixture, understand its independent prediction families and data limitations, compare both teams, reach an old forecast, distinguish as-issued vs corrected truth, inspect source consensus, find a specific data exception and safely follow its remediation. Benchmark first usable content and full-section completion separately; evaluate cold/warm, reconnect, partial/error and high-volume fixture days. Measure task completion, error rate, time to decision, navigation continuity, keyboard accessibility, readability, responsive behavior and feature preservation. Set engineering latency budgets from R00/R02 measured workloads rather than arbitrary targets. No accuracy or performance guarantee is made by a design mockup.

---

## 2. SOURCE OF TRUTH AND CAPABILITY LEGEND

### 2.1 Evidence boundary

The pinned frontend tree contains 251 tracked files, 14 page routes (3 public; 11 Admin including retired Approvals), 71 production components, 4 Next route handlers, 7 production hooks, 13 HTML references, 13 screen assets, 2 design guides, 44 Vitest test files and 23 Playwright spec files. Route/component/contract/function inventory and source-level behavior are grounded in the [#653 discovery receipt](https://github.com/sir-radar/match-forge/issues/653#issuecomment-7255333790). This is not a fresh inspection of the live local workstation, execution of the tests, or proof of current deployment. V3 is in progress; #651 is deferred until G4. Refresh the pinned baseline at engineering handoff and reconcile changes.

Use these design annotations (in design-file notes, not permanent user-facing badges everywhere):

| Code | Meaning | How to design |
|---|---|---|
| E | Existing source-grounded workflow | Preserve, simplify or improve without losing functionality; live verification still required |
| V | Approved V3 target requirement | Design the target experience; activation depends on applicable delivery and data/model acceptance |
| S | #651 post-V3 scientific-conditional capability | Design supported, unavailable, blocked, shadow or retained-Champion variants; no activation merely because the design exists |
| P | Proposed product extension under #653 | Prototype as an option; confirm value, scope and contracts before implementation |
| R | Retired/compatibility | Preserve old links or redirect with explanation; do not recreate retired process |

A single page may include E, V, S and P sections. Distinguish actual data, descriptive context, shadow comparison and production-published forecast. Do not show sample/placeholder values as real values, or put provisional screens in navigation as working features.

### 2.2 Priority and conflict rules

Binding owner decisions and #575 acceptance index supersede earlier historical design and research proposals. #572 is the page acceptance baseline; #574 integrates adaptive matchup work; #651 extends residual post-V3 hypotheses and must not duplicate V3. Original `web/BRIEF.md`, HTML and DESIGN.md files represent current/older intent; several HTML actions are not implemented (e.g. public proof log, on-demand recalibration, some exports and simulation audits). Design those only as specifically proposed or authorized capabilities, never as existing controls. Retain the non-wagering policy and scientific distinctions. Do not change existing score/settlement definitions, rating policy or operator authority through UI copy.

---

## 3. INFORMATION ARCHITECTURE AND NAVIGATION

### 3.1 Recommended target navigation (logical, not a mandate for new routes)

Propose a desktop workspace rail with compact icon + label navigation and an optional collapsible secondary rail for the selected environment. Keep an alternative compact top navigation if testing demonstrates better matchday scanning. The default entry is Matchday, not a generic welcome dashboard. On mobile use a compact four/five-item bottom navigation plus an accessible More/workspace sheet where needed; preserve direct paths to Matches, Performance, External Predictions and Admin. The core match research remains an inline expandable workflow with optional canonical deep-link/full-detail mode—not a competing match center. All existing URLs remain reachable or redirect to a compatible equivalent.

| Group / retained item | Suggested outline icon | Destination / role | Status |
|---|---|---|---|
| Football Intelligence | globe | Group heading/workspace switch | P |
| Matchday | calendar-days | `/`; existing Matches | E/V |
| Competitions | trophy | Competition directory and detail, standings/season | V/P |
| Teams | shield | Team directory and detail | V/P |
| Players | users | Qualified player drilldown/directory | V/P |
| Managers | clipboard-list | Manager profiles and career context | V/P |
| Historical Explorer | history | Reuse canonical fixture explorer across dates/editions | V/P |
| Predictive Intelligence | chart-no-axes-combined | Group heading | P |
| Prediction Explorer | filter | Saved/advanced scoped forecast exploration (reuse matchday filtering) | E/V/P |
| Market Intelligence | chart-column | Market family analyses integrated with forecasts | V/S/P |
| Favourite Vulnerability | shield-alert | Risk view/filter/drilldown, not second engine | V/S/P |
| External Predictions | layers | `/predictions` | E/V |
| Research & Simulation | flask-conical | Group heading | P |
| Matchup Research | git-compare-arrows | Existing match workspace and comparisons | E/V |
| Simulation Lab | workflow | Qualified hypothetical scenario view | V/S/P |
| Football Trends | chart-line | Descriptive and qualified cohort analytics | S/P |
| Prediction Failure Analysis | scan-search | Public-safe and restricted diagnosis drilldowns | V/S/P |
| Performance & Science | activity | Group heading | P |
| Forecast Performance | gauge | `/performance`; rating and scientific reliability views | E/V/S |
| Market Reliability | chart-scatter | Performance subview and match market deep links | E/V/S |
| League Specialization | network | Comparable scope/model route evidence | V/S |
| Forecast History | clock-4 | Existing match tab; optional global index | E/V/P |
| Admin Command Center | settings-2 | Admin workspace | E/V/P |
| Operations Overview | layout-dashboard | Proposed cross-owner summary | P |
| Data Sync | database | `/admin/data-sync` | E/V |
| Live Sync | radio | `/admin/live-sync` | E/V |
| Data Coverage Atlas | map | Reuse coverage/readiness projections | V/S/P |
| Resolution Center | list-checks | `/admin/resolution` | E/V |
| Official Sources | badge-check | `/admin/data-sync/official-sources` | E/V |
| External Sources | link | `/admin/external-sources` | E/V |
| Market Readiness | list-filter | `/admin/market-readiness` | E/V |
| Model Health & Learning | brain-circuit | Existing planned Admin model lifecycle integration | V/S |
| Derbies & Rivalries | swords | `/admin/rivalries` | E/V |
| Storage Management | hard-drive | `/admin/storage` | E/V |
| Backup & Recovery | shield-check | `/admin/backup` | E/V |
| Releases | rocket | `/admin/releases` | E/V |
| Approvals | — | `/admin/approvals` compatibility only; not primary nav | R |

Do not expose 30 equal-priority nav items at once. Group by jobs, pin frequently used destinations, and show secondary navigation only where useful. Recommended initial design: Matchday, Predictive Intelligence, Research, Performance, External Predictions (shortcut or nested, not duplicate destinations), Admin. Use breadcrumbs and contextual links for deep entities. A global search/command palette and recent/pinned workspaces are P proposals, not existing features; only show active search if backed by a qualified canonical index with permissions and URL semantics. Do not create fake profile menus, notifications or settings. Persist local view preferences only as convenience, never as authoritative filter state.

### 3.1a Secondary icon vocabulary

Apply these reusable icons to equivalent tabs throughout entity details and other workspaces: Overview `layout-dashboard`; Fixtures & Results `calendar-days`; Standings `list-ordered`; Teams/Squad `users`; Form & Strength `chart-line`; Statistics/Performance `chart-bar`; Lineups & Roles `shirt`; Tactics & Managers `clipboard-list`; H2H/Opponents `git-compare-arrows`; Appearances & Minutes `clock`; Availability & Discipline `shield-alert`; Career & Appointments `briefcase`; Formation & Style `layout-grid`; History/Forecast History `history`; Evidence/Coverage & Rules `badge-check`; Trends `chart-no-axes-combined`; Forecast Reliability `gauge`. Equivalent labels can use the same icons to strengthen learned patterns. Exact icon names may be adapted to the approved library; test readability and avoid icon-only navigation.

### 3.2 Page shell

Header order: identity and current workspace → contextual title/breadcrumb → scope/timezone → relevant search or date navigation → compact state indicator → primary action (if useful). Use one shell and consistent desktop/mobile navigation including External Predictions, while preserving its dense terminal layout. Provide skip link, one main landmark, visible focus, semantic heading order, meaningful active-nav state and accessible menu dismissal. If a date/horizon/season is global to a task, use a clear sticky scope strip, not multiple competing selectors. Make sure sticky bars and bottom sheets do not cover content or keyboard focus.

Distinguish football score freshness from application/SSE connection status, operation status, publication status and source health. A green connection alone is never evidence of a current score. A backup due reminder is an operator alert with link to recovery proof; do not let it block or dominate matchday. International break notice applies only to qualified senior men's calendar/returning-league evidence; dismissible and time-bounded. Use stable deep links for occurrence, competition edition, selected market, forecast revision, open tab, case, source and scope where supported. Preserve browser back/forward, selected date and scroll position; route changes and corrected identities must not open the wrong match.

---

## 4. VISUAL SYSTEM AND INTERACTION RULES

### 4.1 Look and feel

Direction: refined **football intelligence terminal**. A dark analytical theme is the primary concept; consider an accessible light theme as P if desired, not an existing requirement. Retain recognizable MatchForge logo and emerald identity. Use graphite/ink surfaces, subtle layering, bright legible foreground, restrained emerald primary and cool cyan secondary. Existing palette baseline: surface `#0F131C`, lowest `#0A0E17`, container `#1C1F29`, raised `#262A34`, foreground `#DFE2EF`, primary `#4EDEA3`, secondary `#7BD0FF`, warning `#F4C85A`, error `#FFB4AB`. These are starting tokens, not unchangeable colors. Verify contrast after all combinations/hover states; avoid light-on-bright emerald without contrast proof. Use color plus text/shape for state. Home/draw/away colors are a separate semantic palette from success/warning/error, so a home win probability is not a success badge.

Typography: Geist or similarly clear sans for UI, Space Grotesk or a restrained display face for headings, JetBrains Mono/tabular numerals for data and timestamps (existing baseline). Establish a compact but readable scale; body roughly 14–16 px on desktop, dense data 12–14 px when legible, page titles 24–32 px, clear labels and hierarchy. Avoid microtype as the main body. Use 4/8 px spacing rhythm and consistent 6–10 px corners with a restrained border and shadow system. Offer dense/comfortable row spacing if justified; do not sacrifice tap targets (aim 44 px; comply with applicable WCAG minimums). No text or charts inside decorative full-width hero artwork. Football crests/competition marks only when available and permitted; use neutral fallback initials/shapes without fabricated logos.

### 4.2 Component library (design all states)

| Component | Required variants / behavior |
|---|---|
| App shell / workspace rail / mobile nav | expanded/collapsed, active, hover, focus, authorized, unavailable, group accordion, breadcrumb, responsive |
| Scope strip | day stepper, calendar, season/edition, geography hierarchy, team search, timezone, selected chips, clear/reset, saved/view proposal |
| Filter panel | common vs advanced disclosure; range slider and numerical field; native select/combobox; search, multi-filter and applied scope counts |
| Fixture group and row | pre-match/live/HT/final/awaiting/not played/held/FRO; no forecast, partial, stale, score 0–0; favourite and risk labels only if qualified; expand/collapse |
| Match identity and score header | context/venue/round/leg, accepted status, regulation/ET/shootout as separate, canonical link, freshness and score basis |
| Forecast family card / outcome bar | independent model, 1X2, normalized labels, horizon/cutoff, support, route/model ID; compact and expanded; missing not zero |
| Market tile / distribution chart | line/subject/period, probability or bound, count distribution/tail, compare, reliability sample and unavailable reason |
| Score matrix / heatmap | exact cells, overflow, coverage, selected cell, accessible table/text, colorblind-safe legend |
| Context comparison | home/away, season/venue/scope, raw vs adjusted, opponent, sample, observed vs expected, missing resource |
| Event timeline / pitch / lineup | accepted event, timestamp precision, stoppage, revisions, unknown events, expected/confirmed/partial, no invented spatial points |
| Evidence drawer | source, observation/acquisition/acceptance/knowledge times, basis, version, support, role, limitations, links, copy/export only if permitted |
| Scientific chart | reliability curve, sample counts, intervals, benchmark, calibration vs discrimination, comparable scope, small sample, unavailable |
| Dense data table | sticky headers, sortable/filterable when supported, pagination or cursor chunks, row selection, column labels, keyboard scroll, mobile detail row, export if authorized |
| Operation / job card | queue/running/cancelled/succeeded/failed/blocked, progress counts, attempt, checkpoint, next retry, stale lease/reconnect, source/scope, retry/stop when allowed |
| Admin exception card | priority, exact case/obligation scope, evidence/next step, count unit, state, last good, drilldown |
| Review/preview/confirmation | exact target/delta/impact, version, reason, credential only when required, per-item eligibility, confirm, stale preview, partial/failure receipt |
| Resource protection | explicit PROTECTED/REVIEW_REQUIRED/ELIGIBLE, why, dependencies, inventory timestamp, measurement, no action for protected |
| Accordion / disclosure | concise title + count/state, expansion focus, summary remains visible, loading/errors independent; no hidden critical safety |
| Status / alert / toast | concise inline state, persistent unresolved warning, retryable vs terminal, accessible announcement, no false success |
| Skeleton / empty / degraded | preserve geometry and scope, last verified data with timestamp, retry, meaningful no-data vs no-match explanations |

### 4.3 CTA and delight examples

One visually dominant CTA per task surface where a meaningful next action exists. Many pages are read-only; a good default action may be `Explore match`, `Compare markets` or `Inspect evidence` rather than a fabricated create button. Subordinate actions use secondary/quiet styles. Hover copy examples (prototype suggestions; final labels should be tested):

| Primary action | Optional hover copy | Rule |
|---|---|---|
| Explore match | See the full picture | Opens existing match research |
| Explore markets | Find the insight | Opens qualified market workspace |
| Compare forecasts | See what changed | Selects or compares immutable revisions |
| View reliability | Know the evidence | Navigates to exact cohort |
| Explore matchup | Go deeper into the game | Descriptive research only |
| View scenario | See the possibilities | Conditional, never prediction guarantee |
| Find data gaps | Know what needs attention | Read-only coverage drilldown |
| Review case | Get to the evidence | Read-only or preview step |
| Check readiness | Know what's ready | Diagnostic only |
| Preview recovery | See the recovery plan | Preview only, if safe and same meaning |

Keep `Run sync`, `Stop operation`, `Apply correction`, `Confirm settlement`, `Delete`, `Purge`, `Restore`, `Promote`, `Suspend`, `Approve`, `Clear cache` and any governed decision semantically stable. No celebratory hover copy on destructive or scientifically sensitive controls. For asynchronous actions, after confirmed admission show `Queued`/`Running` with exact scope; after actual success show `Completed`/receipt and next step; failure/partial must remain explicit. Button swap uses opacity/transform over ~120–180 ms, stable width/height and focus; no content jumps. Touch sees a correct default label. Use minimal progress transitions, row highlight on verified updates, subtle chart/selection emphasis and meaningful empty-state guidance. Do not animate constantly changing live values or flash entire tables. Respect reduced motion.

### 4.4 Data visualization and scientific honesty

- Show probabilities as % with a suitable consistent precision; exact values and definitions available in details. Use tabular numerals, full denominator, intervals/sample sizes where supplied. Probability is not confidence, calibration, model quality, or betting value. No fixed probability threshold implying safety. No unsupported accuracy/rank claim.
- Use stacked bar for complete normalized 1X2, distribution histograms/PMFs for counts, monotone threshold curves, score heatmap with overflow mass, timeline for accepted match events, side-by-side comparative tables for form, strength and lineup, small multiples for comparable market cohorts, reliability curve with diagonal/counts/intervals, clear benchmark and scope labels. Never use arbitrary 3D or hidden axes. Accessible data alternative for charts, exact counts in tooltips and accessible labels.
- Distinguish observed provider xG/xGA/npxG/xGOT from model expected goal intensity λ, actual scores from forecast scores, observed facts from reconstructed estimates, actual live prefix from simulated branch, current corrected context from information known at issuance. Data absence and actual zero must look different. Avoid false precision when data is uncertain.
- Cross-family outcomes, goals, corners and cards are independent unless a separately qualified joint model is explicitly registered. No multiplying marginals or presenting an unsupported combined probability. An independent outcome vector and a goal-derived diagnostic vector may disagree; show this honestly and only compare matched scope/basis/horizon/cutoff. No automatic recalibration or forced convergence from a UI action or one wrong prediction.

---
