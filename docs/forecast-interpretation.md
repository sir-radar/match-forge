# Forecast interpretation and market coverage

Status: Phases 0–4 implemented on branch `ft/forecast-interpretation-markets` (2026-11-15); Phases 5–6 are a gated backlog. Not deployed.

This document covers how MatchForge turns a published MVP forecast into a plain
reading and into football market selections, which markets it can and cannot
support, and why. It does not change the champion model, its artifacts or any
publication gate.

Owners of the facts used here: the forecast row in `football.product_forecasts`,
the score-product code in `python/football/src/football/forecasting/`, the market
catalogue (`market_catalogue.py`) and readiness diagnostics
(`product/market_capabilities.py`), and [docs/project-status.json](project-status.json).

## 1. Current state (Phase 0 audit)

Audited against `main` at `8b7b363` and a full copy of the operating database
taken on 2026-11-14 (read-only `pg_dump`; the copy runs in an isolated worktree
database).

### What is actually produced

| Question | Finding |
| --- | --- |
| Distributions produced in production | One: the MVP champion `transferable-rolling-goals-poisson-v1-rolling10-v2` (artifact `e856dedf…`). Independent Poisson goals from each team's last 10 qualified matches (goals for and against, any venue) plus home and away intercepts. `beta_xg_for` is 0, so xG is not used. 22,319 immutable forecasts over 5,059 fixtures: 21,789 `compact-buckets-v2`, 530 legacy (`transferable-rolling-goals-poisson-v1`). |
| Score-matrix representations | 6×6 grid per forecast: goals 0–4 exact and a `5+` bucket per side. `compact-buckets-v2` stores labels and bucket kinds; `legacy-compact-index-v1` implies `5` = `5+` for champion algorithms only (`public_analytics.score_cells`). No exact unbounded grid is stored. |
| Published scalar probabilities | `home`, `draw`, `away` (Skellam, exact), `btts_yes`, `home_clean_sheet`, `away_clean_sheet`, `total_over_1_5`, `total_over_2_5`, `total_under_2_5`, `total_under_3_5` (the last two missing on 39 early rows). |
| Calculated but not exposed | `forecasting.products.score_products` already computes double chance, draw no bet, winning margin, result+BTTS, Asian and European handicaps, totals and ranges, but only for exact grids. It refuses censored grids (`UNSUPPORTED_CENSORED_SUPPORT`), which is every production forecast. |
| Research/diagnostic only | `score_products` is called only by `forecasting/multimodel_cli.py`. `forecasting/explanation.py` (`build_forecast_explanation`) has no production caller; its `LEAGUE_H2H_*_EDGE` driver codes would contradict the MVP decision `h2h_model_weight: 0` if they were ever shown for this model. Corner count models (`forecasting/corner.py`) are research only. |
| Market eligibility | `market_capabilities.assess_market` is diagnostic (`authoritative: false`). Project status records 0 qualified market labels (53 `DATA_COLLECTION_REQUIRED`, 14 `INSUFFICIENT_PLAYER_DATA`). Public probabilities are published under the MVP owner decision (`MVP_OWNER_AUTHORIZED`), not under per-market qualification. |
| Frontend-hardcoded interpretation | `expanded-fixture.tsx` built its own prose in React (`MatchInterpretation`, `edgeLabel`, `goalTotalReading`), computed `BTTS No = 1 − yes`, and showed a fixed "unsupported" sentence. |
| Explanation reason codes | None reach production. For the champion the real inputs are only goal-for and goal-against rates; rest, rating, H2H and form-quality codes in `explanation.py` describe research snapshots, not this model. |
| Missing distributions | No half-time or second-half scores, no ordered goal events, no corner, card, team-statistic or player models are qualified. Sequence, period, live and knockout markets cannot be derived from a final-score grid. |
| API sufficiency | `GET /v1/fixtures/{id}/forecasts/{forecast_id}` returns the grid and scalars, enough to derive score markets, but derivation would have had to happen in React. No endpoint carried interpretation, bounds or coverage. |
| Obsolete assumptions | The design reference shows a bivariate Poisson with covariance and a Dixon–Coles adjustment; production uses neither. `web/BRIEF.md` proposes a capabilities endpoint and Rust-validated publication; neither is live (`rust_simulation_authorized` is `false`). The brief forbids odds and wagering, which this work keeps. |

