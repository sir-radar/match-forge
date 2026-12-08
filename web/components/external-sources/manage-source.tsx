"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Input } from "@/components/ui/input";
import { safeHttpUrl } from "@/lib/url";
import { ActionButton, JobProgress, postSourceAction } from "./owner-actions";
import type { ManagedSourceData, SourceReview } from "./source-management";

const controls = "flex flex-wrap items-end gap-3";
const field = "grid gap-1 text-sm";
const select = "h-9 rounded-sm border border-[var(--highest)] bg-[var(--lowest)] px-2";
const DEFAULT_TIMEZONE = "Africa/Lagos";
const DEFAULT_HOUR = 9;

// Add Source: one submission creates the draft, checks the website, detects a
// mapping and previews the predictions it finds.
export function AddExternalSource({ day }: { day: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [existing, setExisting] = useState("");
  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    setError("");
    setExisting("");
    setBusy(true);
    try {
      const response = await fetch("/admin/api/external-sources/actions", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "onboard", url: fields.get("url"), name: fields.get("name") ?? "", date: day, timezone: fields.get("timezone") || DEFAULT_TIMEZONE }),
      });
      const result = await response.json().catch(() => ({}));
      if (typeof result.source === "string" && response.status === 409) setExisting(result.source);
      if (!response.ok) throw new Error(typeof result.error === "string" ? result.error : "The source could not be added");
      const query = new URLSearchParams({ date: day, manage: result.source, ...(result.run_id ? { run: result.run_id } : {}) });
      router.push(`?${query}#manage-source`);
      if (typeof result.error === "string") setError(result.error);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The source could not be added");
    } finally {
      setBusy(false);
    }
  }
  return <form className="mb-4 grid gap-2 rounded border border-[var(--line)] p-4" onSubmit={add} aria-labelledby="add-source-heading">
    <h2 id="add-source-heading" className="text-base">Add a prediction source</h2>
    <div className={controls}>
      <label className={`${field} min-w-0 flex-1 basis-64`}>Website address
        <Input name="url" type="url" required maxLength={1024} placeholder="https://example.com/predictions" />
      </label>
      <button className="mf-button mf-button-primary" disabled={busy} aria-busy={busy || undefined}>{busy ? "Adding…" : "Add Source"}</button>
    </div>
    <details>
      <summary className="cursor-pointer text-sm">More options</summary>
      <div className={`${controls} mt-2`}>
        <label className={field}>Display name<Input name="name" maxLength={120} placeholder="Uses the website name" /></label>
        <label className={field}>Website timezone<Input name="timezone" maxLength={100} defaultValue={DEFAULT_TIMEZONE} /></label>
      </div>
    </details>
    <p className="mf-muted text-sm">MatchForge checks the website, detects its prediction table and shows a preview before anything is collected.</p>
    {error && <p role="alert">{error} {existing && <a className="underline" href={`?${new URLSearchParams({ date: day, manage: existing })}#manage-source`}>Open it</a>}</p>}
  </form>;
}

type Preview = { review: SourceReview; rows: Record<string, unknown>[] };

function latestPreview(reviews: SourceReview[]): Preview | null {
  for (const review of reviews) {
    const rows = review.evidence.rows;
    if (Array.isArray(rows) && rows.length) return { review, rows: rows as Record<string, unknown>[] };
  }
  return null;
}

function hostname(url: string) {
  try { return new URL(url).hostname; } catch { return url; }
}

function readable(value: unknown) {
  return typeof value === "string" ? value.replaceAll("_", " ").toLowerCase() : "";
}

