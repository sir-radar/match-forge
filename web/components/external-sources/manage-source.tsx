"use client";

import { useEffect, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import type { ManagedSourceData, SourceReview } from "./source-management";

const button = "mf-button";
const controls = "flex flex-wrap items-end gap-3";
const input = "rounded-sm border border-[var(--line)] bg-[var(--low)] p-2";

async function submit(code: string, data: object, credential?: string) {
  const endpoint = code ? `${encodeURIComponent(code)}/actions` : "actions";
  const response = await fetch(`/admin/api/external-sources/${endpoint}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(credential ? { Authorization: `Bearer ${credential}` } : {}) },
    body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.error === "string" ? result.error : "Source request failed");
  return result as { source?: string; run_id?: string };
}

export function AddExternalSource({ day }: { day: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setError("");
    setBusy(true);
    try {
      const { source } = await submit("", { action: "create", name: fields.get("name"), url: fields.get("url") });
      if (!source) throw new Error("The API did not return a source");
      let run = "";
      try {
        const response = await submit(source, { action: "inspect", timezone: "UTC" });
        run = response.run_id ?? "";
      } finally {
        const query = new URLSearchParams({ date: day, manage: source, ...(run ? { run } : {}) });
        router.push(`?${query}#manage-source`);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Source request failed");
    } finally {
      setBusy(false);
    }
  }
  return <details className="mb-4">
    <summary className="inline-flex min-h-11 cursor-pointer items-center underline">Add Source</summary>
    <form className={controls} onSubmit={create}>
      <label>Prediction page URL<input className={input} name="url" type="url" required maxLength={1024} placeholder="https://" /></label>
      <label>Source name (optional)<input className={input} name="name" maxLength={120} /></label>
      <button className={button} disabled={busy}>Create source draft</button>
      {error && <p role="alert">{error}</p>}
    </form>
  </details>;
}

