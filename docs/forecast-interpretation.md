# Forecast interpretation and market coverage

Status: Phase 0 audit recorded 2026-11-15. Later sections are added as each phase lands.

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
   hash. Go checks the checksum and identity and returns it unchanged.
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
