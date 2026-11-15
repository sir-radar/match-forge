// Contract forecast-interpretation-v1. The backend computes every probability
// and statement; this module only validates the shape and substitutes names.

export type Bounds = { lower: number; upper: number };
export type Settlement = "FULL_WIN" | "HALF_WIN" | "PUSH" | "HALF_LOSS" | "FULL_LOSS";
export type MarketGroup = "MATCH_RESULT" | "GOALS" | "CORRECT_SCORE" | "COMBINED";
export type ClaimLevel = "SUMMARY" | "MARKET" | "EVIDENCE" | "COUNTER" | "UNCERTAINTY";
export type ClaimBasis = "PUBLISHED_PROBABILITY" | "SCORE_DISTRIBUTION" | "MODEL_INPUT" | "MODEL_STRUCTURE" | "DATA_COVERAGE";

export type MarketSelection = {
  key: string;
  label: string;
  settlement: "BINARY" | "VOID_ON_CONDITION" | "SPLIT_STAKE";
  probability: number | null;
  bounds: Bounds;
  settlements: Partial<Record<Settlement, Bounds>>;
  exact: boolean;
  source: "PUBLISHED_PROBABILITY" | "SCORE_DISTRIBUTION";
};

export type Market = {
  market_id: string;
  group: MarketGroup;
  label: string;
  meaning: string;
  parameters: Record<string, string | number>;
  combination: "AND" | "OR" | null;
  selections: MarketSelection[];
};

export type Claim = { id: string; level: ClaimLevel; basis: ClaimBasis; text: string };
export type UnavailableGroup = { reason_code: string; reason: string; status: string; markets: { key: string; label: string; family: string }[] };
export type ModelEvidence = { status: "INPUTS_VERIFIED" | "INPUTS_NOT_REPRODUCIBLE" | "NOT_ASSESSED"; structure_status: string | null; not_used: string[] };

export type Interpretation = {
  distribution_status: "VALID" | "INVALID";
  forecast_id: string;
  fixture_id: string;
  issued_at: string;
  knowledge_cutoff: string;
  model_algorithm_version: string;
  claims: Claim[];
  model_evidence: ModelEvidence;
  markets: Market[];
  unavailable: UnavailableGroup[];
  aliases: Record<string, string[]>;
};

export type InterpretationResponse = {
  fixture_id: string;
  forecast_id: string;
  status: "AVAILABLE" | "PENDING" | "NOT_GENERATED";
  interpretation: Interpretation | null;
};

const LEVELS: readonly ClaimLevel[] = ["SUMMARY", "MARKET", "EVIDENCE", "COUNTER", "UNCERTAINTY"];
const BASES: readonly ClaimBasis[] = ["PUBLISHED_PROBABILITY", "SCORE_DISTRIBUTION", "MODEL_INPUT", "MODEL_STRUCTURE", "DATA_COVERAGE"];
const GROUPS: readonly MarketGroup[] = ["MATCH_RESULT", "GOALS", "CORRECT_SCORE", "COMBINED"];
const SETTLEMENTS: readonly Settlement[] = ["FULL_WIN", "HALF_WIN", "PUSH", "HALF_LOSS", "FULL_LOSS"];

function fail(field: string): never { throw new Error(`invalid interpretation ${field}`); }
function object(value: unknown, field: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) fail(field);
  return value as Record<string, unknown>;
}
function array(value: unknown, field: string): unknown[] { if (!Array.isArray(value)) fail(field); return value; }
function text(value: unknown, field: string): string { if (typeof value !== "string" || !value) fail(field); return value; }
function choice<T extends string>(value: unknown, options: readonly T[], field: string): T {
  if (typeof value !== "string" || !options.includes(value as T)) fail(field);
  return value as T;
}
function probability(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 1 + 1e-12) fail(field);
  return Math.min(value, 1);
}
function bounds(value: unknown, field: string): Bounds {
  const item = object(value, field);
  const result = { lower: probability(item.lower, field), upper: probability(item.upper, field) };
  if (result.lower > result.upper + 1e-12) fail(field);
  return result;
}