### Capability matrix

| Capability | Code | Runtime status | Source | Public | Limitation | Treatment |
| --- | --- | --- | --- | --- | --- | --- |
| 1X2, BTTS, clean sheets, O/U 1.5/2.5/3.5 | `product/sync_forecasts.py` | Running | Champion forecast | Yes | Single model | Keep; reuse as published values |
| Score grid | `product/domain.py` | Running | Champion forecast | Yes | `5+` buckets | Keep; derive with bounds |
| Derived goal products | `forecasting/products.py` | Research CLI only | Exact grids | No | Rejects censored grids | Reuse its settlement rules in a censored-aware projector |
| Forecast explanation | `forecasting/explanation.py` | Unused | Research snapshots | No | H2H/rest codes not model inputs | Do not expose; replaced by verified evidence |
| Market catalogue | `forecasting/market_catalogue.py` | Used by readiness report | Static | Admin | Statistical targets only | Extend with new score markets |
| Market readiness | `product/market_capabilities.py`, Admin Market Readiness | Running on demand | Coverage + registrations | Admin | Diagnostic | Keep as the blocker owner |
| Performance | `product/public_analytics.py` | Running (read reports) | Settled forecasts | Yes | 1X2/BTTS/O2.5 only | Extend with per-market calibration (Phase 4) |
| Public read reports | `product/public_reports.py`, `product_read_reports` | Running | SQL source functions | Yes | — | Reuse for interpretations |

### Bookmaker reference audit

SportyBet's public site renders client-side. Through a browser, the Bet Builder
help and Terms & Conditions were readable; per-market settlement pages were not
published as help text. Verified rules that matter here:

- Bet Builder allows up to 8 selections from one fixture; every selection must win.
- A Bet Builder bet is void if any selection is void or pushed, or if a named player does not start.
- Related-contingency combinations are accepted only as Bet Builder or as a defined market (for example 1X2 and Over/Under 2.5).
- Results are settled on the day of the event; later changes are not recognised.

Market names in the inventory below follow common SportyBet and industry usage
(1X2, GG/NG, Multigoals, 1UP/2UP, Home No Bet). Because rule texts per market are
not published, every entry stays `sportsbook_equivalence: UNVERIFIED`.

## 2. Market coverage inventory

The inventory lives in code, `python/football/src/football/product/market_coverage.py`
(`market-coverage-v1`), and is validated by tests: every entry points either at a
projected score market or at a catalogue target, or carries an existing
`MarketStatus` and a public reason. The table below is generated from it.

Priority: `now` is published from the score distribution; 1–9 orders later
research by data readiness and modelling feasibility (1 = period scores first).

