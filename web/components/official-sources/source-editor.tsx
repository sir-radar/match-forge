"use client";

import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { ActionButton } from "@/components/external-sources/owner-actions";
import { Input } from "@/components/ui/input";
import { postEdit, type OfficialEditPlan } from "@/lib/official-source-actions";
import type { OfficialResourceLink, OfficialSourceState, OfficialWorkspace } from "@/lib/official-sources";
import { formatCompetitionDisplayName } from "@/lib/competition-display";

// Edit an existing official source. Preview asks the API for the diff, the
// checks and the effect on status and schedule without writing; Save applies
// exactly the previewed values under the revision the form was opened at.

export type DetectedTable = { index: number; kind: string; headers: string[]; sample_rows: string[][]; suggested_mapping?: Record<string, unknown> | null };

const REGIONS = ["EUROPE", "AFRICA", "AMERICAS", "ASIA", "OCEANIA", "GLOBAL"];
const GENDERS: Array<[string, string]> = [["", "Not recorded"], ["WOMEN", "Women"], ["MEN", "Men"], ["MIXED", "Mixed"]];
const TYPES = ["", "LEAGUE", "CLUB_CUP", "NATIONAL_TEAM"];
const AGES = ["", "SENIOR", "U23", "U21", "U20", "U19", "U17", "YOUTH"];
const BASES: Array<[string, string]> = [["", "Unknown"], ["REGULATION_90", "Regulation (90 minutes)"], ["EXTRA_TIME", "After extra time"], ["PENALTY_SHOOTOUT", "Including penalty shoot-out"]];
const MAPPED_FIELDS: Array<[string, string]> = [["date", "Date"], ["time", "Kick-off time"], ["home", "Home team"], ["away", "Away team"],
  ["score", "Score (e.g. 2-1)"], ["home_goals", "Home goals"], ["away_goals", "Away goals"], ["round", "Round"]];

type Form = Omit<OfficialSourceState, "ownership_evidence_urls" | "evidence_urls" | "extraction"> & {
  ownership: string; evidence: string; extraction: string;
};

function toForm(state: OfficialSourceState): Form {
  const { ownership_evidence_urls, evidence_urls, extraction, ...rest } = state;
  return { ...rest, resources: state.resources.map((link) => ({ ...link })), ownership: ownership_evidence_urls.join("\n"),
    evidence: evidence_urls.join("\n"), extraction: extraction ? JSON.stringify(extraction, null, 1) : "" };
}

function lines(value: string) {
  return value.split(/\s+/).filter(Boolean);
}

function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) {
    if (!value.length) return "—";
    return value.map((item) => typeof item === "object" && item !== null && "url" in item
      ? `${(item as OfficialResourceLink).primary ? "★ " : ""}${(item as OfficialResourceLink).url} (${(item as OfficialResourceLink).role})`
      : String(item)).join("\n");
  }
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