export function ManageExternalSource({ source, day, initialRun }: { source: ManagedSourceData; day: string; initialRun?: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [date, setDate] = useState(day);
  const [timezone, setTimezone] = useState("UTC");
  const [configuration, setConfiguration] = useState(source.configuration);
  const [credential, setCredential] = useState("");
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [schedule, setSchedule] = useState(source.schedule_hour?.toString() ?? "");
  const [job, setJob] = useState<{ id: string; status: string } | null>(initialRun ? { id: initialRun, status: "QUEUED" } : null);
  const runID = job?.id;

  useEffect(() => {
    if (!runID) return;
    const stream = new EventSource(`/admin/api/external-sources/runs/${encodeURIComponent(runID)}/events`);
    stream.onmessage = (event) => {
      const status = readRunStatus(event.data);
      if (!status) return;
      setJob({ id: runID, status });
      if (["SUCCEEDED", "FAILED", "CANCELLED"].includes(status)) {
        stream.close();
        router.refresh();
      }
    };
    return () => stream.close();
  }, [router, runID]);

  async function apply(action: string, extras: object = {}, owner = false) {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await submit(source.code, {
        action, version: source.candidate_version, ...extras,
        ...(owner ? { reason, confirmed } : {}),
      }, owner ? credential : undefined);
      if (action === "remove_draft") {
        router.push(`/admin/external-sources?date=${day}`);
        return;
      }
      if (result.run_id) setJob({ id: result.run_id, status: "QUEUED" });
      else setNotice("Source updated.");
      if (owner) {
        setCredential("");
        setConfirmed(false);
      }
      router.refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Source request failed");
    } finally {
      setBusy(false);
    }
  }

  async function control(action: "stop" | "retry") {
    if (!job || busy) return;
    setError("");
    setBusy(true);
    try {
      const response = await fetch(`/admin/api/external-sources/runs/${encodeURIComponent(job.id)}/${action}`, {
        method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${credential}` },
        body: "{}",
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error ?? "Job request failed");
      if (payload.run_id && action === "retry") setJob({ id: payload.run_id, status: "QUEUED" });
      setCredential("");
      setConfirmed(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Job request failed");
    } finally {
      setBusy(false);
    }
  }

  const editable = source.engine === "DECLARATIVE";
  const retired = source.lifecycle === "RETIRED";
  const canTest = (editable && !!source.configuration && !!source.rights_review) || source.engine === "CUSTOM";
  const ownerDisabled = busy || !credential || !reason.trim() || !confirmed;
  return <section id="manage-source" className="space-y-4 rounded border border-[var(--line)] p-4" aria-labelledby="source-management-title">
    <h2 id="source-management-title">{source.name}</h2>
    <p>{source.lifecycle.toLowerCase().replaceAll("_", " ")} · {source.engine.toLowerCase()}</p>
    <p className="mf-muted">Candidate {source.candidate_version ?? "unconfigured"} · Approved {source.approved_version ?? "none"}</p>
    {editable && !retired && <div className={controls}>
      <label>Source timezone<input className={input} value={timezone} onChange={(event) => setTimezone(event.target.value)} maxLength={100} /></label>
      <button type="button" className={button} disabled={busy} onClick={() => void apply("inspect", { timezone })}>Inspect website</button>
    </div>}
    {editable && !configuration && <button type="button" className={button} onClick={() => setConfiguration({
      version: 1, engine: "html", timezone, rows: "tr", section: "", date_format: "iso", date_prefix: "",
      fixture_separator: " - ", selection_format: "plain", empty: "", page_path: "", next_page: "",
      max_pages: 1, aliases: {}, fields: { home: "", away: "", date: "", selection: "", competition: "", kickoff: "", reference: "" },
    })}>Start manual mapping</button>}
    {editable && configuration && <MappingEditor configuration={configuration} onChange={setConfiguration} save={(mapping) => void apply("configure", { configuration: mapping })} busy={busy} />}
    {editable && !configuration && source.lifecycle !== "DRAFT" && <p>Use a reviewed Python adapter when the page needs unsupported navigation, rendering, or authentication.</p>}
    {canTest && <div className={controls}>
      <label>Sample day<input className={input} type="date" value={date} onChange={(event) => setDate(event.target.value)} /></label>
      <button type="button" className={button} disabled={busy || !date} onClick={() => void apply("test", { date })}>Test extraction</button>
    </div>}
    {(editable || source.engine === "CUSTOM") && <details>
      <summary className="cursor-pointer">Access review and approval</summary>
      {source.rights_review && <p>Recorded review · {source.rights_review}</p>}
      <div className={controls}>
        <label>Owner credential<input className={input} autoComplete="off" type="password" value={credential} onChange={(event) => setCredential(event.target.value)} /></label>
        <label>Reason<input className={input} value={reason} maxLength={1000} onChange={(event) => setReason(event.target.value)} /></label>
        <label className="flex-row"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />Confirm this action</label>
      </div>
      {!retired && <div className={controls}>
        <label>Daily collection hour (source local time)<input type="number" min={0} max={23} value={schedule} onChange={(event) => setSchedule(event.target.value)} /></label>
        <button type="button" className={button} disabled={ownerDisabled} onClick={() => void apply("schedule", { schedule_hour: schedule === "" ? null : Number(schedule) }, true)}>Save schedule</button>
      </div>}
      {source.lifecycle === "ACTIVE" && <div className={controls}>
        <label>Collection day<input type="date" value={date} onChange={(event) => setDate(event.target.value)} /></label>
        <button type="button" className={button} disabled={ownerDisabled || !date} onClick={() => void apply("collect", { date }, true)}>Run collection</button>
      </div>}
      {job && ["QUEUED", "RUNNING"].includes(job.status) &&
        <button type="button" className={button} disabled={ownerDisabled} onClick={() => void control("stop")}>Cancel job</button>}
      {job && ["FAILED", "CANCELLED"].includes(job.status) &&
        <button type="button" className={button} disabled={ownerDisabled} onClick={() => void control("retry")}>Retry job</button>}
      <p className="mf-muted">Record the access terms and restrictions. Activation requires passing tests on two dates, including a populated sample, after this review.</p>
      <div className={controls}>
        <button type="button" className={button} disabled={ownerDisabled} onClick={() => void apply("review_access", {}, true)}>Record access review</button>
        {source.lifecycle === "ACTIVE" && <button type="button" className={button} disabled={ownerDisabled} onClick={() => void apply("pause", {}, true)}>Pause collection</button>}
        {source.lifecycle === "PAUSED" && (source.approved_version !== null || source.engine === "CUSTOM") &&
          <button type="button" className={button} disabled={ownerDisabled} onClick={() => void apply("resume", {}, true)}>Resume collection</button>}
        {!retired && <button type="button" className={button} disabled={ownerDisabled} onClick={() => void apply("retire", {}, true)}>Retire source</button>}
        {source.lifecycle === "DRAFT" && !source.configuration && !source.events.length && !source.reviews.length &&
          <button type="button" className={button} disabled={ownerDisabled} onClick={() => void apply("remove_draft", {}, true)}>Remove unused draft</button>}
        {canTest && source.rights_review && <button type="button" className={button} disabled={ownerDisabled} onClick={() => void apply("activate", {}, true)}>Approve and activate</button>}
      </div>
    </details>}
    {source.reviews.length > 0 && <SourceReviews reviews={source.reviews}
      onSuggestion={editable ? setConfiguration : undefined} />}
    {source.versions.length > 0 && <details><summary className="cursor-pointer">Configuration history</summary>
      <ul>{source.versions.map((version) => <li key={version.version}>Version {version.version} · {version.origin.toLowerCase()} · {version.created_at}
        {source.events.some((event) => event.action === "activate" && event.configuration_version === version.version) &&
          <button type="button" className={button} disabled={ownerDisabled} onClick={() => void apply("restore", { version: version.version }, true)}>Restore as candidate</button>}</li>)}</ul>
    </details>}
    {source.events.length > 0 && <details><summary className="cursor-pointer">Action history</summary>
      <ul>{source.events.map((item) => <li key={item.event_id}>{item.action.replaceAll("_", " ")} · {item.reason} · {item.recorded_at}</li>)}</ul>
    </details>}
    {job && <p role="status">Source job · {job.status.toLowerCase()}</p>}
    {notice && <p role="status">{notice} <button className={button} type="button" onClick={() => router.refresh()}>Refresh</button></p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}

function readRunStatus(value: string) {
  try {
    const status = JSON.parse(value).status;
    return typeof status === "string" ? status : null;
  } catch {
    return null;
  }
}

function MappingEditor({ configuration, onChange, save, busy }: {
  configuration: Record<string, unknown>;
  onChange: (value: Record<string, unknown>) => void;
  save: (mapping: Record<string, unknown>) => void;
  busy: boolean;
}) {
  const fields = configuration.fields as Record<string, string> | undefined;
  const aliases = (configuration.aliases ?? {}) as Record<string, string>;
  const [aliasText, setAliasText] = useState(() => Object.entries(aliases).map(([from, to]) => `${from} = ${to}`).join("\n"));
  const [mappingError, setMappingError] = useState("");
  function saveMapping() {
    const mapped = Object.fromEntries(Object.entries(fields ?? {}).filter(([, value]) => value));
    const pairs = aliasText.split("\n").filter((line) => line.trim()).map((line) => line.split("=").map((part) => part.trim()));
    if (pairs.some((pair) => pair.length !== 2 || !pair[0] || !pair[1])) {
      setMappingError("Enter one source label = normalized selection per line.");
      return;
    }
    setMappingError("");
    save({ ...configuration, fields: mapped, aliases: Object.fromEntries(pairs) });
  }
  return <details>
    <summary className="cursor-pointer">Edit extraction mapping</summary>
    <div className={controls}>
      {["home", "away", "fixture", "competition", "selection", "date", "reference", "kickoff"].map((name) => <label key={name}>{name}
        <input className={input} value={fields?.[name] ?? ""} maxLength={160}
          onChange={(event) => onChange({ ...configuration, fields: { ...fields, [name]: event.target.value } })} />
      </label>)}
      <label>Engine<select value={String(configuration.engine)} onChange={(event) => onChange({ ...configuration, engine: event.target.value })}>
        {["html", "json", "embedded_json", "csv", "xml"].map((engine) => <option key={engine}>{engine}</option>)}
      </select></label>
      <label>Page limit<input type="number" min={1} max={5} value={Number(configuration.max_pages)}
        onChange={(event) => onChange({ ...configuration, max_pages: Number(event.target.value) })} /></label>
      {["rows", "section", "date_prefix", "timezone", "page_path", "next_page", "empty"].map((name) => <label key={name}>{name.replaceAll("_", " ")}
        <input className={input} value={String(configuration[name] ?? "")}
          onChange={(event) => onChange({ ...configuration, [name]: event.target.value })} />
      </label>)}
    </div>
    <div className={controls}>
      <label>Date format<select value={String(configuration.date_format)} onChange={(event) => onChange({ ...configuration, date_format: event.target.value })}>
        <option value="iso">YYYY-MM-DD</option><option value="day_month_year">DD.MM.YYYY</option><option value="day_month_short_year">DD.MM.YY</option>
      </select></label>
      <label>Fixture separator<select value={String(configuration.fixture_separator)} onChange={(event) => onChange({ ...configuration, fixture_separator: event.target.value })}>
        <option value=" - ">Hyphen</option><option value=" – ">En dash</option><option value=" vs ">vs</option>
      </select></label>
      <label>Selection format<select value={String(configuration.selection_format)} onChange={(event) => onChange({ ...configuration, selection_format: event.target.value })}>
        <option value="plain">Selection only</option><option value="score_suffix">Selection with score suffix</option><option value="match_cell">Grouped match cell</option>
      </select></label>
    </div>
    <label>Market labels (optional)<textarea className={input} value={aliasText}
      onChange={(event) => setAliasText(event.target.value)} placeholder="Local label = Home" maxLength={2048} /></label>
    {mappingError && <p role="alert">{mappingError}</p>}
    <button type="button" className={button} disabled={busy} onClick={saveMapping}>Save new revision</button>
  </details>;
}

function SourceReviews({ reviews, onSuggestion }: {
  reviews: SourceReview[];
  onSuggestion?: (value: Record<string, unknown>) => void;
}) {
  return <div className="space-y-2">
    <h3>Inspection and test evidence</h3>
    {reviews.map((review) => <details key={review.review_id}>
      <summary className="cursor-pointer">{review.operation.toLowerCase()} · {review.status.toLowerCase().replaceAll("_", " ")} {review.prediction_date ?? ""}</summary>
      <p>{String(review.evidence.issue ?? review.evidence.explanation ?? "")}</p>
      {review.status === "FAILED" && <p>{repairAdvice(review.evidence.code)}</p>}
      <MappingSuggestion review={review} onSuggestion={onSuggestion} />
      {typeof review.evidence.detected === "number" && <p>Detected {review.evidence.detected} · Accepted {String(review.evidence.accepted ?? "unavailable")}</p>}
      <PredictionPreview rows={review.evidence.rows} />
    </details>)}
  </div>;
}

function repairAdvice(code: unknown) {
  switch (code) {
    case "AUTH_REQUIRED": case "PAID_ONLY": case "ACCESS_DENIED": case "ROBOTS_DENIED":
      return "Review access and use a permitted public endpoint before trying again.";
    case "RATE_LIMITED":
      return "Wait for the source's cooldown or request limit to reset before trying again.";
    case "TRANSPORT_FAILED": case "HTTP_ERROR":
      return "Check the source is reachable and retry the same sample day.";
    default:
      return "Inspect the website and compare its proposed mapping with the saved mapping. Test a new revision on representative dates before approval.";
  }
}

function MappingSuggestion({ review, onSuggestion }: {
  review: SourceReview;
  onSuggestion?: (value: Record<string, unknown>) => void;
}) {
  const suggested = review.evidence.suggested_configuration;
  if (!onSuggestion || !review.evidence.changed_mapping || !suggested || typeof suggested !== "object" || Array.isArray(suggested)) return null;
  const draft = suggested as Record<string, unknown>;
  return <div className="space-y-2">
    <p>A different mapping was detected. Review the proposed fields and test a saved revision.</p>
    <pre className="overflow-x-auto text-xs">{JSON.stringify(draft.fields, null, 2)}</pre>
    <button type="button" className={button} onClick={() => onSuggestion(draft)}>Load suggestion into editor</button>
  </div>;
}

function PredictionPreview({ rows }: { rows: unknown }) {
  if (!Array.isArray(rows) || !rows.length) return null;
  const fields = ["prediction_date", "competition", "home_team", "away_team", "market", "selection", "fixture_reference_url"];
  return <div className="overflow-x-auto" role="region" aria-label="Prediction preview" tabIndex={0}>
    <table className="w-full min-w-max">
      <thead><tr>{fields.map((field) => <th key={field} scope="col">{field.replaceAll("_", " ")}</th>)}<th scope="col">Validation</th></tr></thead>
      <tbody>{rows.map((row: Record<string, unknown>, index) => <tr key={index}>
        {fields.map((field) => <td key={field}>{typeof row[field] === "string" && row[field] ? String(row[field]) : "Unavailable"}</td>)}<td>Normalized</td>
      </tr>)}</tbody>
    </table>
  </div>;
}
