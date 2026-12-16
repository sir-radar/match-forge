"use client";

import { useCallback, useId, useMemo, useState } from "react";
import { Slider } from "@/components/ui/slider";
import { ResourceError, ResourceLoading } from "@/components/resource-state";
import { useResource } from "@/hooks/use-resource";
import { api } from "@/lib/api";
import type { ReliabilityRow } from "@/lib/interpretation";
import { formatBounds, withTeams, type Claim, type Interpretation, type Market, type MarketGroup, type MarketSelection, type Settlement } from "@/lib/interpretation";

type Teams = { home: string; away: string };
type Family = "ALL" | MarketGroup | "UNAVAILABLE";

const FAMILIES: { key: Family; label: string }[] = [
  { key: "ALL", label: "All markets" },
  { key: "MATCH_RESULT", label: "Match result" },
  { key: "GOALS", label: "Goals" },
  { key: "CORRECT_SCORE", label: "Correct score" },
  { key: "COMBINED", label: "Combined" },
  { key: "UNAVAILABLE", label: "Not available" },
];
const SETTLEMENT_LABEL: Record<Settlement, string> = { FULL_WIN: "Wins", HALF_WIN: "Half wins", PUSH: "Stake returned", HALF_LOSS: "Half loses", FULL_LOSS: "Loses" };
const BASIS_LABEL: Record<Claim["basis"], string> = {
  PUBLISHED_PROBABILITY: "Published probability",
  SCORE_DISTRIBUTION: "Score distribution",
  MODEL_INPUT: "Model input",
  MODEL_STRUCTURE: "Model structure",
  DATA_COVERAGE: "Data coverage",
};

/** The Overview reading: backend statements only, grouped by what they establish. */
export function ForecastReading({ interpretation, teams }: { interpretation: Interpretation; teams: Teams }) {
  const by = (levels: Claim["level"][]) => interpretation.claims.filter((claim) => levels.includes(claim.level));
  const evidence = interpretation.model_evidence;
  return <section className="panel interpretation-panel" aria-label="MatchForge interpretation">
    <header><h4>What MatchForge expects</h4><small>Built from this forecast&apos;s published values</small></header>
    <ClaimList claims={by(["SUMMARY"])} teams={teams} />
    <details className="mt-3">
      <summary className="cursor-pointer text-mf-11 font-semibold uppercase">Other outcomes that remain possible</summary>
      <ClaimList claims={by(["COUNTER", "MARKET"])} teams={teams} />
    </details>
    <details className="mt-2">
      <summary className="cursor-pointer text-mf-11 font-semibold uppercase">What the model used</summary>
      <ClaimList claims={by(["EVIDENCE"])} teams={teams} />
      {evidence.not_used.length > 0 && <p className="mt-2 text-mf-muted">This model does not use {evidence.not_used.join(", ")}. Those appear in other tabs as context only.</p>}
    </details>
    <details className="mt-2">
      <summary className="cursor-pointer text-mf-11 font-semibold uppercase">Uncertainty and limits</summary>
      <ClaimList claims={by(["UNCERTAINTY"])} teams={teams} />
    </details>
  </section>;
}

function ClaimList({ claims, teams }: { claims: Claim[]; teams: Teams }) {
  if (!claims.length) return <p className="mt-2 text-mf-muted">No statement of this kind is available for this forecast.</p>;
  return <ul className="mt-2 grid list-none gap-2 pl-0">
    {claims.map((claim) => <li key={claim.id} className="grid gap-0.5"><span>{withTeams(claim.text, teams.home, teams.away)}</span><small className="font-mono text-mf-9 uppercase">{BASIS_LABEL[claim.basis]}</small></li>)}
  </ul>;
}

function lineOf(market: Market): number | null {
  const value = market.parameters.line ?? market.parameters.goal_line;
  return typeof value === "number" ? value : null;
}
function handicapOf(market: Market): number | null {
  const value = market.parameters.home_handicap;
  return typeof value === "number" ? value : null;
}
function teamOf(market: Market): string | null {
  const value = market.parameters.team;
  return typeof value === "string" ? value : null;
}
const sorted = (values: Iterable<number>) => [...new Set(values)].sort((a, b) => a - b);

