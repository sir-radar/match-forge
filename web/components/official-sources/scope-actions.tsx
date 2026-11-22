"use client";

import { useState } from "react";
import { ActionButton } from "@/components/external-sources/owner-actions";
import { Input } from "@/components/ui/input";
import { postOfficial, scopePath } from "@/lib/official-source-actions";
import type { OfficialAction, OfficialScope } from "@/lib/official-sources";

// Renders the backend's action guidance for one scope. Disabled actions show the
// backend's reason; the browser never decides eligibility itself.

const CONFIRM: Record<string, string> = {
  admit: "Admit this scope for acquisition? Its snapshots are kept as evidence; canonical results stay gated by G1/G2.",
  reject: "Reject this candidate? Discovery will not nominate it again.",
  retire: "Retire this scope? Scheduled acquisition stops.",
};
const FORM_ACTIONS = new Set(["map", "enable", "schedule", "backfill"]);
const SCORE_BASES = ["REGULATION_90", "EXTRA_TIME", "PENALTY_SHOOTOUT"];

type Competition = { competition_id: string; name: string; country: string; season_label: string };

export function ScopeActions({ scope }: { scope: OfficialScope }) {
  const [open, setOpen] = useState<string | null>(null);
  const send = (action: string, extra: object = {}) => postOfficial(scopePath(scope.publisher_code, scope.scope_code), {
    action, revision: scope.revision, confirmed: CONFIRM[action] !== undefined, ...extra,
  });
  const buttons = scope.actions.filter((item) => !FORM_ACTIONS.has(item.action));
  const forms = scope.actions.filter((item) => FORM_ACTIONS.has(item.action));
  return <div className="grid gap-2">
    <div className="flex flex-wrap gap-2">
      {buttons.filter((item) => item.enabled).map((item) => <ActionButton key={item.action} label={item.label}
        owner={item.requires_owner_approval} confirm={CONFIRM[item.action]} primary={item.action === "admit" || item.action === "run"}
        progressLabel={`${item.label} · ${scope.publisher_code}/${scope.scope_code}`} perform={() => send(item.action)} />)}
      {forms.filter((item) => item.enabled).map((item) => <button key={item.action} type="button" className="mf-button"
        aria-expanded={open === item.action} onClick={() => setOpen(open === item.action ? null : item.action)}>{item.label}</button>)}
    </div>
    {open === "map" && <MapForm scope={scope} action={forms.find((item) => item.action === "map")!} send={send} />}
    {(open === "enable" || open === "schedule") && <ScheduleForm scope={scope} action={forms.find((item) => item.action === open)!} send={send} />}
    {open === "backfill" && <BackfillForm action={forms.find((item) => item.action === "backfill")!} send={send} />}
    <Unavailable actions={scope.actions} />
  </div>;
}

function Unavailable({ actions }: { actions: OfficialAction[] }) {
  const blocked = actions.filter((item) => !item.enabled && item.reason && ["admit", "run", "enable"].includes(item.action));
  if (!blocked.length) return null;
  return <ul className="mf-muted text-sm">{blocked.map((item) => <li key={item.action}><strong>{item.label}:</strong> {item.reason}</li>)}</ul>;
}

type Send = (action: string, extra?: object) => ReturnType<typeof postOfficial>;

