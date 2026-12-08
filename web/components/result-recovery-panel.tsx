"use client";

import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import type { Fixture, SyncRun } from "@/lib/contracts";
import { formatTime } from "@/lib/sync-labels";

// Result recovery in operator terms. The backend still decides which providers
// may be asked and when; this panel starts the existing recovery job and reads
// its latest summary. Ambiguous evidence belongs in the Resolution Center.

type Props = { date: string; latest?: SyncRun; disabled: boolean; onStart: (selection: Record<string, string>) => void };

type Option = { id: string; label: string; status: string; statusText: string; kickoff: string; competition: string; search: string };

const UNRESOLVED = new Set(["SCHEDULED", "LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED"]);

export function ResultRecoveryPanel({ date: initialDate, latest, disabled, onStart }: Props) {
  const [date, setDate] = useState(initialDate);
  const metric = (key: string) => {
    const value = latest?.summary[key];
    return typeof value === "number" ? value.toLocaleString("en-GB") : "—";
  };
  return <section className="coverage-panel" aria-labelledby="result-recovery-title">
    <header><div><small>Results</small><h2 id="result-recovery-title">Result recovery</h2></div>{latest && <span>Last check {formatTime(latest.finished_at)}</span>}</header>
    <dl className="grid-cols-2!" aria-label="Result recovery summary">
      <Metric term="Results missing" value={metric("overdue")} />
      <Metric term="Currently being checked" value={metric("runnable")} />
      <Metric term="Recently recovered" value={metric("recovered")} />
      <Metric term="Requiring manual review" value={metric("identity_pending")} />
    </dl>
    <div className="sync-controls flex-wrap">
      <button type="button" className="min-h-9 bg-[var(--primary)] px-4 font-extrabold text-[#003824] disabled:opacity-40" disabled={disabled} onClick={() => onStart({})}>Retry unresolved results</button>
      <label>Date<input type="date" value={date} onChange={(event) => setDate(event.target.value)} /></label>
      <button type="button" className="min-h-9 border px-4 font-semibold disabled:opacity-40" disabled={disabled || !date} onClick={() => onStart({ date })}>Recover results for this date</button>
    </div>
    <FixturePicker date={date} disabled={disabled} onRecheck={(id) => onStart({ fixture_id: id })} />
    <p className="px-3 pb-3 text-sm">Conflicting results and unverified identities are reviewed in the <a className="underline" href="/admin/resolution">Resolution Center</a>.</p>
    {latest && <details className="px-3 pb-3"><summary>Technical evidence</summary><pre className="max-h-64 overflow-auto text-xs">{JSON.stringify(latest.summary, null, 2)}</pre></details>}
  </section>;
}

function FixturePicker({ date, disabled, onRecheck }: { date: string; disabled: boolean; onRecheck: (fixtureId: string) => void }) {
  const [options, setOptions] = useState<Option[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState("");
  const [unresolvedOnly, setUnresolvedOnly] = useState(true);
  const [prevDate, setPrevDate] = useState(date);
  if (date !== prevDate) {
    setPrevDate(date);
    if (!date) {
      setOptions(null);
      setSelected("");
      setError(null);
    }
  }
  useEffect(() => {
    if (!date) return;
    const controller = new AbortController();
    api.fixtureDay(new URLSearchParams({ date, timezone: DISPLAY_TIME_ZONE }), controller.signal)
      .then((day) => {
        if (controller.signal.aborted) return;
        setOptions(day.groups.flatMap((group) => group.fixtures.map((fixture) => option(fixture, group.competition.name))));
        setError(null);
        setSelected("");
      })
      .catch(() => { if (!controller.signal.aborted) { setOptions(null); setError("Fixtures for this date could not be loaded."); } });
    return () => controller.abort();
  }, [date]);
  const matches = useMemo(() => {
    const words = search.toLowerCase().split(/\s+/).filter(Boolean);
    return (options ?? []).filter((item) => (!unresolvedOnly || UNRESOLVED.has(item.status)) && words.every((word) => item.search.includes(word))).slice(0, 50);
  }, [options, search, unresolvedOnly]);
  const selectedVisible = Boolean(selected && matches.some((item) => item.id === selected));
  return <fieldset className="mx-3 mb-3 grid gap-2 border p-3">
    <legend className="px-1 text-sm font-semibold">Recheck one fixture</legend>
    <div className="flex flex-wrap items-end gap-3">
      <label className="grid gap-1 text-sm">Search team or competition
        <input type="search" className="h-9 border px-2" value={search} placeholder="e.g. Arsenal Premier" onChange={(event) => setSearch(event.target.value)} aria-controls={matches.length > 0 ? "recovery-fixture-options" : undefined} />
      </label>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={unresolvedOnly} onChange={(event) => setUnresolvedOnly(event.target.checked)} />Only fixtures without a result</label>
    </div>
    {error && <p role="alert" className="text-sm">{error}</p>}
    {options && matches.length > 0 && <select id="recovery-fixture-options" aria-label="Fixture" size={Math.min(6, Math.max(2, matches.length))} className="w-full border p-1 text-sm"
      value={selected} onChange={(event) => setSelected(event.target.value)}>
      {matches.map((item) => <option key={item.id} value={item.id}>{item.label} · {item.competition} · {item.kickoff} · {item.statusText}</option>)}
    </select>}
    {options && matches.length === 0 && <p className="text-sm">No fixtures match.</p>}
    <button type="button" className="w-fit min-h-9 border px-4 font-semibold disabled:opacity-40" disabled={disabled || !selectedVisible} onClick={() => onRecheck(selected)}>Recheck result</button>
  </fieldset>;
}

const STATUS_TEXT: Record<string, string> = {
  SCHEDULED: "no result yet", LIVE: "live", HALF_TIME: "half-time", SUSPENDED: "suspended", INTERRUPTED: "interrupted",
  FINISHED: "finished", AWARDED: "awarded", POSTPONED: "postponed", CANCELLED: "cancelled", ABANDONED: "abandoned",
};

function option(fixture: Fixture, competition: string): Option {
  const label = `${fixture.home.name} v ${fixture.away.name}`;
  const kickoff = new Intl.DateTimeFormat("en-GB", { timeStyle: "short", timeZone: DISPLAY_TIME_ZONE }).format(new Date(fixture.kickoff_at));
  return { id: fixture.id, label, status: fixture.status, statusText: STATUS_TEXT[fixture.status] ?? fixture.status.toLowerCase(), kickoff, competition, search: `${label} ${competition}`.toLowerCase() };
}

function Metric({ term, value }: { term: string; value: string }) { return <div><dt>{term}</dt><dd>{value}</dd></div>; }