export function MarketExplorer({ interpretation, teams, competitionId }: { interpretation: Interpretation; teams: Teams; competitionId?: string }) {
  const [showHistory, setShowHistory] = useState(false);
  const [family, setFamily] = useState<Family>("ALL");
  const [query, setQuery] = useState("");
  const [threshold, setThreshold] = useState<number | null>(null);
  const [line, setLine] = useState<number | "ALL">(2.5);
  const [handicap, setHandicap] = useState<number | "ALL">(-0.5);
  const [team, setTeam] = useState<"ALL" | "HOME" | "AWAY">("ALL");
  const [compare, setCompare] = useState<string[]>([]);
  const ids = useId();
  const lines = useMemo(() => sorted(interpretation.markets.map(lineOf).filter((value): value is number => value !== null)), [interpretation.markets]);
  const handicaps = useMemo(() => sorted(interpretation.markets.map(handicapOf).filter((value): value is number => value !== null)), [interpretation.markets]);

  const visible = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    return interpretation.markets.filter((market) => {
      if (family !== "ALL" && family !== "UNAVAILABLE" && market.group !== family) return false;
      if (family === "UNAVAILABLE") return false;
      const marketLine = lineOf(market);
      if (line !== "ALL" && marketLine !== null && marketLine !== line && !needle) return false;
      const marketHandicap = handicapOf(market);
      if (handicap !== "ALL" && marketHandicap !== null && marketHandicap !== handicap && market.market_id === "ASIAN_GOAL_HANDICAP" && !needle) return false;
      const marketTeam = teamOf(market);
      if (team !== "ALL" && marketTeam !== null && marketTeam !== team) return false;
      if (!needle) return true;
      const names = [market.label, market.meaning, ...(interpretation.aliases[market.market_id] ?? []), ...market.selections.map((item) => item.label)];
      return names.some((name) => withTeams(name, teams.home, teams.away).toLocaleLowerCase().includes(needle));
    });
  }, [interpretation, family, query, line, handicap, team, teams]);

  const minimum = (threshold ?? 0) / 100;
  const ranked = useMemo(() => visible
    .flatMap((market) => market.selections.filter((item) => item.settlement === "BINARY").map((selection) => ({ market, selection })))
    .filter(({ selection }) => selection.bounds.lower >= minimum)
    .sort((left, right) => right.selection.bounds.lower - left.selection.bounds.lower)
    .slice(0, 12), [visible, minimum]);
  const compared = compare.map((key) => {
    const [index, selectionKey] = key.split("|");
    const market = interpretation.markets[Number(index)];
    return market ? { key, market, selection: market.selections.find((item) => item.key === selectionKey) } : null;
  }).filter((row): row is { key: string; market: Market; selection: MarketSelection } => row !== null && row.selection !== undefined);
  const toggle = (key: string) => setCompare((current) => current.includes(key) ? current.filter((item) => item !== key) : [...current, key].slice(-4));
  const indexOf = (market: Market) => interpretation.markets.indexOf(market);
  const name = (value: string) => withTeams(value, teams.home, teams.away);
  const summary = interpretation.claims.find((claim) => claim.id === "leading_result");
  const unavailableCount = useMemo(
    () => interpretation.unavailable.reduce((sum, group) => sum + group.markets.length, 0),
    [interpretation.unavailable],
  );
  const familyCounts = useMemo(() => {
    const counts: Record<Family, number> = {
      ALL: interpretation.markets.length,
      MATCH_RESULT: 0,
      GOALS: 0,
      CORRECT_SCORE: 0,
      COMBINED: 0,
      UNAVAILABLE: unavailableCount,
    };
    for (const item of interpretation.markets) {
      counts[item.group] = (counts[item.group] ?? 0) + 1;
    }
    return counts;
  }, [interpretation.markets, unavailableCount]);

  return <div className="grid gap-3">
    <section className="panel" aria-labelledby={`${ids}-summary`}>
      <header><h4 id={`${ids}-summary`}>Forecast summary</h4><small>Issued {formatTime(interpretation.issued_at)} · cutoff {formatTime(interpretation.knowledge_cutoff)}</small></header>
      {summary && <p className="text-mf-ink">{name(summary.text)}</p>}
    </section>

    <section className="panel grid gap-3" aria-label="Market filters">
      <div className="status-filters flex-wrap" role="group" aria-label="Market family">
        {FAMILIES.map((item) => <button key={item.key} type="button" aria-label={item.label} aria-pressed={family === item.key} onClick={() => setFamily(item.key)}>{item.label} <b>{familyCounts[item.key]}</b></button>)}
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <label className="grid gap-1 text-mf-10 uppercase">Search markets<input className="min-h-9 bg-mf-lowest px-2 normal-case" type="search" value={query} placeholder="e.g. GG, double chance, 1X" onChange={(event) => setQuery(event.target.value)} /></label>
        <label className="grid gap-1 text-mf-10 uppercase">Goal line<select className="min-h-9 bg-mf-lowest px-2" value={String(line)} onChange={(event) => setLine(event.target.value === "ALL" ? "ALL" : Number(event.target.value))}><option value="ALL">All lines</option>{lines.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
        <label className="grid gap-1 text-mf-10 uppercase">Asian handicap ({teams.home})<select className="min-h-9 bg-mf-lowest px-2" value={String(handicap)} onChange={(event) => setHandicap(event.target.value === "ALL" ? "ALL" : Number(event.target.value))}><option value="ALL">All lines</option>{handicaps.map((value) => <option key={value} value={value}>{value > 0 ? `+${value}` : value}</option>)}</select></label>
        <label className="grid gap-1 text-mf-10 uppercase">Team<select className="min-h-9 bg-mf-lowest px-2" value={team} onChange={(event) => setTeam(event.target.value as "ALL" | "HOME" | "AWAY")}><option value="ALL">Both teams</option><option value="HOME">{teams.home}</option><option value="AWAY">{teams.away}</option></select></label>
      </div>
      <div className="grid gap-1"><span className="text-mf-10 uppercase">Minimum probability: {threshold === null ? "any" : `${threshold}%`}</span><Slider aria-label="Minimum market probability" aria-valuetext={threshold === null ? "any probability" : `at least ${threshold}%`} min={0} max={95} step={5} value={[threshold ?? 0]} onValueChange={([value]) => setThreshold(value === 0 ? null : value)} /></div>
    </section>

    {family !== "UNAVAILABLE" && <section className="panel" aria-labelledby={`${ids}-ranked`}>
      <header><h4 id={`${ids}-ranked`}>Most probable supported outcomes</h4><small>Model probability only — not a ranking by betting value, return or historical reliability</small></header>
      {ranked.length ? <ol className="grid list-none gap-1.5 pl-0 sm:grid-cols-2">{ranked.map(({ market, selection }) => <li key={`${indexOf(market)}-${selection.key}`} className="flex items-center justify-between gap-2 rounded-sm bg-mf-lowest px-2.5 py-1.5 text-mf-11"><span className="min-w-0 truncate"><span className="text-mf-muted">{name(market.label)}:</span> <b>{name(selection.label)}</b></span><b className="shrink-0 font-mono tabular-nums text-mf-primary">{formatBounds(selection.bounds)}</b></li>)}</ol> : <p>No supported selection meets the current filters.</p>}
    </section>}

    {compared.length > 0 && <section className="panel" aria-labelledby={`${ids}-compare`}>
      <header><h4 id={`${ids}-compare`}>Side-by-side comparison</h4><button type="button" className="text-mf-10 underline" onClick={() => setCompare([])}>Clear</button></header>
      <div className="table-scroll"><table className="w-full"><thead><tr><th scope="col">Market</th><th scope="col">Selection</th><th scope="col">Wins</th><th scope="col">Stake returned or split</th></tr></thead><tbody>{compared.map(({ key, market, selection }) => <tr key={key}><td>{name(market.label)}</td><td>{name(selection.label)}</td><td>{formatBounds(selection.settlements.FULL_WIN ?? selection.bounds)}</td><td>{partialText(selection)}</td></tr>)}</tbody></table></div>
    </section>}

    {family === "UNAVAILABLE" && <Unavailable interpretation={interpretation} />}
    {family !== "UNAVAILABLE" && (visible.length ? <div className="markets-grid">{visible.map((market) => <MarketCard key={indexOf(market)} market={market} index={indexOf(market)} teams={teams} compare={compare} toggle={toggle} />)}</div> : <section className="panel"><p>No supported market matches these filters. Clear the search or choose another line.</p></section>)}

    {family === "ALL" && !query && unavailableCount > 0 && <details className="panel">
      <summary className="cursor-pointer text-mf-11 font-semibold uppercase">Unavailable markets ({unavailableCount})</summary>
      <div className="mt-3"><Unavailable interpretation={interpretation} embedded /></div>
    </details>}

    {competitionId && <details className="panel" onToggle={(event) => setShowHistory(event.currentTarget.open)}>
      <summary className="cursor-pointer text-mf-11 font-semibold uppercase">How these markets have performed in this competition</summary>
      {showHistory && <HistoricalReliability competitionId={competitionId} teams={teams} />}
    </details>}
  </div>;
}