| Family | Market (aliases) | Scope | MatchForge owner | Status | Blocker / requirement | Priority |
| --- | --- | --- | --- | --- | --- | --- |
| A. Full-time result | Match result (Full time result, 3-way, Home/Draw/Away) | REGULATION_90 | `RESULT_1X2` projection | Projected | — | now |
| A. Full-time result | Double chance (1X, X2, 12) | REGULATION_90 | `DOUBLE_CHANCE` projection | Projected | — | now |
| A. Full-time result | Draw no bet (DNB) | REGULATION_90 | `DRAW_NO_BET` projection | Projected | — | now |
| A. Full-time result | Home no bet | REGULATION_90 | `HOME_NO_BET` projection | Projected | — | now |
| A. Full-time result | Away no bet | REGULATION_90 | `AWAY_NO_BET` projection | Projected | — | now |
| A. Full-time result | European handicap (3-way handicap, Handicap) | REGULATION_90 | `EUROPEAN_GOAL_HANDICAP` projection | Projected | — | now |
| A. Full-time result | Asian handicap (AH, Goal line handicap) | REGULATION_90 | `ASIAN_GOAL_HANDICAP` projection | Projected | — | now |
| A. Full-time result | Winning margin | REGULATION_90 | `WINNING_MARGIN` projection | Projected | — | now |
| A. Full-time result | Win to nil (Home win to nil, Away win to nil) | REGULATION_90 | `WIN_TO_NIL` projection | Projected | — | now |
| A. Full-time result | 1UP (early payout at one-goal lead) (1UP) | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| A. Full-time result | 2UP (early payout at two-goal lead) (2UP) | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| A. Full-time result | Never behind (Win from behind, Comeback) | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| A. Full-time result | To qualify / advance (To advance) | TIE_RESOLUTION | not catalogued | `RESEARCH_REQUIRED` | `KNOCKOUT_MODEL` | 7 |
| B. Total and team goals | Over/Under (Total goals, O/U, Goal line) | REGULATION_90 | `TOTAL_GOALS` projection | Projected | — | now |
| B. Total and team goals | Exact goals (Total goals exact) | REGULATION_90 | `EXACT_TOTAL_GOALS` projection | Projected | — | now |
| B. Total and team goals | Multigoals (Total goal range, Goal range) | REGULATION_90 | `GOAL_RANGE` projection | Projected | — | now |
| B. Total and team goals | Home/Away over/under (Team total) | REGULATION_90 | `TEAM_GOALS` projection | Projected | — | now |
| B. Total and team goals | Home/Away exact goals | REGULATION_90 | `TEAM_EXACT_GOALS` projection | Projected | — | now |
| B. Total and team goals | Home/Away multigoals (Team goal range) | REGULATION_90 | `TEAM_GOAL_RANGE` projection | Projected | — | now |
| B. Total and team goals | Odd/Even goals | REGULATION_90 | `ODD_EVEN_GOALS` projection | Projected | — | now |
| B. Total and team goals | Clean sheet | REGULATION_90 | `CLEAN_SHEET` projection | Projected | — | now |
| B. Total and team goals | Team to score (Home to score, Away to score) | REGULATION_90 | `TEAM_TO_SCORE` projection | Projected | — | now |
| B. Total and team goals | Both teams to score (GG/NG, Goal/No goal) | REGULATION_90 | `BTTS` projection | Projected | — | now |
| B. Total and team goals | Only home / only away / both / neither to score | REGULATION_90 | `SCORING_TEAMS` projection | Projected | — | now |
| B. Total and team goals | First team to score (First goal) | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| B. Total and team goals | Last team to score (Last goal) | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| C. Correct scores and goal differences | Correct score (Exact score, Any other score) | REGULATION_90 | `CORRECT_SCORE` projection | Projected | — | now |
| C. Correct scores and goal differences | Goal difference (Draw scorelines) | REGULATION_90 | `WINNING_MARGIN` projection | Projected | — | now |
| C. Correct scores and goal differences | Multiscores (Score groups) | REGULATION_90 | not catalogued | `SEMANTIC_MISMATCH` | `GROUPING_UNVERIFIED` | 2 |
| D. Combined result and goal markets | 1X2 & Over/Under (Result and total) | REGULATION_90 | `RESULT_GOALS` projection | Projected | — | now |
| D. Combined result and goal markets | 1X2 & GG/NG (Result and both teams to score) | REGULATION_90 | `RESULT_BTTS` projection | Projected | — | now |
| D. Combined result and goal markets | Double chance & Over/Under | REGULATION_90 | `DOUBLE_CHANCE_GOALS` projection | Projected | — | now |
| D. Combined result and goal markets | Double chance & GG/NG | REGULATION_90 | `DOUBLE_CHANCE_BTTS` projection | Projected | — | now |
| D. Combined result and goal markets | Over/Under & GG/NG | REGULATION_90 | `GOALS_BTTS` projection | Projected | — | now |
| D. Combined result and goal markets | 1X2 or Over/Under | REGULATION_90 | `RESULT_OR_GOALS` projection | Projected | — | now |
| D. Combined result and goal markets | 1X2 or GG/NG | REGULATION_90 | `RESULT_OR_BTTS` projection | Projected | — | now |
| D. Combined result and goal markets | 1X2 & exact goals | REGULATION_90 | not catalogued | `SEMANTIC_MISMATCH` | `GROUPING_UNVERIFIED` | 2 |
| E. Match periods | First-half result (Half-time 1X2) | FIRST_HALF | `FIRST_HALF_RESULT` catalogue target | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | Second-half result | SECOND_HALF | `SECOND_HALF_RESULT` catalogue target | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | Half-time/Full-time (HT/FT) | REGULATION_90 | `HT_FT` catalogue target | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | First/second-half double chance | FIRST_HALF | not catalogued | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | First/second-half over/under | FIRST_HALF | `FIRST_HALF_TOTALS` catalogue target | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | First/second-half team goals | FIRST_HALF | not catalogued | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | First/second-half GG/NG | FIRST_HALF | `FIRST_HALF_BTTS` catalogue target | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | Team to score in both halves | REGULATION_90 | not catalogued | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | Team to win either/both halves | REGULATION_90 | not catalogued | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | Both halves over/under | REGULATION_90 | not catalogued | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | Highest scoring half | REGULATION_90 | `HIGHEST_SCORING_HALF` catalogue target | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | Half-time correct score | FIRST_HALF | not catalogued | `DATA_COLLECTION_REQUIRED` | `PERIOD_MODEL` | 1 |
| E. Match periods | Goals in a time interval (10-minute goals) | REGULATION_90 | `SCORING_INTERVALS` catalogue target | `DATA_COLLECTION_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| F. Goal timing and sequence | First goal / first team to score | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| F. Goal timing and sequence | Next goal | LIVE | not catalogued | `RESEARCH_REQUIRED` | `LIVE_MODEL` | 8 |
| F. Goal timing and sequence | Nth goal | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| F. Goal timing and sequence | Goal before/after minute (Early goal) | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| F. Goal timing and sequence | Team to score first and win | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| G. Corners | Total corners over/under | REGULATION_90 | `CORNERS_TOTAL` catalogue target | `RESEARCH_REQUIRED` | `CORNER_MODEL` | 2 |
| G. Corners | Team corners | REGULATION_90 | `CORNERS_TEAM` catalogue target | `RESEARCH_REQUIRED` | `CORNER_MODEL` | 2 |
| G. Corners | Corner handicap | REGULATION_90 | `CORNERS_HANDICAP` catalogue target | `RESEARCH_REQUIRED` | `CORNER_MODEL` | 2 |
| G. Corners | Corner 1X2 / most corners | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `CORNER_MODEL` | 2 |
| G. Corners | Corner range / exact corners | REGULATION_90 | `CORNERS_RANGE` catalogue target | `RESEARCH_REQUIRED` | `CORNER_MODEL` | 2 |
| G. Corners | Odd/even corners | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `CORNER_MODEL` | 2 |
| G. Corners | First/second-half corners | REGULATION_90 | `CORNERS_FIRST_HALF` catalogue target | `RESEARCH_REQUIRED` | `CORNER_MODEL` | 2 |
| G. Corners | First/last/Nth corner and race to X | REGULATION_90 | `CORNER_RACE` catalogue target | `RESEARCH_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| H. Cards and discipline | Total cards / bookings | REGULATION_90 | `CARDS_TOTAL` catalogue target | `DATA_COLLECTION_REQUIRED` | `CARD_MODEL` | 3 |
| H. Cards and discipline | Team cards | REGULATION_90 | `CARDS_TEAM` catalogue target | `DATA_COLLECTION_REQUIRED` | `CARD_MODEL` | 3 |
| H. Cards and discipline | Booking points | REGULATION_90 | `CARD_POINTS` catalogue target | `DATA_COLLECTION_REQUIRED` | `CARD_MODEL` | 3 |
| H. Cards and discipline | Card handicap | REGULATION_90 | `CARDS_HANDICAP` catalogue target | `DATA_COLLECTION_REQUIRED` | `CARD_MODEL` | 3 |
| H. Cards and discipline | Red card in match | REGULATION_90 | `RED_CARDS` catalogue target | `DATA_COLLECTION_REQUIRED` | `CARD_MODEL` | 3 |
| H. Cards and discipline | First/last card | REGULATION_90 | not catalogued | `DATA_COLLECTION_REQUIRED` | `SEQUENCE_MODEL` | 6 |
| H. Cards and discipline | Player to be carded | REGULATION_90 | `PLAYER_CARDS` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| I. Team match statistics | Team shots | REGULATION_90 | `TEAM_SHOTS` catalogue target | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Team shots on target | REGULATION_90 | `TEAM_SHOTS_ON_TARGET` catalogue target | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Team fouls | REGULATION_90 | `TEAM_FOULS` catalogue target | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Team offsides | REGULATION_90 | `TEAM_OFFSIDES` catalogue target | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Team goalkeeper saves | REGULATION_90 | `TEAM_SAVES` catalogue target | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Team tackles | REGULATION_90 | `TEAM_TACKLES` catalogue target | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Team throw-ins | REGULATION_90 | `TEAM_THROW_INS` catalogue target | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Team goal kicks | REGULATION_90 | `TEAM_GOAL_KICKS` catalogue target | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Team woodwork | REGULATION_90 | `TEAM_WOODWORK` catalogue target | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Team passes | REGULATION_90 | not catalogued | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| I. Team match statistics | Penalty awarded | REGULATION_90 | not catalogued | `DATA_COLLECTION_REQUIRED` | `TEAM_STAT_MODEL` | 4 |
| J. Player markets | Anytime goalscorer | REGULATION_90 | `ANYTIME_SCORER` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | First/last goalscorer | REGULATION_90 | `FIRST_SCORER` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | Player goals | REGULATION_90 | `PLAYER_GOALS` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | Player shots | REGULATION_90 | `PLAYER_SHOTS` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | Player shots on target | REGULATION_90 | `PLAYER_SHOTS_ON_TARGET` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | Player assists | REGULATION_90 | `PLAYER_ASSISTS` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | Player passes | REGULATION_90 | `PLAYER_PASSES` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | Player tackles | REGULATION_90 | `PLAYER_TACKLES` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | Player fouls | REGULATION_90 | `PLAYER_FOULS` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | Player offsides | REGULATION_90 | not catalogued | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| J. Player markets | Goalkeeper saves | REGULATION_90 | `GOALKEEPER_SAVES` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `PLAYER_MODEL` | 5 |
| K. Extra time, knockout and live | Extra-time result | EXTRA_TIME | not catalogued | `RESEARCH_REQUIRED` | `KNOCKOUT_MODEL` | 7 |
| K. Extra time, knockout and live | Penalty shootout winner | PENALTY_SHOOTOUT | not catalogued | `RESEARCH_REQUIRED` | `KNOCKOUT_MODEL` | 7 |
| K. Extra time, knockout and live | Rest of match result | LIVE | not catalogued | `RESEARCH_REQUIRED` | `LIVE_MODEL` | 8 |
| K. Extra time, knockout and live | In-play goals and handicaps | LIVE | not catalogued | `RESEARCH_REQUIRED` | `LIVE_MODEL` | 8 |
| K. Extra time, knockout and live | Next corner / next card | LIVE | not catalogued | `RESEARCH_REQUIRED` | `LIVE_MODEL` | 8 |
| L. Same-game combinations | Goals & corners | REGULATION_90 | `GOALS_CORNERS` catalogue target | `RESEARCH_REQUIRED` | `CROSS_FAMILY_JOINT` | 9 |
| L. Same-game combinations | Goals & cards | REGULATION_90 | `GOALS_CARDS` catalogue target | `RESEARCH_REQUIRED` | `CROSS_FAMILY_JOINT` | 9 |
| L. Same-game combinations | Result & goalscorer | REGULATION_90 | `TEAM_PLAYER` catalogue target | `INSUFFICIENT_PLAYER_DATA` | `CROSS_FAMILY_JOINT` | 9 |
| L. Same-game combinations | Bet Builder (any same-game combination) | REGULATION_90 | not catalogued | `RESEARCH_REQUIRED` | `CROSS_FAMILY_JOINT` | 9 |