// The plain-language state of the source.
function setupSummary(source: ManagedSourceData) {
  const inspection = source.reviews.find((review) => review.operation === "INSPECT");
  const issue = typeof inspection?.evidence.issue === "string" ? inspection.evidence.issue : "";
  if (source.lifecycle === "RETIRED") return "Retired. Its history and collected predictions are kept. Approve it again to reconfigure.";
  if (source.lifecycle === "CUSTOM_ADAPTER_REQUIRED") {
    return `Automatic extraction could not read this website. ${String(inspection?.evidence.explanation ?? "")}. Map it manually under Advanced settings, or use a reviewed custom adapter for pages that need scripts, login or navigation.`;
  }
  if (inspection?.status === "FAILED") return `The website check failed: ${issue || "the page could not be read"} ${repairAdvice(inspection.evidence.code)}`;
  if (source.lifecycle === "ACTIVE" && source.engine === "DECLARATIVE" && source.candidate_version !== source.approved_version) {
    return `Collecting with approved revision ${source.approved_version}. A changed mapping is waiting for approval.`;
  }
  if (source.lifecycle === "ACTIVE") return "Active. Predictions are collected on schedule.";
  if (source.lifecycle === "PAUSED") return "Paused. No predictions are collected until it resumes.";
  if (!source.configuration && source.engine === "DECLARATIVE") return "Setup is not finished. Check the website to detect its predictions.";
  return "Ready for review. Check the preview, then approve to start collecting.";
}

function repairAdvice(code: unknown) {
  switch (code) {
    case "AUTH_REQUIRED": case "PAID_ONLY": case "ACCESS_DENIED": case "ROBOTS_DENIED":
      return "The website does not permit automated access to this page. Use a public page that allows it.";
    case "RATE_LIMITED":
      return "The website asked MatchForge to slow down. Try again after its cooldown.";
    case "TRANSPORT_FAILED": case "HTTP_ERROR":
      return "The website could not be reached. Try again shortly.";
    default:
      return "Try the website check again, or adjust the mapping under Advanced settings.";
  }
}

function awaitingApproval(source: ManagedSourceData) {
  if (source.engine !== "DECLARATIVE" && source.engine !== "CUSTOM") return false;
  if (source.engine === "DECLARATIVE" && source.candidate_version === null) return false;
  if (source.lifecycle === "CUSTOM_ADAPTER_REQUIRED") return false;
  return source.lifecycle !== "ACTIVE" || (source.engine === "DECLARATIVE" && source.approved_version !== source.candidate_version);
}

