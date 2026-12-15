"use client";

import { useEffect, useRef, useState } from "react";
import { ActionButton } from "@/components/external-sources/owner-actions";
import { Input } from "@/components/ui/input";
import { postOfficial, scopePath } from "@/lib/official-source-actions";
import type { OfficialAction, OfficialScope } from "@/lib/official-sources";
import { formatCompetitionDisplayName } from "@/lib/competition-display";

// Renders the backend's action guidance for one scope. Disabled actions show the
// backend's reason; the browser never decides eligibility itself.

const CONFIRM: Record<string, string> = {
  admit: "Admit this scope for acquisition? Its snapshots are kept as evidence; canonical results stay gated by G1/G2.",
  reject: "Reject this candidate? Discovery will not nominate it again.",
  retire: "Retire this scope? Scheduled acquisition stops.",
};
const FORM_ACTIONS = new Set(["map", "timezone", "enable", "schedule", "backfill"]);
// Destructive decisions sit behind a disclosure, below the everyday actions.
const DESTRUCTIVE = new Set(["reject", "retire"]);
const SCORE_BASES = ["REGULATION_90", "EXTRA_TIME", "PENALTY_SHOOTOUT"];

type Competition = { competition_id: string; name: string; country: string; season_label: string };

export function ScopeActions({ scope, only }: { scope: OfficialScope; only?: readonly string[] }) {
  const [open, setOpen] = useState<string | null>(null);
  const actions = only ? scope.actions.filter((item) => only.includes(item.action)) : scope.actions;
  const send = (action: string, extra: object = {}) => postOfficial(scopePath(scope.publisher_code, scope.scope_code), {
    action, revision: scope.revision, confirmed: CONFIRM[action] !== undefined, ...extra,
  });
  const buttons = actions.filter((item) => !FORM_ACTIONS.has(item.action) && !DESTRUCTIVE.has(item.action));
  const forms = actions.filter((item) => FORM_ACTIONS.has(item.action));
  const destructive = actions.filter((item) => DESTRUCTIVE.has(item.action) && item.enabled);
  const button = (item: OfficialAction) => <ActionButton key={item.action} label={item.label}
    owner={item.requires_owner_approval} confirm={CONFIRM[item.action]} primary={item.action === "admit" || item.action === "run"}
    progressLabel={`${item.label} · ${scope.publisher_code}/${scope.scope_code}`} perform={() => send(item.action)} />;
  return <div className="grid gap-2">
    <div className="flex flex-wrap gap-2">
      {buttons.filter((item) => item.enabled).map(button)}
      {forms.filter((item) => item.enabled).map((item) => <button key={item.action} type="button" className="mf-button"
        aria-expanded={open === item.action} onClick={() => setOpen(open === item.action ? null : item.action)}>{item.label}</button>)}
    </div>
    {destructive.length > 0 && <details className="text-sm">
      <summary className="min-h-11 cursor-pointer py-2">More actions</summary>
      <p className="mf-muted">These end or pause work on this scope and ask for confirmation. Its history is kept.</p>
      <div className="flex flex-wrap gap-2">{destructive.map(button)}</div>
    </details>}
    {open === "map" && <MapForm scope={scope} action={forms.find((item) => item.action === "map")!} send={send} />}
    {(open === "enable" || open === "schedule") && <ScheduleForm scope={scope} action={forms.find((item) => item.action === open)!} send={send} />}
    {open === "timezone" && <TimezoneForm scope={scope} action={forms.find((item) => item.action === "timezone")!} send={send} />}
    {open === "backfill" && <BackfillForm action={forms.find((item) => item.action === "backfill")!} send={send} />}
    <Unavailable actions={actions} />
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
  const [searching, setSearching] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const [competition, setCompetition] = useState(scope.competition_id ?? "");
  const [code, setCode] = useState(scope.source_competition_code ?? "");
  const [basis, setBasis] = useState(scope.score_basis ?? "REGULATION_90");
  const [season, setSeason] = useState(scope.season_label ?? "");
  const [evidence, setEvidence] = useState("");
  const initialMapping = scope.extraction ? JSON.stringify(scope.extraction, null, 1) : "";
  const [mapping, setMapping] = useState(initialMapping);
  const mappingError = mappingProblem(mapping);
  async function search() {
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    setSearchError("");
    setSearching(true);
    try {
      const response = await fetch(`/admin/api/official-sources/competitions?${new URLSearchParams({ q: query })}`, { cache: "no-store", signal: next.signal });
      const body = await response.json().catch(() => ({}));
      if (next.signal.aborted) return;
      if (!response.ok || !Array.isArray(body.competitions)) { setSearchError(typeof body.error === "string" ? body.error : "Search failed"); return; }
      setOptions(body.competitions as Competition[]);
    } catch (cause) {
      if (next.signal.aborted) return;
      setSearchError(cause instanceof Error ? cause.message : "Search failed");
    } finally {
      if (!next.signal.aborted) setSearching(false);
    }
  }
  return <fieldset className="grid max-w-xl gap-2 border p-3">
    <legend>Map to a MatchForge competition</legend>
    <div className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1 text-sm">Find competition<Input value={query} onChange={(event) => setQuery(event.target.value)} maxLength={100}
        onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); if (!searching && query.trim().length >= 2) void search(); } }} /></label>
      <button type="button" className="mf-button" disabled={searching || query.trim().length < 2} onClick={() => void search()}>{searching ? "Searching…" : "Search"}</button>
    </div>
    {searchError && <span role="alert" className="text-sm text-mf-error">{searchError}</span>}
    <label className="grid gap-1 text-sm">Competition
      <select value={competition} onChange={(event) => setCompetition(event.target.value)}>
        <option value="">Not mapped</option>
        {scope.competition_id && !options.some((item) => item.competition_id === scope.competition_id) &&
          <option value={scope.competition_id}>{scope.competition_name ?? scope.competition_id}</option>}
        {options.map((item) => <option key={item.competition_id} value={item.competition_id}>{formatCompetitionDisplayName(item.country, item.name)} · {item.season_label}</option>)}
      </select>
    </label>
    <label className="grid gap-1 text-sm">Competition code in the resource (CSV Div or football.json code)
      <Input value={code} onChange={(event) => setCode(event.target.value)} maxLength={40} /></label>
    <label className="grid gap-1 text-sm">Score basis the publisher reports
      <select value={basis} onChange={(event) => setBasis(event.target.value)}>{SCORE_BASES.map((value) => <option key={value}>{value}</option>)}</select></label>
    <label className="grid gap-1 text-sm">Season (optional)<Input value={season} onChange={(event) => setSeason(event.target.value)} maxLength={40} /></label>
    <label className="grid gap-1 text-sm">Additional official evidence links, one per line
      <textarea rows={2} value={evidence} onChange={(event) => setEvidence(event.target.value)} /></label>
    <label className="grid gap-1 text-sm">Results table mapping for HTML or PDF table adapters (JSON, optional)
      <textarea rows={4} value={mapping} onChange={(event) => setMapping(event.target.value)} spellCheck={false}
        placeholder='{"version":1,"columns":{"date":"Date","time":"Kick-off","home":"Home","away":"Away","score":"Score"},"date_formats":["%d/%m/%Y"]}' />
      {mappingError && <span role="alert" className="text-mf-error">{mappingError}</span>}</label>
    <ActionButton label={action.label} owner={action.requires_owner_approval} primary disabled={Boolean(mappingError)} perform={() => send("map", {
      competition_id: competition, source_competition_code: code, score_basis: basis, season_label: season,
      evidence_urls: evidence.split(/\s+/).filter(Boolean),
      // Omitted keeps the stored mapping; an emptied field clears it.
      ...(mapping === initialMapping ? {} : { extraction: mapping.trim() ? JSON.parse(mapping) : null }),
    })} />
  </fieldset>;
}