function partialText(selection: MarketSelection): string {
  const parts = (["PUSH", "HALF_WIN", "HALF_LOSS"] as Settlement[]).filter((key) => selection.settlements[key] && selection.settlements[key]!.upper > 0).map((key) => `${SETTLEMENT_LABEL[key]} ${formatBounds(selection.settlements[key]!)}`);
  return parts.length ? parts.join(" · ") : "Not possible";
}

function MarketCard({ market, index, teams, compare, toggle }: { market: Market; index: number; teams: Teams; compare: string[]; toggle: (key: string) => void }) {
  const name = (value: string) => withTeams(value, teams.home, teams.away);
  const ranged = market.selections.some((selection) => !selection.exact);
  const published = market.selections.some((selection) => selection.source === "PUBLISHED_PROBABILITY");
  const split = market.selections.some((selection) => selection.settlement !== "BINARY");
  return <section className="panel" aria-label={name(market.label)}>
    <header><h4>{name(market.label)}</h4>{market.combination && <span className="status-badge muted">{market.combination === "AND" ? "Both must happen" : "Either can happen"}</span>}</header>
    <p className="mb-2 text-mf-muted">{name(market.meaning)}</p>
    {market.selections.map((selection) => {
      const key = `${index}|${selection.key}`;
      const win = selection.settlements.FULL_WIN ?? selection.bounds;
      return <div key={selection.key} className="market-bar">
        <div><span>{name(selection.label)}</span><b>{formatBounds(win)}</b></div>
        <i><span className="home" style={{ width: `${win.lower * 100}%` }} /></i>
        {selection.settlement !== "BINARY" && <small className="mt-1 block">{partialText(selection)} · loses {formatBounds(selection.settlements.FULL_LOSS ?? { lower: 0, upper: 0 })}</small>}
        <label className="mt-1 flex items-center gap-1 text-mf-10"><input type="checkbox" checked={compare.includes(key)} onChange={() => toggle(key)} />Compare</label>
      </div>;
    })}
    <details className="mt-2">
      <summary className="cursor-pointer text-mf-10 uppercase">How this is calculated</summary>
      <ul className="mt-1 grid gap-1 pl-4 text-mf-muted">
        {published && <li>Uses the probabilities published with the forecast; related markets are sums of those values.</li>}
        <li>Other values add up every final score in the forecast where the selection wins, without new modelling or multiplying separate markets.</li>
        {market.combination === "AND" && <li>Both conditions must hold in the same final score, so this is never more likely than either condition alone.</li>}
        {market.combination === "OR" && <li>Either condition is enough, counting scores where both hold only once.</li>}
        {split && <li>Some results return the stake or split it in half, so the chance of winning and the chance of losing do not add to 100%.</li>}
        {ranged && <li>The forecast groups scores of 5 or more goals for a side. Where that group could settle either way, MatchForge shows the possible range instead of guessing.</li>}
      </ul>
    </details>
  </section>;
}

