"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import { MARKET_GROUPS, type MarketCapabilitySummary, type MarketScope, type MarketScopes, type MarketScopeSeason } from "@/lib/contracts";
import { useResource } from "@/hooks/use-resource";
import { useCoalesced } from "@/hooks/use-live-events";
import { EmptyState, ResourceError, ResourceLoading } from "@/components/resource-state";
import { TableScroll } from "@/components/table-scroll";
import { formatCompetitionDisplayName } from "@/lib/competition-display";

// Market Readiness shows whether qualified data exists to evaluate each market.
// Data readiness is not model qualification, market activation or approval.

const groups: Record<typeof MARKET_GROUPS[number], string> = { GOALS: "Match result and goals", PERIODS: "Half-time", CORNERS: "Corners", CARDS: "Cards", TEAM_STATISTICS: "Team statistics", PLAYERS: "Player markets", JOINT: "Combined markets" };

type Readiness = "Data ready for evaluation" | "More data required" | "Not supported" | "Readiness unknown";
const READINESS: Record<string, Readiness> = {
  SUPPORTED: "Data ready for evaluation", SHADOW: "Data ready for evaluation", ENGINEERING_READY: "Data ready for evaluation",
  DATA_COLLECTION_REQUIRED: "More data required", INSUFFICIENT_HISTORY: "More data required", INSUFFICIENT_PLAYER_DATA: "More data required",
  RESEARCH_REQUIRED: "Not supported", SEMANTIC_MISMATCH: "Not supported", BLOCKED: "Not supported",
};
export function readiness(status: string): Readiness { return READINESS[status] ?? "Readiness unknown"; }

export function seasonLabel(season: MarketScopeSeason): string {
  const start = season.start_date?.slice(0, 4), end = season.end_date?.slice(0, 4);
  if (!start && !end) return "Season with unknown dates";
  if (!start || !end || start === end) return start ?? end ?? "";
  return `${start}/${end.slice(2)}`;
}

export function MarketReadinessAdmin({ initialScopes }: { initialScopes: MarketScopes }) {
  const [scopes, setScopes] = useState(initialScopes);
  const { competitions } = scopes;
  const searchRequest = useRef<AbortController | null>(null);
  const [search, setSearch] = useState("");
  const [searchError, setSearchError] = useState<string | null>(null);
  const [competitionId, setCompetitionId] = useState("");
  const [seasonId, setSeasonId] = useState("");
  const [cutoff, setCutoff] = useState("");
  const [scope, setScope] = useState<MarketScope | null>(null);
  // A newer search cancels the older one, so a slow answer never replaces it.
  const lookup = useCoalesced(() => {
    searchRequest.current?.abort();
    const controller = new AbortController();
    searchRequest.current = controller;
    api.marketScopes(search.trim(), controller.signal).then((found) => {
      if (controller.signal.aborted) return;
      setScopes(found); setSearchError(null);
    })
      .catch(() => { if (!controller.signal.aborted) setSearchError("Competitions could not be loaded."); });
  }, 300);
  useEffect(() => () => searchRequest.current?.abort(), []);
  const competition = competitions.find((item) => item.competition_id === competitionId);
  useEffect(() => {
    if (competition && !competition.seasons.some((season) => season.season_id === seasonId)) queueMicrotask(() => setSeasonId(competition.seasons[0]?.season_id ?? ""));
  }, [competition, seasonId]);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!competition || !seasonId) return;
    setScope({ competition_id: competition.competition_id, season_id: seasonId, knowledge_cutoff: cutoff ? new Date(cutoff).toISOString() : new Date().toISOString() });
  };
  return <div className="page sync-admin">
    <header className="page-heading"><div><h1>Market Readiness</h1><p>Whether qualified data exists to evaluate each market for a competition and season. This does not approve, publish or change forecasts.</p></div></header>
    <section className="coverage-panel market-readiness" aria-labelledby="market-scope-title">
      <header><h2 id="market-scope-title">Choose a competition and season</h2></header>
      <form className="sync-controls flex-wrap" onSubmit={submit}>
        <label className="min-w-0 flex-1 text-mf-10!">Find competition<input type="search" value={search} placeholder="e.g. Premier League England" onChange={(event) => { searchRequest.current?.abort(); setSearch(event.target.value); lookup(); }} /></label>
        <label className="min-w-0 flex-1 text-mf-10!">Competition<select required value={competitionId} onChange={(event) => setCompetitionId(event.target.value)}>
          <option value="">Choose a competition</option>
          {competitions.map((item) => <option key={item.competition_id} value={item.competition_id}>{formatCompetitionDisplayName(item.country, item.name)}</option>)}
        </select></label>
        <label className="min-w-0 flex-1 text-mf-10!">Season<select required value={seasonId} disabled={!competition} onChange={(event) => setSeasonId(event.target.value)}>
          {(competition?.seasons ?? []).map((season) => <option key={season.season_id} value={season.season_id}>{seasonLabel(season)}</option>)}
        </select></label>
        <details><summary className="min-h-9 cursor-pointer px-3 py-2">Advanced</summary><label className="min-w-0 flex-1 text-mf-10!">Knowledge cutoff<input type="datetime-local" value={cutoff} onChange={(event) => setCutoff(event.target.value)} /></label><p className="text-xs">Blank uses the current time.</p></details>
        <button type="submit" disabled={!competition || !seasonId} className="min-h-9 bg-mf-primary px-4 font-extrabold text-mf-on-primary disabled:opacity-40">Check readiness</button>
      </form>
      {searchError && <p role="alert" className="p-3 wrap-anywhere">{searchError}</p>}
      {competitions.length === 0 && <p className="p-3 wrap-anywhere">No competitions with seasons match this search.</p>}
      {scopes.has_more && <p className="p-3 wrap-anywhere" role="status">Showing {competitions.length} of {scopes.matched.toLocaleString("en-GB")} matching competitions. Add a word from the name or country to find the rest.</p>}
    </section>
    {scope ? <ScopedReadiness scope={scope} /> : <p className="p-3">Choose a competition and season to see which markets have the data they need.</p>}
  </div>;
}