// Shape only; the API validates fields, headers and date formats.
function mappingProblem(text: string): string {
  if (!text.trim()) return "";
  try {
    const value = JSON.parse(text);
    return typeof value === "object" && value !== null && !Array.isArray(value) ? "" : "The mapping must be a JSON object";
  } catch {
    return "The mapping is not valid JSON";
  }
}

function ScheduleForm({ scope, action, send }: { scope: OfficialScope; action: OfficialAction; send: Send }) {
  const [hours, setHours] = useState(String(scope.schedule_interval_hours ?? 24));
  const valid = /^\d+$/.test(hours) && Number(hours) >= 1 && Number(hours) <= 720;
  return <fieldset className="flex flex-wrap items-end gap-2 border p-3">
    <legend>{action.label}</legend>
    <label className="grid gap-1 text-sm">Run every (hours)<Input inputMode="numeric" value={hours} onChange={(event) => setHours(event.target.value)} className="w-24" /></label>
    <ActionButton label={action.label} owner={action.requires_owner_approval} primary disabled={!valid}
      perform={() => send(action.action, { interval_hours: Number(hours) })} />
    <p className="mf-muted w-full text-sm">Automatic runs start once a day from 07:00 Africa/Lagos, so hours round up to whole days. No browser needs to stay open.</p>
  </fieldset>;
}

// IANA names only; the API re-validates against its timezone database.
const IANA = /^[A-Za-z][A-Za-z0-9_+-]*(\/[A-Za-z0-9_+-]+){1,2}$/;

function TimezoneForm({ scope, action, send }: { scope: OfficialScope; action: OfficialAction; send: Send }) {
  const [zone, setZone] = useState(scope.kickoff_timezone ?? "");
  const [authority, setAuthority] = useState(scope.kickoff_timezone_evidence?.authority ?? "");
  const [evidence, setEvidence] = useState(scope.kickoff_timezone_evidence?.evidence_url ?? "");
  const [note, setNote] = useState("");
  const clearing = zone.trim() === "";
  const valid = clearing ? note.trim().length > 0 && scope.kickoff_timezone !== null
    : IANA.test(zone.trim()) && authority.trim().length > 0 && evidence.startsWith("https://");
  return <fieldset className="grid max-w-xl gap-2 border p-3">
    <legend>Kickoff timezone</legend>
    <p className="mf-muted text-sm">Local kickoff times in this resource stay date-only until an official authority establishes their timezone.
      Saving re-extracts the retained snapshots; earlier extractions are kept.</p>
    <label className="grid gap-1 text-sm">IANA timezone (for example Europe/Madrid; leave empty to remove)
      <Input value={zone} onChange={(event) => setZone(event.target.value)} maxLength={64} /></label>
    <label className="grid gap-1 text-sm">Authority that establishes it
      <Input value={authority} onChange={(event) => setAuthority(event.target.value)} maxLength={200} disabled={clearing} /></label>
    <label className="grid gap-1 text-sm">Official evidence link (HTTPS)
      <Input value={evidence} onChange={(event) => setEvidence(event.target.value)} disabled={clearing} /></label>
    <label className="grid gap-1 text-sm">Note{clearing && " (required to remove)"}
      <Input value={note} onChange={(event) => setNote(event.target.value)} maxLength={1000} /></label>
    <ActionButton label={action.label} owner={action.requires_owner_approval} primary disabled={!valid}
      progressLabel={`Re-extract · ${scope.publisher_code}/${scope.scope_code}`}
      perform={() => send("timezone", clearing ? { note } : { kickoff_timezone: zone.trim(), timezone_authority: authority.trim(), timezone_evidence_url: evidence.trim(), note })} />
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