const RELIABILITY_LABEL: Record<string, string> = {
  "RESULT_1X2|HOME": "{home} win", "RESULT_1X2|DRAW": "Draw", "RESULT_1X2|AWAY": "{away} win",
  "DOUBLE_CHANCE|HOME_OR_DRAW": "Home or draw", "DOUBLE_CHANCE|AWAY_OR_DRAW": "Away or draw", "DOUBLE_CHANCE|HOME_OR_AWAY": "Home or away",
  "BTTS|YES": "Both teams score", "TOTAL_GOALS|OVER": "Over", "CLEAN_SHEET|YES": "Clean sheet",
};
const SAMPLE_TEXT = { INSUFFICIENT: "Too few settled matches to judge", SMALL: "Small sample", ADEQUATE: "Adequate sample" } as const;

function reliabilityLabel(row: ReliabilityRow): string {
  const base = RELIABILITY_LABEL[`${row.market_id}|${row.selection}`] ?? `${row.market_id} ${row.selection}`;
  const generic = base.replace("{home} win", "Home win").replace("{away} win", "Away win");
  if (row.market_id === "TOTAL_GOALS") return `Over ${row.parameters.line} goals`;
  if (row.market_id === "CLEAN_SHEET") return `${row.parameters.team === "HOME" ? "Home" : "Away"} clean sheet`;
  return generic;
}