export function SourceEditor({ publisher, scope, workspace, prefill, tables, closeHref }: {
  publisher: string; scope: string; workspace: OfficialWorkspace; closeHref: string;
  prefill?: { url: string; role: string } | null; tables: DetectedTable[];
}) {
  const initial = useMemo(() => {
    const form = toForm(workspace.state);
    if (prefill && !form.resources.some((link) => link.url === prefill.url)) {
      form.resources = [{ url: prefill.url, role: prefill.role, primary: true },
        ...form.resources.map((link) => ({ ...link, primary: false }))];
    }
    return form;
  }, [workspace.state, prefill]);
  const [form, setForm] = useState<Form>(initial);
  const [note, setNote] = useState("");
  const [plan, setPlan] = useState<OfficialEditPlan | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [saved, setSaved] = useState(false);
  const roles = Object.entries(workspace.resource_roles);

  const update = (change: Partial<Form>) => { setForm({ ...form, ...change }); setPlan(null); setSaved(false); };
  const text = (name: keyof Form) => ({
    value: form[name] as string,
    onChange: (event: { target: { value: string } }) => update({ [name]: event.target.value } as Partial<Form>),
  });
  const setResource = (index: number, change: Partial<OfficialResourceLink>) => update({
    resources: form.resources.map((link, position) => position === index ? { ...link, ...change }
      : change.primary ? { ...link, primary: false } : link),
  });

  function payload() {
    let extraction: Record<string, unknown> | null = null;
    if (form.extraction.trim()) {
      const parsed = JSON.parse(form.extraction);
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) throw new Error("The extraction mapping must be a JSON object");
      extraction = parsed;
    }
    const { ownership, evidence, extraction: _ignored, ...rest } = form;
    void _ignored;
    return { ...rest, ownership_evidence_urls: lines(ownership), evidence_urls: lines(evidence), extraction };
  }

  async function preview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setPending(true);
    try {
      const result = await postEdit(publisher, scope, { preview: true, revision: workspace.revision, state: payload(), note });
      setPlan(result.plan ?? null);
    } catch (cause) {
      setError(cause instanceof SyntaxError ? "The extraction mapping is not valid JSON" : cause instanceof Error ? cause.message : "Preview failed");
    } finally {
      setPending(false);
    }
  }

  const blocking = plan?.issues.filter((issue) => issue.severity === "BLOCKING") ?? [];
  const warnings = plan?.issues.filter((issue) => issue.severity === "WARNING") ?? [];
  const primaryCount = form.resources.filter((link) => link.primary).length;

  return <form className="grid gap-4" onSubmit={(event) => void preview(event)} aria-labelledby="edit-source-heading">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h3 id="edit-source-heading" className="text-lg font-semibold">Edit source</h3>
      <Link prefetch={false} href={closeHref} className="underline">Close editor</Link>
    </div>
    <p className="mf-muted text-sm">Editing changes this registry record only. Football fixtures and results are never changed here;
      earlier snapshots, runs and decisions keep the resource they were acquired from. Saving records revision {workspace.revision + 1};
      every earlier revision stays restorable.</p>
    {workspace.active_run_id && <p role="status" className="sync-error">A job for this scope is running. You can preview now and save when it finishes.</p>}

    <fieldset className="grid gap-2 border p-3">
      <legend className="font-semibold">Resource URLs</legend>
      <p className="mf-muted text-sm">The primary resource is what inspection and acquisition read. Mark what each page is: an announcement or standings page is not a fixtures feed.</p>
      {form.resources.map((link, index) => <div key={index} className="grid gap-2 border-b pb-2 sm:grid-cols-[1fr_14rem_auto_auto] sm:items-end">
        <label className="grid gap-1 text-sm">Resource {index + 1} URL (HTTPS)
          <Input type="url" required value={link.url} onChange={(event) => setResource(index, { url: event.target.value })} /></label>
        <label className="grid gap-1 text-sm">Purpose
          <select value={link.role} onChange={(event) => setResource(index, { role: event.target.value })}>
            {roles.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
        <label className="flex min-h-11 items-center gap-2 text-sm">
          <input type="radio" name="primary-resource" checked={link.primary} onChange={() => setResource(index, { primary: true })} />Primary</label>
        <button type="button" className="mf-button" disabled={form.resources.length === 1}
          onClick={() => update({ resources: form.resources.filter((_, position) => position !== index)
            .map((item, position, rest) => link.primary && position === 0 && !rest.some((other) => other.primary) ? { ...item, primary: true } : item) })}>
          Remove<span className="sr-only"> resource {index + 1}</span></button>
      </div>)}
      {primaryCount !== 1 && <p role="alert" className="text-sm text-[var(--error)]">Mark exactly one primary resource.</p>}
      <div><button type="button" className="mf-button" disabled={form.resources.length >= 10}
        onClick={() => update({ resources: [...form.resources, { url: "", role: "UNSPECIFIED", primary: false }] })}>Add resource</button></div>
    </fieldset>

    <fieldset className="grid gap-2 border p-3 sm:grid-cols-2">
      <legend className="font-semibold">Competition and scope</legend>
      <label className="grid gap-1 text-sm sm:col-span-2">Competition or scope name<Input required maxLength={200} {...text("name")} /></label>
      <label className="grid gap-1 text-sm">Gender<select {...text("gender")}>{GENDERS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label className="grid gap-1 text-sm">Competition type<select {...text("competition_type")}>{TYPES.map((value) => <option key={value} value={value}>{value || "Not recorded"}</option>)}</select></label>
      <label className="grid gap-1 text-sm">Age category<select {...text("age_category")}>{AGES.map((value) => <option key={value} value={value}>{value || "Not recorded"}</option>)}</select></label>
      <label className="grid gap-1 text-sm">Season<Input maxLength={40} placeholder="2026" {...text("season_label")} /></label>
      <label className="grid gap-1 text-sm">Result score basis<select {...text("score_basis")}>{BASES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label className="grid gap-1 text-sm">Competition code in the resource<Input maxLength={40} {...text("source_competition_code")} /></label>
      <label className="grid gap-1 text-sm">Acquisition route<Input maxLength={200} placeholder="HTML results table, CSV download…" {...text("acquisition_method")} /></label>
      <CompetitionPicker value={form.competition_id} onChange={(competition_id) => update({ competition_id })} />
    </fieldset>

    <fieldset className="grid gap-2 border p-3 sm:grid-cols-2">
      <legend className="font-semibold">Publisher</legend>
      <p className="mf-muted text-sm sm:col-span-2">Shared by every scope of this publisher. The publisher domain ({workspace.canonical_domain}) follows the website.</p>
      <label className="grid gap-1 text-sm">Publisher name<Input required maxLength={200} {...text("publisher_name")} /></label>
      <label className="grid gap-1 text-sm">Official website (HTTPS)<Input required type="url" {...text("website")} /></label>
      <label className="grid gap-1 text-sm">Organizer region<select {...text("region")}>{REGIONS.map((value) => <option key={value}>{value}</option>)}</select></label>
      <label className="grid gap-1 text-sm">Country code<Input maxLength={2} {...text("country_code")} /></label>
      <label className="grid gap-1 text-sm sm:col-span-2">Terms of use URL<Input type="url" {...text("terms_url")} /></label>
      <label className="grid gap-1 text-sm sm:col-span-2">Ownership evidence, one link per line<textarea rows={2} {...text("ownership")} /></label>
    </fieldset>

    <fieldset className="grid gap-2 border p-3 sm:grid-cols-2">
      <legend className="font-semibold">Evidence and kickoff timezone</legend>
      <label className="grid gap-1 text-sm sm:col-span-2">Other evidence links, one per line<textarea rows={3} {...text("evidence")} /></label>
      <label className="grid gap-1 text-sm">Kickoff timezone (IANA, empty for date-only)<Input maxLength={64} placeholder="Asia/Thimphu" {...text("kickoff_timezone")} /></label>
      <label className="grid gap-1 text-sm">Authority that establishes it<Input maxLength={200} disabled={!form.kickoff_timezone} {...text("timezone_authority")} /></label>
      <label className="grid gap-1 text-sm sm:col-span-2">Timezone evidence (HTTPS)<Input type="url" disabled={!form.kickoff_timezone} {...text("timezone_evidence_url")} /></label>
    </fieldset>

    <MappingFields tables={tables} value={form.extraction} onChange={(extraction) => update({ extraction })} />

    <section aria-label="Fixed identifiers" className="mf-muted text-sm">
      <strong>Not editable:</strong> {workspace.immutable_fields.join(", ")}. They identify this source in snapshots, runs and decisions.
    </section>
    <label className="grid gap-1 text-sm">Why are you changing this? (kept in the history)<Input maxLength={1000} value={note} onChange={(event) => { setNote(event.target.value); setPlan(null); setSaved(false); }} /></label>

    {error && <p role="alert" className="text-sm text-[var(--error)]">{error}</p>}
    {plan && <PlanReview plan={plan} blocking={blocking} warnings={warnings} />}
    <div className="flex flex-wrap items-start gap-2">
      <button type="submit" className={plan ? "mf-button" : "mf-button mf-button-primary"} disabled={pending || primaryCount !== 1}>
        {pending ? "Checking…" : plan ? "Preview again" : "Preview changes"}</button>
      {plan && plan.accepted && !saved && <ActionButton label="Save & inspect" owner primary
        progressLabel={`Re-inspection · ${publisher}/${scope}`}
        perform={async () => postEdit(publisher, scope, { preview: false, revision: workspace.revision, state: plan.state, note })}
        onResult={(result) => { setSaved(true); if ((result as { run_error?: string }).run_error) setError((result as { run_error?: string }).run_error!); }} />}
    </div>
    {saved && <p role="status" className="sync-status">Saved as revision {plan?.next_revision}. {plan?.impact.operation === "inspect" ? "Re-inspection is running; this page updates when it finishes." : ""}</p>}
  </form>;
}

export function PlanReview({ plan, blocking, warnings }: { plan: OfficialEditPlan; blocking: OfficialEditPlan["issues"]; warnings: OfficialEditPlan["issues"] }) {
  return <section className="grid gap-2 border p-3" aria-labelledby="edit-preview" role="status">
    <h4 id="edit-preview" className="font-semibold">{plan.rollback_to ? `Restore revision ${plan.rollback_to}` : "Preview"}: revision {plan.revision} → {plan.next_revision}</h4>
    {plan.changes.length > 0 && <div role="region" aria-label="Changes" tabIndex={0} className="overflow-x-auto">
      <table className="w-full text-left text-sm [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
        <thead><tr><th scope="col">Field</th><th scope="col">Now</th><th scope="col">After saving</th></tr></thead>
        <tbody>{plan.changes.map((change) => <tr key={change.field} className="align-top">
          <th scope="row">{change.label}</th>
          <td className="whitespace-pre-wrap break-all"><del>{show(change.before)}</del></td>
          <td className="whitespace-pre-wrap break-all"><ins>{show(change.after)}</ins></td></tr>)}</tbody>
      </table></div>}
    {blocking.length > 0 && <ul className="sync-error grid gap-1 text-sm">{blocking.map((issue, index) => <li key={index}><strong>Cannot save:</strong> {issue.message}</li>)}</ul>}
    {warnings.length > 0 && <ul className="grid gap-1 text-sm">{warnings.map((issue, index) => <li key={index}><strong>Check:</strong> {issue.message}</li>)}</ul>}
    <dl className="grid gap-1 text-sm">
      <div><dt className="inline font-semibold">Status </dt><dd className="inline">{plan.impact.status_before}{plan.impact.status_after !== plan.impact.status_before && ` → ${plan.impact.status_after}`}</dd></div>
      <div><dt className="inline font-semibold">After saving </dt><dd className="inline">{plan.impact.summary}</dd></div>
      <div><dt className="inline font-semibold">Schedule </dt><dd className="inline">{plan.impact.schedule}</dd></div>
      <div><dt className="inline font-semibold">Kept as evidence </dt><dd className="inline">{plan.impact.snapshots_retained} snapshots and {plan.impact.result_decisions_retained} result decisions stay attributed to the resource they came from.</dd></div>
      {plan.impact.adapter_reset && <div><dd>The current adapter is cleared; inspection detects the adapter for the new resource.</dd></div>}
      {plan.impact.publisher_scopes_affected > 1 && <div><dd>Publisher changes apply to all {plan.impact.publisher_scopes_affected} scopes of this publisher.</dd></div>}
    </dl>
  </section>;
}

type Competition = { competition_id: string; name: string; country: string; season_label: string };

function CompetitionPicker({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const [query, setQuery] = useState("");
  const [options, setOptions] = useState<Competition[]>([]);
  const [error, setError] = useState("");
  const [searching, setSearching] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function search() {
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    setError("");
    setSearching(true);
    try {
      const response = await fetch(`/admin/api/official-sources/competitions?${new URLSearchParams({ q: query })}`, { cache: "no-store", signal: next.signal });
      const body = await response.json().catch(() => ({}));
      if (next.signal.aborted) return;
      if (!response.ok || !Array.isArray(body.competitions)) { setError(typeof body.error === "string" ? body.error : "Search failed"); return; }
      setOptions(body.competitions as Competition[]);
    } catch (cause) {
      if (next.signal.aborted) return;
      setError(cause instanceof Error ? cause.message : "Search failed");
    } finally {
      if (!next.signal.aborted) setSearching(false);
    }
  }
  return <div className="grid gap-2 sm:col-span-2">
    <div className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1 text-sm">Find a MatchForge competition<Input value={query} onChange={(event) => setQuery(event.target.value)} maxLength={100}
        onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); if (!searching && query.trim().length >= 2) void search(); } }} /></label>
      <button type="button" className="mf-button" disabled={searching || query.trim().length < 2} onClick={() => void search()}>{searching ? "Searching…" : "Search"}</button>
    </div>
    {error && <span role="alert" className="text-sm text-[var(--error)]">{error}</span>}
    <label className="grid gap-1 text-sm">Mapped competition
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">Not mapped</option>
        {value && !options.some((item) => item.competition_id === value) && <option value={value}>Current mapping ({value.slice(0, 8)}…)</option>}
        {options.map((item) => <option key={item.competition_id} value={item.competition_id}>{formatCompetitionDisplayName(item.country, item.name)} · {item.season_label}</option>)}
      </select></label>
  </div>;
}