## 3. Design

### Responsibilities and owners

| Responsibility | Owner |
| --- | --- |
| Market meaning and parameters | `market_catalogue.MarketDefinition` (extended with 14 score markets) |
| Data and history qualification, readiness | `market_capabilities.assess_market`, Data Status, Resolution Center |
| Model capability and publication | Model registry and the MVP owner decision; unchanged |
| Mathematical projection | `forecasting/market_projection.py` (`score-market-projection-v1`), reusing `products.settlement` |
| Bookmaker equivalence and aliases | `product/market_coverage.py` (`market-coverage-v1`) |
| Human-readable interpretation | `product/forecast_interpretation.py` (`forecast-interpretation-v1`) |
| Storage and serving | `product_read_reports` (`INTERPRETATION` kind) and `GET /v1/fixtures/{fixture_id}/forecasts/{forecast_id}/interpretation` |
| Presentation | `web/components/market-explorer.tsx`; renders backend values only |
| Historical reliability | `public_analytics.performance_report` (Phase 4) |

### Data flow

1. The forecast publisher inserts an immutable forecast. A trigger queues an
   `INTERPRETATION` read report for that forecast id.
2. The scheduled public-report worker reads `public_interpretation_source(forecast_id)`:
   the forecast row plus the eligible history of both teams at the forecast's
   knowledge cutoff (`product_eligible_team_history_at`).