function parseSelection(value: unknown): MarketSelection {
  const item = object(value, "selection");
  const settlements: Partial<Record<Settlement, Bounds>> = {};
  for (const [key, entry] of Object.entries(item.settlements === undefined ? {} : object(item.settlements, "settlements"))) settlements[choice(key, SETTLEMENTS, "settlement")] = bounds(entry, "settlement bounds");
  const exact = item.exact;
  if (typeof exact !== "boolean") fail("exact");
  const selection: MarketSelection = {
    key: text(item.key, "selection key"),
    label: text(item.label, "selection label"),
    settlement: choice(item.settlement, ["BINARY", "VOID_ON_CONDITION", "SPLIT_STAKE"] as const, "settlement kind"),
    probability: item.probability === null ? null : probability(item.probability, "probability"),
    bounds: bounds(item.bounds, "bounds"),
    settlements,
    exact,
    source: choice(item.source, ["PUBLISHED_PROBABILITY", "SCORE_DISTRIBUTION"] as const, "source"),
  };
  if (exact !== (selection.probability !== null)) fail("exact probability");
  return selection;
}

function parseMarket(value: unknown): Market {
  const item = object(value, "market");
  const parameters: Record<string, string | number> = {};
  for (const [key, entry] of Object.entries(object(item.parameters, "parameters"))) {
    if (typeof entry !== "string" && typeof entry !== "number") fail("parameter");
    parameters[key] = entry;
  }
  return {
    market_id: text(item.market_id, "market_id"),
    group: choice(item.group, GROUPS, "group"),
    label: text(item.label, "market label"),
    meaning: text(item.meaning, "meaning"),
    parameters,
    combination: item.combination === undefined ? null : choice(item.combination, ["AND", "OR"] as const, "combination"),
    selections: array(item.selections, "selections").map(parseSelection),
  };
}

function parseInterpretation(value: unknown): Interpretation {
  const item = object(value, "record");
  if (item.interpretation_version !== "forecast-interpretation-v1") fail("version");
  const evidence = object(item.model_evidence, "model_evidence");
  const aliases: Record<string, string[]> = {};
  for (const [key, names] of Object.entries(object(item.aliases ?? {}, "aliases"))) aliases[key] = array(names, "aliases").map((name) => text(name, "alias"));
  return {
    distribution_status: choice(item.distribution_status, ["VALID", "INVALID"] as const, "distribution_status"),
    forecast_id: text(item.forecast_id, "forecast_id"),
    fixture_id: text(item.fixture_id, "fixture_id"),
    issued_at: text(item.issued_at, "issued_at"),
    knowledge_cutoff: text(item.knowledge_cutoff, "knowledge_cutoff"),
    model_algorithm_version: text(item.model_algorithm_version, "model_algorithm_version"),
    claims: array(item.claims, "claims").map((entry) => {
      const claim = object(entry, "claim");
      return { id: text(claim.id, "claim id"), level: choice(claim.level, LEVELS, "claim level"), basis: choice(claim.basis, BASES, "claim basis"), text: text(claim.text, "claim text") };
    }),
    model_evidence: {
      status: choice(evidence.status, ["INPUTS_VERIFIED", "INPUTS_NOT_REPRODUCIBLE", "NOT_ASSESSED"] as const, "evidence status"),
      structure_status: typeof evidence.structure_status === "string" ? evidence.structure_status : null,
      not_used: evidence.not_used === undefined ? [] : array(evidence.not_used, "not_used").map((name) => text(name, "not_used")),
    },
    markets: array(item.markets, "markets").map(parseMarket),
    unavailable: array(item.unavailable, "unavailable").map((entry) => {
      const group = object(entry, "unavailable group");
      return {
        reason_code: text(group.reason_code, "reason_code"), reason: text(group.reason, "reason"), status: text(group.status, "status"),
        markets: array(group.markets, "unavailable markets").map((market) => { const row = object(market, "unavailable market"); return { key: text(row.key, "key"), label: text(row.label, "label"), family: text(row.family, "family") }; }),
      };
    }),
    aliases,
  };
}

