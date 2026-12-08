"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { JobProgress } from "@/components/external-sources/owner-actions";
import { Input } from "@/components/ui/input";
import { postOfficial, type OfficialPlan } from "@/lib/official-source-actions";

// Add a new publisher, or another scope for an existing one. Preview shows how
// the backend resolves the publisher and any duplicates before anything is saved.

const REGIONS = ["EUROPE", "AFRICA", "AMERICAS", "ASIA", "OCEANIA", "GLOBAL"];
const EMPTY = {
  publisher_code: "", publisher_name: "", website: "", region: "EUROPE", country_code: "", terms_url: "",
  scope_name: "", url: "", season_label: "", score_basis: "", competition_type: "", gender: "", age_category: "",
  acquisition_method: "", source_competition_code: "", evidence: "", ownership: "", note: "",
};

export function AddOfficialSource({ publishers }: { publishers: Array<{ code: string; name: string }> }) {
  const router = useRouter();
  const [mode, setMode] = useState<"new" | "existing">("new");
  const [form, setForm] = useState(EMPTY);
  const [plan, setPlan] = useState<OfficialPlan | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [run, setRun] = useState<string | null>(null);
  const field = (name: keyof typeof EMPTY) => ({
    value: form[name],
    onChange: (event: { target: { value: string } }) => { setForm({ ...form, [name]: event.target.value }); setPlan(null); },
  });

  function body(preview: boolean) {
    const links = (value: string) => value.split(/\s+/).filter(Boolean);
    const common = {
      preview, scope_name: form.scope_name, url: form.url, season_label: form.season_label, score_basis: form.score_basis,
      competition_type: form.competition_type, gender: form.gender, age_category: form.age_category,
      acquisition_method: form.acquisition_method, source_competition_code: form.source_competition_code,
      evidence_urls: links(form.evidence), ownership_evidence_urls: links(form.ownership), note: form.note,
    };
    return mode === "existing" ? { ...common, publisher_code: form.publisher_code }
      : { ...common, publisher_name: form.publisher_name, website: form.website, region: form.region, country_code: form.country_code.toUpperCase(), terms_url: form.terms_url };
  }

  async function submit(event: FormEvent<HTMLFormElement>, preview: boolean) {
    event.preventDefault();
    setPending(true);
    setError("");
    try {
      const result = await postOfficial("proposals", body(preview));
      setPlan(result.plan ?? null);
      if (!preview && result.plan?.accepted) {
        setRun(result.run_id ?? null);
        setForm(EMPTY);
        setPlan(null);
        router.refresh();
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The request failed");
    } finally {
      setPending(false);
    }
  }

  return <details className="coverage-panel p-3">
    <summary className="min-h-11 cursor-pointer py-2 font-semibold">Add official source</summary>
    <form className="grid max-w-3xl gap-3" onSubmit={(event) => void submit(event, plan === null)}>
      <fieldset className="flex flex-wrap gap-4">
        <legend className="text-sm">Publisher</legend>
        <label className="flex items-center gap-2"><input type="radio" name="publisher-mode" checked={mode === "new"} onChange={() => { setMode("new"); setPlan(null); }} />New publisher</label>
        <label className="flex items-center gap-2"><input type="radio" name="publisher-mode" checked={mode === "existing"} onChange={() => { setMode("existing"); setPlan(null); }} />Add coverage to an existing publisher</label>
      </fieldset>
      {mode === "existing" ? <label className="grid gap-1 text-sm">Existing publisher
        <select required {...field("publisher_code")}><option value="">Choose…</option>
          {publishers.map((item) => <option key={item.code} value={item.code}>{item.name} ({item.code})</option>)}</select>
      </label> : <div className="grid gap-2 sm:grid-cols-2">
        <label className="grid gap-1 text-sm">Publisher name<Input required maxLength={200} {...field("publisher_name")} /></label>
        <label className="grid gap-1 text-sm">Official website (HTTPS)<Input required type="url" placeholder="https://" {...field("website")} /></label>
        <label className="grid gap-1 text-sm">Organizer region<select {...field("region")}>{REGIONS.map((value) => <option key={value}>{value}</option>)}</select></label>
        <label className="grid gap-1 text-sm">Country code (optional)<Input maxLength={2} placeholder="GB" {...field("country_code")} /></label>
        <label className="grid gap-1 text-sm sm:col-span-2">Terms of use URL (optional)<Input type="url" {...field("terms_url")} /></label>
      </div>}
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="grid gap-1 text-sm">Competition or resource name<Input required maxLength={200} {...field("scope_name")} /></label>
        <label className="grid gap-1 text-sm">Fixtures/results resource URL (HTTPS)<Input required type="url" placeholder="https://" {...field("url")} /></label>
        <label className="grid gap-1 text-sm">Season (optional)<Input maxLength={40} {...field("season_label")} /></label>
        <label className="grid gap-1 text-sm">Result score basis (optional)
          <select {...field("score_basis")}><option value="">Unknown</option><option>REGULATION_90</option><option>EXTRA_TIME</option><option>PENALTY_SHOOTOUT</option></select></label>
        <label className="grid gap-1 text-sm">Competition code in the resource (optional)<Input maxLength={40} {...field("source_competition_code")} /></label>
        <label className="grid gap-1 text-sm">Acquisition route (optional)<Input maxLength={200} placeholder="CSV download, JSON feed…" {...field("acquisition_method")} /></label>
        <label className="grid gap-1 text-sm">Resource evidence links, one per line<textarea rows={2} {...field("evidence")} /></label>
        <label className="grid gap-1 text-sm">Official ownership evidence, one per line<textarea rows={2} {...field("ownership")} /></label>
      </div>
      <label className="grid gap-1 text-sm">Note (optional)<Input maxLength={200} {...field("note")} /></label>
      {plan && <div className="grid gap-1" role="status">
        <p><strong>{plan.accepted ? "Ready to add." : "Cannot add."}</strong> {plan.publisher_action === "CREATE"
          ? `Creates publisher ${plan.publisher_code} for ${plan.canonical_domain}` : `Adds coverage to ${plan.publisher_code}`}, scope {plan.scope_code}.</p>
        {plan.duplicates.length > 0 && <ul className="text-sm">{plan.duplicates.map((item, index) =>
          <li key={index}>{item.blocking ? "Blocked" : "Warning"} ({item.kind.toLowerCase()}): {item.message}</li>)}</ul>}
      </div>}
      {error && <p role="alert" className="text-sm text-[var(--error)]">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="mf-button mf-button-primary" disabled={pending || (plan !== null && !plan.accepted)}>
          {pending ? "Checking…" : plan === null ? "Check for duplicates" : "Add and inspect"}</button>
        {plan && <button type="button" className="underline" onClick={() => setPlan(null)}>Edit</button>}
      </div>
      <p className="mf-muted text-sm">Adding a source is read-only for football data. The backend inspects access and format automatically; admission and scheduling need owner approval.</p>
    </form>
    {run && <JobProgress runId={run} label="Inspecting the new source" />}
  </details>;
}