3. Python rebuilds the forecast's predictive-input hash from that history. Only
   if it matches are input statements produced; only if the model artifact file
   matches the forecast's `model_artifact_sha256` and reproduces its expected
   goals is the arithmetic breakdown produced.
4. The projector evaluates every market rule over the stored score cells. A
   `5+` cell adds to a selection's lower bound only when every score inside it
   settles the same way; otherwise it widens the upper bound. Published scalars
   (and sums of disjoint published outcomes such as double chance) replace grid
   bounds only after a consistency check; a contradiction fails the report.
5. The record is stored once with its input manifest, code commit and lockfile
   hash. Go checks the checksum and identity and returns it unchanged. A stored
   forecast whose grid is incomplete or contradicts its published values gets a
   record with `distribution_status: INVALID`, a plain explanation and no
   markets; it is not retried or repaired.
6. The web app fetches the interpretation for the forecast id it already shows,
   so the hero numbers and the explorer always describe the same revision.

New forecast revisions get their own record. Old records are never changed.
Filters and line choices are client-side over the stored record; they never
trigger model work.

### Extending to a new market family

Add a `MarketDefinition`, an inventory entry and, once a model is approved, a
projection over that model's distribution. Score markets need only a settlement
rule in `market_projection.py`. Other families need their own distribution and
publication decision first; the inventory entry moves from its blocker status to
a projection only then.