export function ManageExternalSource({ source, day, initialRun }: { source: ManagedSourceData; day: string; initialRun?: string }) {
  const router = useRouter();
  const preview = latestPreview(source.reviews);
  const declarative = source.engine === "DECLARATIVE";
  const configured = !declarative || source.candidate_version !== null;
  const needsCheck = declarative && source.lifecycle !== "RETIRED" &&
    (!configured || source.lifecycle === "CUSTOM_ADAPTER_REQUIRED" || source.reviews[0]?.status === "FAILED");
  const act = (action: string, extras: object = {}) => () => postSourceAction(source.code, { action, version: source.candidate_version, ...extras });
  const close = () => router.push(`/admin/external-sources?date=${day}`);

  const sourceHref = safeHttpUrl(source.url);

  return <section id="manage-source" className="space-y-4 rounded border border-[var(--line)] p-4" aria-labelledby="source-management-title">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div>
        <h2 id="source-management-title">{source.name}</h2>
        <p className="mf-muted text-sm">{sourceHref ? <a className="underline" href={sourceHref} rel="noreferrer">{hostname(source.url)}</a> : hostname(source.url)} · {readable(source.lifecycle)}</p>
      </div>
      <button type="button" className="inline-flex min-h-11 items-center underline" onClick={close}>Close<span className="sr-only"> {source.name}</span></button>
    </div>
    <p>{setupSummary(source)}</p>
    {initialRun && <JobProgress runId={initialRun} label="Checking website" />}

    <div className={controls}>
      {needsCheck && <ActionButton primary label={configured ? "Retry website check" : "Complete Setup"} owner={false} perform={act("repair", { date: day })} pendingLabel="Checking…" />}
      {source.lifecycle === "ACTIVE" && <ActionButton label="Pause" owner perform={act("pause")} pendingLabel="Pausing…" />}
      {source.lifecycle === "ACTIVE" && <ActionButton label="Collect now" owner perform={act("collect", { date: day })} pendingLabel="Starting…" progressLabel="Collection" />}
      {source.lifecycle === "PAUSED" && (source.approved_version !== null || source.engine === "CUSTOM") &&
        <ActionButton primary label="Resume" owner perform={act("resume")} pendingLabel="Resuming…" />}
      {declarative && configured && !needsCheck && source.lifecycle !== "RETIRED" &&
        <ActionButton label="Fix Mapping" owner={false} perform={act("repair", { date: day })} pendingLabel="Checking…" progressLabel="Checking website" />}
    </div>

    {preview && <PredictionPreview preview={preview} />}
    {awaitingApproval(source) && <ApprovalCard key={`${source.candidate_version}:${source.rights_review}`} source={source} day={day} preview={preview} />}
    {(declarative || source.engine === "CUSTOM") && source.lifecycle !== "RETIRED" && <AdvancedSettings key={`settings:${source.candidate_version}:${source.schedule_hour}`} source={source} day={day} />}
    <SourceHistory source={source} />
    <div className={controls}>
      {source.lifecycle !== "RETIRED" && source.engine !== "MANUAL" &&
        <ActionButton label="Retire source" owner confirm={`Retire ${source.name}? Collection stops and its history is kept. Reactivating it needs a new approval.`} perform={act("retire", { confirmed: true })} />}
      {source.lifecycle === "DRAFT" && !source.configuration && !source.events.length && !source.reviews.length &&
        <ActionButton label="Remove draft" owner confirm={`Remove the unused draft ${source.name}? This cannot be undone.`}
          perform={async () => { const result = await postSourceAction(source.code, { action: "remove_draft", confirmed: true }); close(); return result; }} />}
    </div>
  </section>;
}

// The second deliberate submission: the owner reviews a concise summary,
// declares access and approves. Two fresh tests and activation follow.
function ApprovalCard({ source, day, preview }: { source: ManagedSourceData; day: string; preview: Preview | null }) {
  const [declared, setDeclared] = useState(false);
  const [note, setNote] = useState("");
  const [hour, setHour] = useState(String(source.schedule_hour ?? DEFAULT_HOUR));
  const timezone = typeof source.configuration?.timezone === "string" ? source.configuration.timezone : DEFAULT_TIMEZONE;
  const markets = [...new Set((preview?.rows ?? []).map((row) => readable(row.market)).filter(Boolean))];
  const perform = () => postSourceAction(source.code, source.activation_ready
    ? { action: "activate", version: source.candidate_version, confirmed: true, note }
    : { action: "approve", version: source.candidate_version, confirmed: true, note, date: day, timezone, schedule_hour: hour === "" ? null : Number(hour) });
  return <section aria-labelledby="approval-heading" className="space-y-3 rounded border border-[var(--primary)] p-4">
    <h3 id="approval-heading">Review &amp; activate</h3>
    <dl className="grid gap-1 text-sm sm:grid-cols-[max-content_1fr] sm:gap-x-4">
      <dt className="font-semibold">Source</dt><dd>{source.name} · {hostname(source.url)}</dd>
      <dt className="font-semibold">Prediction types</dt><dd>{markets.length ? markets.join(", ") : source.engine === "CUSTOM" ? "Reported by the reviewed adapter" : "None found in the preview yet"}</dd>
      <dt className="font-semibold">Examples</dt><dd>{preview ? `${preview.rows.length} predictions in the latest preview` : "No preview yet"}</dd>
      <dt className="font-semibold">What happens</dt><dd>{source.activation_ready
        ? "Tests on two dates already passed after the access review. Approving activates this revision now."
        : "MatchForge records your access decision, tests two dates, and activates only if both pass and at least one has predictions."}</dd>
    </dl>
    <div className={controls}>
      {!source.activation_ready && <label className={field}>Daily collection time ({timezone})
        <select className={select} value={hour} onChange={(event) => setHour(event.target.value)}>
          <option value="">No schedule</option>
          {Array.from({ length: 24 }, (_, value) => <option key={value} value={value}>{String(value).padStart(2, "0")}:00</option>)}
        </select>
      </label>}
      <label className={`${field} min-w-0 flex-1 basis-60`}>Note (optional)<Input value={note} maxLength={500} onChange={(event) => setNote(event.target.value)} /></label>
    </div>
    <label className="flex items-start gap-2 text-sm">
      <input type="checkbox" className="mt-1" checked={declared} onChange={(event) => setDeclared(event.target.checked)} />
      <span>I confirm this website publishes these predictions publicly, its terms and robots policy permit automated collection, and no login or payment is required.</span>
    </label>
    <ActionButton primary label="Approve & Activate" owner disabled={!declared} perform={perform} pendingLabel="Starting tests…" progressLabel="Testing two dates and activating" />
  </section>;
}