function ScopedReadiness({ scope }: { scope: MarketScope }) {
  const load = useCallback((signal: AbortSignal) => api.marketCapabilities(scope, signal), [scope]);
  const report = useResource(JSON.stringify(scope), load);
  return <section className="coverage-panel" aria-label="Market readiness results">
    {report.loading && <ResourceLoading label="Checking market readiness" />}
    {report.refreshing && <p role="status" className="m-0 p-3 wrap-anywhere">Refreshing market readiness…</p>}
    {report.error && <ResourceError message={report.error} retry={report.retry} />}
    {report.data && <ReadinessReport report={report.data} />}
  </section>;
}

function ReadinessReport({ report }: { report: MarketCapabilitySummary }) {
  const counts = new Map<Readiness, number>();
  for (const row of report.markets) counts.set(readiness(row.status), (counts.get(readiness(row.status)) ?? 0) + 1);
  return <>
    <dl aria-label="Readiness summary">{(["Data ready for evaluation", "More data required", "Not supported", "Readiness unknown"] as Readiness[]).map((name) => <div key={name}><dt>{name}</dt><dd>{counts.get(name) ?? 0}</dd></div>)}</dl>
    <p className="p-3 text-sm wrap-anywhere" role="status">Data readiness only. Model qualification, market activation and publication stay with forecast governance. New market settlement is not implemented.</p>
    {!report.markets.length && <EmptyState title="No markets returned" detail="This does not establish that any market is supported." />}
    {MARKET_GROUPS.map((group) => {
      const rows = report.markets.filter((row) => row.group === group);
      if (!rows.length) return null;
      return <details key={group} className="px-3"><summary className="min-h-9 cursor-pointer px-3 py-2 font-semibold">{groups[group]} — {rows.length} markets</summary>
        <TableScroll label={`${groups[group]} readiness`}><table className="w-full text-sm"><thead><tr><th scope="col">Market</th><th scope="col">Readiness</th><th scope="col">What is missing</th><th scope="col">What to do next</th></tr></thead><tbody>{rows.map((row) => <tr key={row.market_id}>
          <th scope="row" className="min-w-48 max-w-64 whitespace-normal! wrap-anywhere">{row.market_id.replaceAll("_", " ").toLowerCase()}</th>
          <td className="min-w-56 max-w-md whitespace-normal! align-top wrap-anywhere"><b>{readiness(row.status)}</b></td>
          <td className="min-w-56 max-w-md whitespace-normal! align-top wrap-anywhere">{row.unavailable_reason ?? "Nothing reported missing"}{row.unqualified_inputs.length > 0 && <p className="text-xs">Inputs without qualified data: {row.unqualified_inputs.join(", ")}</p>}</td>
          <td className="min-w-56 max-w-md whitespace-normal! align-top wrap-anywhere">{row.next_action}<details><summary className="min-h-9 cursor-pointer px-3 py-2 text-xs">Technical details</summary><p className="text-xs">Status {row.status} · {row.semantic_version} · evaluation {row.evaluation_status} · publication {row.publication_status}{row.model_id ? ` · model ${row.model_id} ${row.model_version}` : ""}</p></details></td>
        </tr>)}</tbody></table></TableScroll>
      </details>;
    })}
    <details className="px-3 pb-3"><summary className="min-h-9 cursor-pointer px-3 py-2">Provider sources and limitations</summary>
      <p className="text-sm">Candidate provider resources are not verified for this scope; access is separate from coverage and qualification.</p>
      <ul className="text-sm">{report.provider_candidates.map((source) => <li key={`${source.provider}:${source.resource}:${source.availability}`}>{source.provider} · {source.resource} · {source.availability}</li>)}</ul>
      <ul className="text-sm">{report.limitations.map((item) => <li key={item}>{item}</li>)}</ul>
      <p className="text-xs">Knowledge cutoff <time>{report.knowledge_cutoff}</time> · recorded <time>{report.recorded_at}</time></p>
    </details>
  </>;
}