## 4. Policy on bookmaker prices

`web/BRIEF.md` forbids odds, betting slips and wagering calls to action. This
work keeps that rule: no prices are fetched, stored or shown, and the UI states
that a probability is not betting value. Comparing model probabilities with
licensed prices (implied probability, overround, push-aware expected value,
staleness) would be a separate capability needing its own owner decision and
licensed data; it is listed in the backlog, not built.

## 5. Risk register

| Risk | Control |
| --- | --- |
| Treating `5+` as exact or dropping tail mass | Bounds per settlement; tests compare with a 40×40 exact grid |
| Inventing joint probabilities by multiplying marginals | All combined markets are sums over one score grid; a test checks the joint differs from the product |
| Text claiming an input the model did not use | Input statements only after the input hash re-verifies; H2H, standings, injuries, lineups and rest are listed as not used |
| Interpretation drifting from published numbers | Published values win only when inside grid bounds; otherwise the report fails |
| Storage growth | About 110 KB per record before TOAST compression; one per forecast |
| Slow source query | Team-scoped history function: 0.13 s per record on the operating copy (was 4.5 s with the unscoped function) |
| Sportsbook rule differences | Equivalence stays `UNVERIFIED`; no selection is presented as a bookmaker market |

## 6. Mathematical validation

Code: `python/football/tests/test_market_projection.py`,
`test_market_coverage.py`, `test_forecast_interpretation.py`,
`test_market_reliability.py`.

| Check | Evidence |
| --- | --- |
| 1X2 sums to 1; double chance and draw no bet equal sums of published 1X2 | Unit identities; 0 violations over 768 records from the operating copy |
| BTTS, clean-sheet, team-to-score and total complements | Unit identities to 1e-9 |
| Correct-score, winning-margin, exact-total and scoring-teams partitions | Sum of lower bounds ≤ 1 ≤ sum of upper bounds; 0 violations over 768 records |
| Asian quarter and whole lines | Quarter line gives a half-loss share bounded around P(draw); whole line pushes exactly on the matching total |
| AND versus OR | AND never exceeds either condition; OR equals P(A)+P(B)−P(A and B); the joint differs from the product of marginals |
| Censored `5+` | Never reported as an exact score; bounds always contain the value from a 40×40 uncensored grid of the same model |
| Golden comparison | On an exact grid the projector matches `score_products` to 1e-12 for handicaps, quarter totals and ranges |
| Invalid input | Non-finite, negative, unnormalised and duplicate cells rejected; a published value outside its grid bounds fails the record |
| Enumeration bound | Widening the censored enumeration fourfold changes no result; every parameter is within the proven bound |
| Property test | 60 random censored grids keep bounds ordered and settlement sums consistent |
| Settlement meaning (P06-02) | `test_market_semantics.py`: for every score 0–12 × 0–12, each external selection settles exactly as the score-product rule for the same line (strict half-goal lines, so no push or split); 1X2 partitions, double chance and over/under complements hold; only `REGULATION_90` scores settle; unsupported lines stay pending |
| Missing is not zero (P06-02) | Double chance with a missing 1X2 probability is `UNABLE_TO_EVALUATE`; it was previously summed as zero and could read as disagreement |
| Unavailable models (P06-02) | `test_runtime_models.py`: a missing artifact cannot form a registry, a corrupt one fails its checksum, a retired one is `DISABLED`; no other model stands in |
| Standings meaning (P06-02) | Standings rows carry `source_provider`, `basis` and `rules`; a table calculated from results is `DEFAULT_POINTS_UNVERIFIED_RULES` (3-1-0, goal difference, goals scored; no deductions, head-to-head, splits or play-offs), so it is a partial table, not the competition's official one |

