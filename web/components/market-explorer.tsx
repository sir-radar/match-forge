"use client";

import { useId, useMemo, useState } from "react";
import { Slider } from "@/components/ui/slider";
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
  MODEL_STRUCTURE: "Model arithmetic",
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
      <summary className="cursor-pointer text-[11px] font-semibold uppercase">Other outcomes that remain possible</summary>
      <ClaimList claims={by(["COUNTER", "MARKET"])} teams={teams} />
    </details>
    <details className="mt-2">
      <summary className="cursor-pointer text-[11px] font-semibold uppercase">What the model used</summary>
      <ClaimList claims={by(["EVIDENCE"])} teams={teams} />
      {evidence.not_used.length > 0 && <p className="mt-2 text-[var(--muted)]">This model does not use {evidence.not_used.join(", ")}. Those appear in other tabs as context only.</p>}
    </details>
    <details className="mt-2">
      <summary className="cursor-pointer text-[11px] font-semibold uppercase">Uncertainty and limits</summary>
      <ClaimList claims={by(["UNCERTAINTY"])} teams={teams} />
    </details>
  </section>;
}

function ClaimList({ claims, teams }: { claims: Claim[]; teams: Teams }) {
  if (!claims.length) return <p className="mt-2 text-[var(--muted)]">No statement of this kind is available for this forecast.</p>;
  return <ul className="mt-2 grid gap-2 pl-0" style={{ listStyle: "none" }}>
    {claims.map((claim) => <li key={claim.id} className="grid gap-0.5"><span>{withTeams(claim.text, teams.home, teams.away)}</span><small className="font-mono text-[9px] uppercase">{BASIS_LABEL[claim.basis]}</small></li>)}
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

export function MarketExplorer({ interpretation, teams }: { interpretation: Interpretation; teams: Teams }) {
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

  return <div className="grid gap-3">
    <section className="panel" aria-labelledby={`${ids}-summary`}>
      <header><h4 id={`${ids}-summary`}>Forecast summary</h4><small>Issued {formatTime(interpretation.issued_at)} · knowledge cutoff {formatTime(interpretation.knowledge_cutoff)}</small></header>
      {summary && <p>{name(summary.text)}</p>}
      <p className="mt-2 text-[var(--muted)]">Every probability below is calculated by MatchForge from this one forecast&apos;s score distribution. A probability is not a betting price, a value signal or a record of past accuracy.</p>
    </section>

    <section className="panel grid gap-3" aria-label="Market filters">
      <div className="status-filters flex-wrap" role="group" aria-label="Market family">
        {FAMILIES.map((item) => <button key={item.key} type="button" aria-pressed={family === item.key} onClick={() => setFamily(item.key)}>{item.label}</button>)}
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <label className="grid gap-1 text-[10px] uppercase">Search markets<input className="min-h-9 bg-[var(--lowest)] px-2 normal-case" type="search" value={query} placeholder="e.g. GG, double chance, 1X" onChange={(event) => setQuery(event.target.value)} /></label>
        <label className="grid gap-1 text-[10px] uppercase">Goal line<select className="min-h-9 bg-[var(--lowest)] px-2" value={String(line)} onChange={(event) => setLine(event.target.value === "ALL" ? "ALL" : Number(event.target.value))}><option value="ALL">All lines</option>{lines.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
        <label className="grid gap-1 text-[10px] uppercase">Asian handicap ({teams.home})<select className="min-h-9 bg-[var(--lowest)] px-2" value={String(handicap)} onChange={(event) => setHandicap(event.target.value === "ALL" ? "ALL" : Number(event.target.value))}><option value="ALL">All lines</option>{handicaps.map((value) => <option key={value} value={value}>{value > 0 ? `+${value}` : value}</option>)}</select></label>
        <label className="grid gap-1 text-[10px] uppercase">Team<select className="min-h-9 bg-[var(--lowest)] px-2" value={team} onChange={(event) => setTeam(event.target.value as "ALL" | "HOME" | "AWAY")}><option value="ALL">Both teams</option><option value="HOME">{teams.home}</option><option value="AWAY">{teams.away}</option></select></label>
      </div>
      <div className="grid gap-1"><span className="text-[10px] uppercase">Minimum probability: {threshold === null ? "any" : `${threshold}%`}</span><Slider aria-label="Minimum market probability" aria-valuetext={threshold === null ? "any probability" : `at least ${threshold}%`} min={0} max={95} step={5} value={[threshold ?? 0]} onValueChange={([value]) => setThreshold(value === 0 ? null : value)} /></div>
    </section>

    {family !== "UNAVAILABLE" && <section className="panel" aria-labelledby={`${ids}-ranked`}>
      <header><h4 id={`${ids}-ranked`}>Most probable supported outcomes</h4><small>Ranked by model probability only</small></header>
      <p className="mb-2 text-[var(--muted)]">This ranks how likely each outcome is under the forecast. It is not a ranking by betting value, return or historical reliability, and very likely outcomes are often the least informative.</p>
      {ranked.length ? <ol className="grid gap-1 pl-5">{ranked.map(({ market, selection }) => <li key={`${indexOf(market)}-${selection.key}`}><span className="flex justify-between gap-3"><span>{name(market.label)}: <b>{name(selection.label)}</b></span><b className="font-mono">{formatBounds(selection.bounds)}</b></span></li>)}</ol> : <p>No supported selection meets the current filters.</p>}
    </section>}

    {compared.length > 0 && <section className="panel" aria-labelledby={`${ids}-compare`}>
      <header><h4 id={`${ids}-compare`}>Side-by-side comparison</h4><button type="button" className="text-[10px] underline" onClick={() => setCompare([])}>Clear</button></header>
      <div className="table-scroll"><table className="w-full"><thead><tr><th scope="col">Market</th><th scope="col">Selection</th><th scope="col">Wins</th><th scope="col">Stake returned or split</th></tr></thead><tbody>{compared.map(({ key, market, selection }) => <tr key={key}><td>{name(market.label)}</td><td>{name(selection.label)}</td><td>{formatBounds(selection.settlements.FULL_WIN ?? selection.bounds)}</td><td>{partialText(selection)}</td></tr>)}</tbody></table></div>
    </section>}

    {family === "UNAVAILABLE" || (family === "ALL" && !query) ? <Unavailable interpretation={interpretation} /> : null}
    {family !== "UNAVAILABLE" && (visible.length ? <div className="markets-grid">{visible.map((market) => <MarketCard key={indexOf(market)} market={market} index={indexOf(market)} teams={teams} compare={compare} toggle={toggle} />)}</div> : <section className="panel"><p>No supported market matches these filters. Clear the search or choose another line.</p></section>)}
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
    <p className="mb-2 text-[var(--muted)]">{name(market.meaning)}</p>
    {market.selections.map((selection) => {
      const key = `${index}|${selection.key}`;
      const win = selection.settlements.FULL_WIN ?? selection.bounds;
      return <div key={selection.key} className="market-bar">
        <div><span>{name(selection.label)}</span><b>{formatBounds(win)}</b></div>
        <i><span className="home" style={{ width: `${win.lower * 100}%` }} /></i>
        {selection.settlement !== "BINARY" && <small className="mt-1 block">{partialText(selection)} · loses {formatBounds(selection.settlements.FULL_LOSS ?? { lower: 0, upper: 0 })}</small>}
        <label className="mt-1 flex items-center gap-1 text-[10px]"><input type="checkbox" checked={compare.includes(key)} onChange={() => toggle(key)} />Compare</label>
      </div>;
    })}
    <details className="mt-2">
      <summary className="cursor-pointer text-[10px] uppercase">How this is calculated</summary>
      <ul className="mt-1 grid gap-1 pl-4 text-[var(--muted)]">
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

function Unavailable({ interpretation }: { interpretation: Interpretation }) {
  return <section className="panel unavailable-registry" aria-label="Markets MatchForge cannot estimate yet">
    <header><h4>Not available yet</h4><small>No probability is shown or implied</small></header>
    <div className="grid gap-3 md:grid-cols-2">{interpretation.unavailable.map((group) => <div key={group.reason_code}><p>{group.reason}</p><p className="mt-1 text-[10px]">{group.markets.map((market) => market.label).join(" · ")}</p></div>)}</div>
  </section>;
}

function formatTime(value: string) { return new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" }).format(new Date(value)); }