function PredictionPreview({ preview }: { preview: Preview }) {
  const fields = ["prediction_date", "competition", "home_team", "away_team", "market", "selection"];
  const when = preview.review.prediction_date ?? (typeof preview.review.evidence.preview_date === "string" ? preview.review.evidence.preview_date : "");
  return <section aria-labelledby="preview-heading" className="space-y-2">
    <h3 id="preview-heading">Example predictions</h3>
    <p className="mf-muted text-sm">From the latest {preview.review.operation === "TEST" ? "test" : "website check"}{when ? ` for ${when}` : ""}; {Math.min(8, preview.rows.length)} of {preview.rows.length} shown.</p>
    <div className="overflow-x-auto" role="region" aria-label="Prediction preview" tabIndex={0}>
      <table className="w-full min-w-max text-left text-sm [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
        <thead><tr>{fields.map((name) => <th key={name} scope="col">{name.replaceAll("_", " ")}</th>)}</tr></thead>
        <tbody>{preview.rows.slice(0, 8).map((row, index) => <tr key={index}>
          {fields.map((name) => <td key={name}>{typeof row[name] === "string" && row[name] ? (name === "market" || name === "selection" ? readable(row[name]) : String(row[name])) : "—"}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
  </section>;
}

const EMPTY_MAPPING = {
  version: 1, engine: "html", timezone: DEFAULT_TIMEZONE, rows: "tr", section: "", date_format: "iso", date_prefix: "",
  fixture_separator: " - ", selection_format: "plain", empty: "", page_path: "", next_page: "",
  max_pages: 1, aliases: {}, fields: { home: "", away: "", date: "", selection: "" },
};

function aliasLines(configuration: Record<string, unknown> | null) {
  return Object.entries((configuration?.aliases ?? {}) as Record<string, string>).map(([from, to]) => `${from} = ${to}`).join("\n");
}

// The mapping as it would be saved, or undefined when nothing changed.
function changedMapping(configuration: Record<string, unknown> | null, original: Record<string, unknown> | null, aliasText: string) {
  if (!configuration) return undefined;
  const pairs = aliasText.split("\n").filter((line) => line.trim()).map((line) => line.split("=").map((part) => part.trim()));
  if (pairs.some((pair) => pair.length !== 2 || !pair[0] || !pair[1])) throw new Error("Enter one source label = normalized selection per line.");
  const fields = Object.fromEntries(Object.entries((configuration.fields ?? {}) as Record<string, string>).filter(([, value]) => value));
  const next = { ...configuration, fields, aliases: Object.fromEntries(pairs) };
  return JSON.stringify(next) === JSON.stringify(original) ? undefined : next;
}

// Related edits saved together. A changed mapping becomes a new candidate and
// is previewed straight away; the approved revision keeps collecting.
function AdvancedSettings({ source, day }: { source: ManagedSourceData; day: string }) {
  const [configuration, setConfiguration] = useState<Record<string, unknown> | null>(source.configuration);
  const [hour, setHour] = useState(source.schedule_hour?.toString() ?? "");
  const [aliasText, setAliasText] = useState(() => aliasLines(source.configuration));
  const [problem, setProblem] = useState("");
  const [previewRun, setPreviewRun] = useState<string | null>(null);
  const declarative = source.engine === "DECLARATIVE";

  async function save() {
    setProblem("");
    let changed: Record<string, unknown> | undefined;
    try {
      changed = declarative ? changedMapping(configuration, source.configuration, aliasText) : undefined;
    } catch (cause) {
      setProblem(cause instanceof Error ? cause.message : "Check the mapping");
      return;
    }
    const result = await postSourceAction(source.code, {
      action: "save", version: source.candidate_version, schedule_hour: hour === "" ? null : Number(hour),
      ...(changed ? { configuration: changed } : {}),
    });
    if (changed) {
      const run = await postSourceAction(source.code, { action: "preview", date: day });
      if (run.run_id) setPreviewRun(run.run_id);
    }
    return result;
  }

  const update = (name: string, value: unknown) => setConfiguration((current) => current && { ...current, [name]: value });
  const fields = (configuration?.fields ?? {}) as Record<string, string>;
  return <details className="rounded border border-[var(--line)] p-3">
    <summary className="cursor-pointer font-semibold">Advanced settings</summary>
    <div className="mt-3 space-y-3">
      <p className="mf-muted text-sm">Changing the mapping creates a new revision and previews it. The approved revision keeps collecting until you approve the change.</p>
      <div className={controls}>
        <label className={field}>Daily collection hour
          <select className={select} value={hour} onChange={(event) => setHour(event.target.value)}>
            <option value="">No schedule</option>
            {Array.from({ length: 24 }, (_, value) => <option key={value} value={value}>{String(value).padStart(2, "0")}:00</option>)}
          </select>
        </label>
        {configuration && declarative && <label className={field}>Website timezone<Input value={String(configuration.timezone ?? "")} maxLength={100} onChange={(event) => update("timezone", event.target.value)} /></label>}
      </div>
      {declarative && !configuration && <button type="button" className="mf-button" onClick={() => setConfiguration(EMPTY_MAPPING)}>Start manual mapping</button>}
      {declarative && configuration && <fieldset className="space-y-3">
        <legend className="font-semibold">Extraction mapping</legend>
        <div className={controls}>
          <label className={field}>Format<select className={select} value={String(configuration.engine)} onChange={(event) => update("engine", event.target.value)}>
            {["html", "json", "embedded_json", "csv", "xml"].map((engine) => <option key={engine}>{engine}</option>)}
          </select></label>
          {["home", "away", "fixture", "competition", "selection", "date", "reference", "kickoff"].map((name) => <label key={name} className={field}>{name}
            <Input value={fields[name] ?? ""} maxLength={160} onChange={(event) => update("fields", { ...fields, [name]: event.target.value })} className="w-40" />
          </label>)}
        </div>
        <div className={controls}>
          {["rows", "section", "date_prefix", "page_path", "next_page", "empty"].map((name) => <label key={name} className={field}>{name.replaceAll("_", " ")}
            <Input value={String(configuration[name] ?? "")} onChange={(event) => update(name, event.target.value)} className="w-40" />
          </label>)}
          <label className={field}>Page limit<Input type="number" min={1} max={5} value={Number.isFinite(Number(configuration.max_pages)) ? Number(configuration.max_pages) : 1} onChange={(event) => {
            const parsed = Number.parseInt(event.target.value, 10);
            if (!Number.isNaN(parsed)) update("max_pages", Math.min(5, Math.max(1, parsed)));
          }} className="w-20" /></label>
          <label className={field}>Date format<select className={select} value={String(configuration.date_format)} onChange={(event) => update("date_format", event.target.value)}>
            <option value="iso">YYYY-MM-DD</option><option value="day_month_year">DD.MM.YYYY</option><option value="day_month_short_year">DD.MM.YY</option>
          </select></label>
          <label className={field}>Fixture separator<select className={select} value={String(configuration.fixture_separator)} onChange={(event) => update("fixture_separator", event.target.value)}>
            <option value=" - ">Hyphen</option><option value=" – ">En dash</option><option value=" vs ">vs</option>
          </select></label>
          <label className={field}>Selection format<select className={select} value={String(configuration.selection_format)} onChange={(event) => update("selection_format", event.target.value)}>
            <option value="plain">Selection only</option><option value="score_suffix">Selection with score suffix</option><option value="match_cell">Grouped match cell</option>
          </select></label>
        </div>
        <label className={field}>Market labels (optional)<textarea className="rounded-sm border border-[var(--highest)] bg-[var(--lowest)] p-2" value={aliasText}
          onChange={(event) => setAliasText(event.target.value)} placeholder="Local label = Home" maxLength={2048} /></label>
      </fieldset>}
      {problem && <p role="alert">{problem}</p>}
      <ActionButton primary label="Save Changes" owner perform={save} pendingLabel="Saving…" />
      {previewRun && <JobProgress runId={previewRun} label="Previewing changes" />}
    </div>
  </details>;
}

function reviewLabel(review: SourceReview) {
  if (review.operation === "TEST") return `Test ${review.prediction_date}`;
  return review.evidence.mode === "preview" ? "Preview" : "Website check";
}

// Says how much of a history the recent window leaves out.
function Window({ shown, total, what }: { shown: number; total?: number; what: string }) {
  return total !== undefined && total > shown ? <p className="mf-muted">Latest {shown} of {total.toLocaleString("en-GB")} {what}.</p> : null;
}

function SourceHistory({ source }: { source: ManagedSourceData }) {
  if (!source.versions.length && !source.events.length && !source.reviews.length) return null;
  const activated = new Set(source.events.filter((event) => event.action === "activate").map((event) => event.configuration_version));
  return <details className="rounded border border-[var(--line)] p-3">
    <summary className="cursor-pointer font-semibold">History and evidence</summary>
    <div className="mt-3 space-y-3 text-sm">
      {source.versions.length > 0 && <div><h3>Revisions</h3><Window shown={source.versions.length} total={source.version_count} what="revisions" />
        <ul className="grid gap-2">{source.versions.map((version) => <li key={version.version} className="flex flex-wrap items-center gap-2">
          Revision {version.version} · {version.origin.toLowerCase()} · <time dateTime={version.created_at}>{version.created_at}</time>
          {version.version === source.approved_version && <span className="mf-badge" data-priority="2">approved</span>}
          {version.version === source.candidate_version && version.version !== source.approved_version && <span className="mf-badge">candidate</span>}
          {activated.has(version.version) && version.version !== source.candidate_version && source.engine === "DECLARATIVE" &&
            <ActionButton label="Restore as candidate" owner confirm={`Make revision ${version.version} the candidate? It must be approved again before it collects.`}
              perform={() => postSourceAction(source.code, { action: "restore", version: version.version, confirmed: true })} />}
        </li>)}</ul></div>}
      {source.events.length > 0 && <div><h3>Actions</h3><Window shown={source.events.length} total={source.event_count} what="actions" />
        <ul>{source.events.map((item) => <li key={item.event_id}>{readable(item.action)} · {item.reason} · <time dateTime={item.recorded_at}>{item.recorded_at}</time></li>)}</ul></div>}
      {source.reviews.length > 0 && <div><h3>Checks and tests</h3><Window shown={source.reviews.length} total={source.review_count} what="checks" />
        <ul>{source.reviews.map((review) => <li key={review.review_id}>
          {reviewLabel(review)} · {readable(review.status)}
          {typeof review.evidence.accepted === "number" && ` · ${review.evidence.accepted} predictions`}
          {typeof review.evidence.issue === "string" && ` · ${review.evidence.issue}`}
        </li>)}</ul></div>}
    </div>
  </details>;
}