On the operating copy (768 records): 59.3% of selections are exact; the 99th
percentile interval width is 4.1 points. Wide intervals come from odd/even goals
(median 4.8 points) and totals above 4.5 on high-scoring forecasts (up to 20.4
points when about a fifth of the forecast lies in `5+` cells). Those are shown as
ranges, never as a single number.

Interpretation checks: every number in every statement is traced to the values
stored with it; H2H, standings, injuries, lineups and causal words never appear;
changed history withholds input statements; a wrong artifact withholds the
arithmetic breakdown; output is byte-identical for the same forecast. On the
operating copy 766 of 768 records re-verified inputs and arithmetic; 2 could not
be reproduced and show the reduced reading.

## 7. User experience verification

- Unit (Vitest): `market-explorer.test.tsx` (contract parsing, statements,
  ranking caveat, family filter, alias search, goal-line, handicap and team
  selectors, threshold, comparison, unavailable list, lazy reliability, pending
  states) and `fixture-explorer.test.tsx` (same forecast id, pending and error
  states, no extra forecast requests).
- Browser (Playwright, desktop 1440 px and iPhone 13): `e2e/fixtures.spec.ts`
  "market explorer explains the forecast and its markets accessibly" checks the
  reading, alias search, unavailable list, axe with no violations, no console
  errors and no horizontal scroll. Screenshots are written to
  `web/test-results/{desktop,mobile}-market-explorer.png`.
- Manual run against the operating copy: pending state with retry, then the
  stored reading and market list for a real fixture.

Rendering: the fixture list and expanded panel were already client components
loaded on expansion; the interpretation is computed and stored on the server and
only rendered in the browser. Server-rendering an expanded panel would need the
expanded fixture in the URL, which is outside this change.

## 8. Model and data backlog

Each item needs its own authorization; none is started here.

| ID | Item | Needs |
| --- | --- | --- |
| FI-01 | Store exact goals beyond 4 in future forecasts (new `score_matrix_version`) so odd/even and high totals become exact | Publisher change for new forecasts only; old forecasts stay as published |
| FI-02 | Period scores: qualify half-time and second-half scores from providers | Field coverage and score-basis qualification via the existing eligibility owners |
| FI-03 | Period model (first/second half, HT/FT) | FI-02, a joint period distribution, walk-forward evaluation, publication decision |
| FI-04 | Corner count model | Qualified corner history, NB/Poisson research reuse, evaluation, publication decision |
| FI-05 | Card model and counting rule | Card-event qualification, booking-point rule, evaluation |
| FI-06 | Team statistic models (shots, fouls, saves…) | Source definition agreement per statistic, count models |
| FI-07 | Player markets | Canonical player identity, membership, expected minutes, nonappearance rules |
| FI-08 | Goal sequence model (first goal, 1UP/2UP, timing) | Qualified ordered goal events |
| FI-09 | Knockout and live models | Extra-time and shootout data; a live state model |
| FI-10 | Cross-family joint models | Evidence of dependence between goals, corners, cards and players |
| FI-11 | Pooled, governed market evaluation | Per-competition samples are all under 50 today; a pooled walk-forward evaluation under the evaluation policy |
| FI-12 | Bookmaker equivalence checks | Rule-by-rule comparison per market; SportyBet publishes no per-market rules as text |
| FI-13 | Optional licensed price comparison | Separate owner decision; licensed data; push-aware expected value |
| FI-14 | Retire or rewrite `forecasting/explanation.py` | Its H2H and rest codes do not describe the champion |