// Guided mapping for the HTML/PDF table adapters: pick a detected table and
// the header for each field; the JSON stays editable for anything else.
function MappingFields({ tables, value, onChange }: { tables: DetectedTable[]; value: string; onChange: (value: string) => void }) {
  const [tableIndex, setTableIndex] = useState(tables.find((table) => table.kind === "RESULTS")?.index ?? tables[0]?.index ?? 0);
  const table = tables.find((item) => item.index === tableIndex);
  let current: { columns?: Record<string, string>; date_formats?: string[] } = {};
  try { current = value.trim() ? JSON.parse(value) : {}; } catch { /* the textarea shows the error on preview */ }
  const columns = current.columns ?? {};
  function set(field: string, header: string) {
    const next = { ...columns, [field]: header };
    if (!header) delete next[field];
    onChange(JSON.stringify({ version: 1, columns: next, date_formats: current.date_formats ?? ["%d/%m/%Y"], table_index: tableIndex }, null, 1));
  }
  return <fieldset className="grid gap-2 border p-3">
    <legend className="font-semibold">Extraction mapping (HTML or PDF results table)</legend>
    {!tables.length ? <p className="mf-muted text-sm">The last inspection found no table on the primary resource. A mapping applies only to pages with a results table.</p>
      : <>
        <label className="grid max-w-md gap-1 text-sm">Table on the page
          <select value={tableIndex} onChange={(event) => setTableIndex(Number(event.target.value))}>
            {tables.map((item) => <option key={item.index} value={item.index}>Table {item.index + 1}: {item.kind.toLowerCase()} ({item.headers.slice(0, 4).join(", ")}…)</option>)}
          </select></label>
        {table?.kind === "STANDINGS" && <p className="text-sm">This is a standings table; it cannot produce match results.</p>}
        {table && <div className="grid gap-2 sm:grid-cols-4">{MAPPED_FIELDS.map(([field, label]) => <label key={field} className="grid gap-1 text-sm">{label}
          <select value={columns[field] ?? ""} onChange={(event) => set(field, event.target.value)}>
            <option value="">Not mapped</option>{table.headers.filter(Boolean).map((header) => <option key={header} value={header}>{header}</option>)}
          </select></label>)}</div>}
        {table?.suggested_mapping && <div><button type="button" className="mf-button" onClick={() => onChange(JSON.stringify(table.suggested_mapping, null, 1))}>Use the suggested mapping</button></div>}
      </>}
    <label className="grid gap-1 text-sm">Mapping JSON (leave empty for adapters without a mapping)
      <textarea rows={4} spellCheck={false} value={value} onChange={(event) => onChange(event.target.value)}
        placeholder='{"version":1,"columns":{"date":"Date","home":"Home","away":"Away","score":"Score"},"date_formats":["%d/%m/%Y"]}' /></label>
  </fieldset>;
}
