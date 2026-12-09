# Competition rules

`CompetitionRulesV1` is the versioned contract for outcome semantics. It
records whether a competition is a league, group, knockout, or playoff; whether
fixtures are single-match, two-leg, or round-robin; the forecast outcome scope;
extra-time and shootout policies; and neutral-venue semantics. Rules bind
explicit source references and a policy version. They are not inferred from a
provider score field, and changing rules produces a new versioned contract.

The completed Ticket 07 check is recorded in
[`evidence/phase2b-competition-rules-2026-09-06.md`](evidence/phase2b-competition-rules-2026-09-06.md).

## Forecast and evaluation binding

Each new `BaselineForecastV1` embeds its full `CompetitionRulesV1` record in
the immutable forecast artifact and its semantic hash. Each
`EvaluationCorpusV1` embeds the same record in the immutable evaluation report.
PostgreSQL registries store the rule ID, rule checksum, and outcome scope for
new forecast and evaluation rows. The database constraint applies to new rows
without rewriting older immutable records.

The executed binding evidence is in
[`evidence/phase2b-competition-rule-bindings-2026-09-06.md`](evidence/phase2b-competition-rule-bindings-2026-09-06.md).

## Canonical competition identity and display standard

Every competition in `football.product_competitions` is governed by one shared
provider-independent contract (`competition_geography.py` and
`competition_identity.py`):

- **Canonical identity**: one real-world competition maps to one stable
  `competition_id` (and obsolete copies redirect to it via
  `football.competition_identity_redirects` / `football.product_competition_root`).
- **Display convention**: `Country or geographical scope — Competition name`
  (rendered uniformly across API and UI via `formatCompetitionDisplayName`).
  Validated provider prefixes (`ENGLAND: Championship`, `Country | Name`) are
  stripped only when the prefix resolves to a recognized geography; category
  markers (`Women`, `U19`, `U21`, divisions) and confederations (`UEFA`, `CAF`,
  `AFC`, `CONMEBOL`, `CONCACAF`, `OFC`, `FIFA`) are preserved and never merged
  across boundaries.
- **Geographical standardization**: `normalize_geography` normalizes country
  codes, aliases, and legacy hyphenated names to canonical display names while
  keeping UK football associations (`England`, `Scotland`, `Wales`,
  `Northern Ireland`) and continental scopes (`Europe`, `Africa`, `Asia`,
  `South America`, `North & Central America`, `Oceania`, `World`) distinct.
- **Provider onboarding contract**: every provider adapter and admission path
  must normalize incoming competition names and geography through
  `normalize_canonical_competition`, resolve existing mappings and redirects
  through `football.product_competition_root`, and corroborate candidates with
  schedule/team evidence before creating or binding canonical identities.