Phase 6 (continuous improvement): new families enter through the extension path
in section 3. Reliability reports refresh with performance reports, so drift is
visible per competition as forecasts settle. Retraining never edits an old
forecast or its interpretation; a new forecast gets a new record.

## 9. Compatibility and regression

- Python: `make check` runs the full non-integration suite (about 2,550 tests).
  `test_pitchapi_rust_adapters.py::test_adapter_stops_waiting_for_a_hung_executable`
  is timing-dependent here: it failed in isolation on this branch and on
  unmodified `main`, and passed inside `make check`. This work does not touch it.
- Integration (throwaway database): public reports (40), external predictions
  and forecast worklist (45), market capability report, product analytics and
  worker publication fencing pass.
- Go: `go vet` and `go test ./internal/app` pass, including new endpoint tests.
- Web: lint (one existing warning), type check, 291+ unit tests and the fixture
  Playwright suite (27 cases, desktop and mobile) pass; production build succeeds.
- The frozen performance report is unchanged (its reference test still passes);
  reliability is a separate report kind.
- External predictions: ingestion, association, settlement and
  `selection_agreement` are untouched; nothing new depends on them or they on it.
- Forecast rows, artifacts and model governance are untouched; interpretations
  and reliability are new immutable read reports.
- Migrations were applied, rolled back and re-applied on the isolated copy.

## 10. Rollout and rollback

Deploy order: migrations `202611160100` and `202611160200`, then the Python
worker, the Go API and the web app. The migration queues one interpretation per
fixture's current forecast (5,059 on the operating copy) and one reliability
report per competition with forecasts (375). The existing public-report worker
drains them in its normal batches; each interpretation takes about 0.13 s and
about 21 KB after compression (about 110 MB in total).

Verify after deploy: interpretation work drains with no `PUBLIC_REPORT_FAILED`
rows; the endpoint returns `AVAILABLE` for an upcoming fixture; the Markets tab
shows the explorer; the performance and external-prediction pages are unchanged.

Rollback: revert the web app to restore the previous panel (the API additions
are unused by it); revert the API and worker. The `Down` migrations refuse to run
once immutable reports exist, matching the other read-report migrations, so the
schema rolls forward; the extra report kinds are harmless to older code.

## 11. Coverage summary

| Family | Researched | Existing code found | Implemented | Tested | Evaluated | Publishable | Public | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A. Result | Yes | `score_products` (exact grids only) | Projected incl. DNB, no-bet, handicaps, margin, win to nil | Yes | Reliability for 1X2 and double chance; samples insufficient | Derived from the published distribution | Yes | FI-11, FI-12 |
| B. Totals and team goals | Yes | Same | Projected incl. exact, ranges, odd/even, team markets | Yes | Over 1.5/2.5/3.5, BTTS, clean sheets; insufficient | Same | Yes | FI-01, FI-11 |
| C. Correct score | Yes | Score grid | Projected 0–4 plus "any other" by result | Yes | Existing exact/top-3 score rates | Same | Yes | Multiscores need FI-12 |
| D. Combined | Yes | `result_btts`, `result_totals` | AND and OR over one grid | Yes | Not yet | Same | Yes | FI-11 |
| E. Periods | Yes | Catalogue targets | No | Catalogue | No | No | Explained | FI-02, FI-03 |
| F. Sequence | Yes | Catalogue `SCORING_INTERVALS` | No | Catalogue | No | No | Explained | FI-08 |
| G. Corners | Yes | Research models | No | Catalogue | No | No | Explained | FI-04 |
| H. Cards | Yes | Catalogue | No | Catalogue | No | No | Explained | FI-05 |
| I. Team statistics | Yes | Catalogue | No | Catalogue | No | No | Explained | FI-06 |
| J. Players | Yes | Catalogue | No | Catalogue | No | No | Explained | FI-07 |
| K. Knockout and live | Yes | None | No | Inventory | No | No | Explained | FI-09 |
| L. Same-game | Yes | Catalogue joint targets | No | Inventory | No | No | Explained | FI-10 |

Admin: blocked families keep their catalogue targets, so Market Readiness
(`market_capabilities`) continues to diagnose them by input coverage, semantics,
model, evaluation and publication. The public view shows only the plain reason.