function MapForm({ scope, action, send }: { scope: OfficialScope; action: OfficialAction; send: Send }) {
  const [query, setQuery] = useState("");
  const [options, setOptions] = useState<Competition[]>([]);
  const [searchError, setSearchError] = useState("");
  const [competition, setCompetition] = useState(scope.competition_id ?? "");
  const [code, setCode] = useState(scope.source_competition_code ?? "");
  const [basis, setBasis] = useState(scope.score_basis ?? "REGULATION_90");
  const [season, setSeason] = useState(scope.season_label ?? "");
  const [evidence, setEvidence] = useState("");
  async function search() {
    setSearchError("");
    const response = await fetch(`/admin/api/official-sources/competitions?${new URLSearchParams({ q: query })}`, { cache: "no-store" });
    const body = await response.json().catch(() => ({}));
    if (!response.ok || !Array.isArray(body.competitions)) { setSearchError(typeof body.error === "string" ? body.error : "Search failed"); return; }
    setOptions(body.competitions as Competition[]);
  }
  return <fieldset className="grid max-w-xl gap-2 border p-3">
    <legend>Map to a MatchForge competition</legend>
    <div className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1 text-sm">Find competition<Input value={query} onChange={(event) => setQuery(event.target.value)} maxLength={100} /></label>
      <button type="button" className="mf-button" disabled={query.trim().length < 2} onClick={() => void search()}>Search</button>
    </div>
    {searchError && <span role="alert" className="text-sm text-[var(--error)]">{searchError}</span>}
    <label className="grid gap-1 text-sm">Competition
      <select value={competition} onChange={(event) => setCompetition(event.target.value)}>
        <option value="">Not mapped</option>
        {scope.competition_id && !options.some((item) => item.competition_id === scope.competition_id) &&
          <option value={scope.competition_id}>{scope.competition_name ?? scope.competition_id}</option>}
        {options.map((item) => <option key={item.competition_id} value={item.competition_id}>{item.name} · {item.country} · {item.season_label}</option>)}
      </select>
    </label>
    <label className="grid gap-1 text-sm">Competition code in the resource (CSV Div or football.json code)
      <Input value={code} onChange={(event) => setCode(event.target.value)} maxLength={40} /></label>
    <label className="grid gap-1 text-sm">Score basis the publisher reports
      <select value={basis} onChange={(event) => setBasis(event.target.value)}>{SCORE_BASES.map((value) => <option key={value}>{value}</option>)}</select></label>
    <label className="grid gap-1 text-sm">Season (optional)<Input value={season} onChange={(event) => setSeason(event.target.value)} maxLength={40} /></label>
    <label className="grid gap-1 text-sm">Additional official evidence links, one per line
      <textarea rows={2} value={evidence} onChange={(event) => setEvidence(event.target.value)} /></label>
    <ActionButton label={action.label} owner={action.requires_owner_approval} primary perform={() => send("map", {
      competition_id: competition, source_competition_code: code, score_basis: basis, season_label: season,
      evidence_urls: evidence.split(/\s+/).filter(Boolean),
    })} />
  </fieldset>;
}

function ScheduleForm({ scope, action, send }: { scope: OfficialScope; action: OfficialAction; send: Send }) {
  const [hours, setHours] = useState(String(scope.schedule_interval_hours ?? 24));
  const valid = /^\d+$/.test(hours) && Number(hours) >= 1 && Number(hours) <= 720;
  return <fieldset className="flex flex-wrap items-end gap-2 border p-3">
    <legend>{action.label}</legend>
    <label className="grid gap-1 text-sm">Run every (hours)<Input inputMode="numeric" value={hours} onChange={(event) => setHours(event.target.value)} className="w-24" /></label>
    <ActionButton label={action.label} owner={action.requires_owner_approval} primary disabled={!valid}
      perform={() => send(action.action, { interval_hours: Number(hours) })} />
    <p className="mf-muted w-full text-sm">The API schedules runs itself; no browser needs to stay open.</p>
  </fieldset>;
}

function BackfillForm({ action, send }: { action: OfficialAction; send: Send }) {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  return <fieldset className="flex flex-wrap items-end gap-2 border p-3">
    <legend>Historical backfill</legend>
    <label className="grid gap-1 text-sm">From<Input type="date" value={from} onChange={(event) => setFrom(event.target.value)} /></label>
    <label className="grid gap-1 text-sm">To<Input type="date" value={to} onChange={(event) => setTo(event.target.value)} /></label>
    <ActionButton label={action.label} owner={action.requires_owner_approval} disabled={!from || !to || from > to}
      progressLabel="Official backfill" perform={() => send("backfill", { from_date: from, date: to })} />
  </fieldset>;
}