function HistoricalReliability({ competitionId }: { competitionId: string; teams: Teams }) {
  const load = useCallback((signal: AbortSignal) => api.marketReliability(competitionId, signal), [competitionId]);
  const resource = useResource(`reliability-${competitionId}`, load);
  if (resource.loading) return <ResourceLoading label="Loading market history" />;
  if (resource.error) return <ResourceError message={`Market history could not be loaded: ${resource.error}`} retry={resource.retry} />;
  const report = resource.data?.reliability;
  if (!report) return <p className="mt-2">{resource.data?.status === "PENDING" ? "Market history for this competition is being prepared." : "No settled MatchForge forecasts are recorded for this competition yet."}</p>;
  return <div className="mt-2 grid gap-2">
    <p className="text-mf-muted">Settled pre-match forecasts in this competition: {report.matches}. Average forecast probability is compared with how often the outcome happened; a lower Brier score is better. {report.dependence} This is history for this competition, not a guarantee for this match.</p>
    <div className="table-scroll"><table className="w-full"><thead><tr><th scope="col">Selection</th><th scope="col">Matches</th><th scope="col">Average forecast</th><th scope="col">Happened</th><th scope="col">Brier</th><th scope="col">Sample</th></tr></thead>
      <tbody>{report.selections.map((row) => <tr key={`${row.market_id}-${row.selection}-${JSON.stringify(row.parameters)}`}><td>{reliabilityLabel(row)}</td><td>{row.matches}</td><td>{row.mean_probability === null ? "—" : `${(row.mean_probability * 100).toFixed(1)}%`}</td><td>{row.observed_rate === null ? "—" : `${(row.observed_rate * 100).toFixed(1)}%`}</td><td>{row.brier === null ? "—" : row.brier.toFixed(3)}</td><td>{SAMPLE_TEXT[row.sample]}</td></tr>)}</tbody></table></div>
    {report.inconsistent_forecasts > 0 && <p className="text-mf-muted">{report.inconsistent_forecasts} stored forecast(s) were excluded because their score grid did not match their published probabilities.</p>}
  </div>;
}

function Unavailable({ interpretation, embedded = false }: { interpretation: Interpretation; embedded?: boolean }) {
  const body = <div className="grid gap-3 md:grid-cols-2">{interpretation.unavailable.map((group) => <div key={group.reason_code}><p className="text-mf-11 text-mf-ink">{group.reason}</p><p className="mt-1 text-mf-10 text-mf-muted">{group.markets.map((market) => market.label).join(" · ")}</p></div>)}</div>;
  if (embedded) return body;
  return <section className="panel unavailable-registry" aria-label="Markets MatchForge cannot estimate yet">
    <header><h4>Not available yet</h4><small>No probability is shown or implied</small></header>
    {body}
  </section>;
}

function formatTime(value: string) { return new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" }).format(new Date(value)); }