export function parseInterpretationResponse(value: unknown): InterpretationResponse {
  const item = object(value, "response");
  const status = choice(item.status, ["AVAILABLE", "PENDING", "NOT_GENERATED"] as const, "status");
  const interpretation = item.interpretation === null ? null : parseInterpretation(item.interpretation);
  if ((status === "AVAILABLE") !== (interpretation !== null)) fail("status");
  const response = { fixture_id: text(item.fixture_id, "fixture_id"), forecast_id: text(item.forecast_id, "forecast_id"), status, interpretation };
  if (interpretation && (interpretation.fixture_id !== response.fixture_id || interpretation.forecast_id !== response.forecast_id)) fail("identity");
  return response;
}

/** Team names are the only values the client adds to backend text. */
export function withTeams(value: string, home: string, away: string): string {
  return value.replaceAll("{home}", home).replaceAll("{away}", away);
}

/** One display rule: a single percentage, or a range when the score buckets cannot settle it. */
export function formatBounds(value: Bounds): string {
  const low = `${(value.lower * 100).toFixed(1)}%`;
  const high = `${(value.upper * 100).toFixed(1)}%`;
  return low === high ? low : `${low}–${high}`;
}

export type ReliabilityRow = {
  market_id: string;
  parameters: Record<string, string | number>;
  selection: string;
  matches: number;
  excluded_ranges: number;
  sample: "INSUFFICIENT" | "SMALL" | "ADEQUATE";
  mean_probability: number | null;
  observed_rate: number | null;
  brier: number | null;
  bins: { lower: number; upper: number; matches: number; mean_probability: number; observed_rate: number }[];
};
export type MarketReliabilityResponse = {
  competition_id: string;
  status: "AVAILABLE" | "PENDING" | "NOT_GENERATED";
  reliability: { matches: number; inconsistent_forecasts: number; dependence: string; selections: ReliabilityRow[] } | null;
};

function count(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) fail(field);
  return value;
}
function optionalProbability(value: unknown, field: string): number | null { return value === null ? null : probability(value, field); }

export function parseMarketReliability(value: unknown): MarketReliabilityResponse {
  const item = object(value, "reliability response");
  const status = choice(item.status, ["AVAILABLE", "PENDING", "NOT_GENERATED"] as const, "reliability status");
  const competition = text(item.competition_id, "competition_id");
  if (status !== "AVAILABLE") {
    if (item.reliability !== null) fail("reliability status");
    return { competition_id: competition, status, reliability: null };
  }
  const report = object(item.reliability, "reliability");
  if (report.competition_id !== competition) fail("reliability identity");
  return {
    competition_id: competition,
    status,
    reliability: {
      matches: count(report.matches, "matches"),
      inconsistent_forecasts: count(report.inconsistent_forecasts, "inconsistent_forecasts"),
      dependence: text(report.dependence, "dependence"),
      selections: array(report.selections, "selections").map((entry) => {
        const row = object(entry, "reliability row");
        const parameters: Record<string, string | number> = {};
        for (const [key, parameter] of Object.entries(object(row.parameters, "parameters"))) {
          if (typeof parameter !== "string" && typeof parameter !== "number") fail("parameter");
          parameters[key] = parameter;
        }
        return {
          market_id: text(row.market_id, "market_id"), parameters, selection: text(row.selection, "selection"),
          matches: count(row.matches, "matches"), excluded_ranges: count(row.excluded_ranges, "excluded_ranges"),
          sample: choice(row.sample, ["INSUFFICIENT", "SMALL", "ADEQUATE"] as const, "sample"),
          mean_probability: optionalProbability(row.mean_probability, "mean_probability"),
          observed_rate: optionalProbability(row.observed_rate, "observed_rate"),
          brier: optionalProbability(row.brier, "brier"),
          bins: array(row.bins, "bins").map((bin) => {
            const b = object(bin, "bin");
            return { lower: probability(b.lower, "bin lower"), upper: probability(b.upper, "bin upper"), matches: count(b.matches, "bin matches"), mean_probability: probability(b.mean_probability, "bin mean"), observed_rate: probability(b.observed_rate, "bin observed") };
          }),
        };
      }),
    },
  };
}
