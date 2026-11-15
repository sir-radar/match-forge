"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { parseRivalryTeams, type AdminRivalryDetail, type RivalryTeam } from "@/lib/contracts";

const input = "min-h-11 rounded-sm border border-[var(--line)] bg-[var(--low)] px-2";
const ACTIONS: Record<AdminRivalryDetail["status"], { value: string; label: string }[]> = {
  CANDIDATE: [{ value: "approve", label: "Approve" }, { value: "reject", label: "Reject" }],
  VERIFIED: [{ value: "disable", label: "Disable" }, { value: "reject", label: "Reject" }],
  DISABLED: [{ value: "approve", label: "Approve again" }, { value: "reopen", label: "Return to review" }, { value: "reject", label: "Reject" }],
  REJECTED: [{ value: "approve", label: "Approve" }, { value: "reopen", label: "Return to review" }],
};

async function post(path: string, body: object, credential: string) {
  const response = await fetch(`/admin/api/${path}`, {
    method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${credential}` }, body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof result.error === "string" ? result.error : "The change was not applied");
}

/** Owner-approved changes. The browser never infers eligibility; the API decides and explains refusals. */
export function RivalryReview({ rivalry }: { rivalry: AdminRivalryDetail }) {
  const router = useRouter();
  const [credential, setCredential] = useState("");
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);
  const [teams, setTeams] = useState<RivalryTeam[] | null>(null);
  const ready = !busy && credential !== "" && reason.trim() !== "" && confirmed;

  async function run(path: string, body: object, done: string) {
    setBusy(true); setMessage(null);
    try {
      await post(path, { ...body, reason, confirmed }, credential);
      setMessage({ error: false, text: done }); setCredential(""); setConfirmed(false);
      router.refresh();
    } catch (cause) {
      setMessage({ error: true, text: cause instanceof Error ? cause.message : "The change was not applied" });
    } finally { setBusy(false); }
  }

  async function act(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const action = String(fields.get("action"));
    const source = String(fields.get("source_url") ?? "").trim();
    await run(`rivalries/${encodeURIComponent(rivalry.id)}/actions`, { action, ...(source ? { source_url: source } : {}) }, "Status updated.");
  }

  async function correct(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const value = (name: string) => String(fields.get(name) ?? "").trim();
    const changes = {
      ...(value("name") !== rivalry.name ? { name: value("name") } : {}),
      ...(value("kind") !== rivalry.kind ? { kind: value("kind") } : {}),
      ...(value("summary") !== rivalry.summary ? { summary: value("summary") } : {}),
      ...(value("valid_from") !== rivalry.valid_from ? { valid_from: value("valid_from") } : {}),
      ...(value("valid_to") !== (rivalry.valid_to ?? "") ? (value("valid_to") ? { valid_to: value("valid_to") } : { clear_valid_to: true }) : {}),
    };
    if (Object.keys(changes).length === 0) { setMessage({ error: true, text: "Nothing changed." }); return; }
    await run(`rivalries/${encodeURIComponent(rivalry.id)}/actions`, { action: "update", changes }, "Correction saved.");
  }

  async function searchTeams(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const term = String(new FormData(event.currentTarget).get("team") ?? "").trim();
    if (term.length < 2) return;
    setBusy(true); setMessage(null);
    try {
      const response = await fetch(`/admin/api/rivalries?${new URLSearchParams({ team: term })}`);
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error ?? "Team search failed");
      setTeams(parseRivalryTeams(payload));
    } catch (cause) {
      setMessage({ error: true, text: cause instanceof Error ? cause.message : "Team search failed" });
    } finally { setBusy(false); }
  }

  const bind = (action: "bind" | "reject" | "release", club: string, team: string) =>
    void run("rivalry-bindings", { action, club_key: club, team_id: team }, action === "bind" ? "Team bound." : action === "reject" ? "Binding rejected." : "Decision released.");

  return <div className="space-y-4">
    <h3>Review</h3>
    <fieldset className="flex flex-wrap items-end gap-3">
      <legend className="sr-only">Owner approval</legend>
      <label className="grid gap-1">Owner credential<input className={input} type="password" autoComplete="off" value={credential} onChange={(event) => setCredential(event.target.value)} /></label>
      <label className="grid gap-1">Reason<input className={input} value={reason} maxLength={1000} onChange={(event) => setReason(event.target.value)} placeholder="What you checked" /></label>
      <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />I confirm this change</label>
    </fieldset>
    {message && <p role={message.error ? "alert" : "status"} className={`mf-notice ${message.error ? "mf-notice-error" : "mf-notice-success"}`}>{message.text}</p>}
    <form onSubmit={(event) => void act(event)} className="flex flex-wrap items-end gap-3" aria-label="Change status">
      <label className="grid gap-1">Decision<select name="action" className={input}>{ACTIONS[rivalry.status].map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}</select></label>
      <label className="grid gap-1">Supporting link (optional)<input name="source_url" type="url" className={input} placeholder="https://" /></label>
      <button type="submit" className="mf-button mf-button-primary" disabled={!ready}>Apply decision</button>
    </form>
    <details>
      <summary className="min-h-11 cursor-pointer py-3">Correct details</summary>
      <form onSubmit={(event) => void correct(event)} className="grid max-w-2xl gap-3">
        <label className="grid gap-1">Name<input name="name" className={input} defaultValue={rivalry.name} maxLength={160} required /></label>
        <label className="grid gap-1">Label<select name="kind" className={input} defaultValue={rivalry.kind}><option value="DERBY">Derby</option><option value="RIVALRY">Rivalry</option></select></label>
        <label className="grid gap-1">Summary<textarea name="summary" className={input} defaultValue={rivalry.summary} maxLength={500} required /></label>
        <div className="flex flex-wrap gap-3">
          <label className="grid gap-1">Valid from<input name="valid_from" type="date" className={input} defaultValue={rivalry.valid_from} required /></label>
          <label className="grid gap-1">Valid until (exclusive)<input name="valid_to" type="date" className={input} defaultValue={rivalry.valid_to ?? ""} /></label>
        </div>
        <button type="submit" className="mf-button justify-self-start" disabled={!ready}>Save correction</button>
      </form>
    </details>
    <details>
      <summary className="min-h-11 cursor-pointer py-3">Bind or reject teams</summary>
      <div className="space-y-2">
        {rivalry.bindings.map((binding) => <div key={`${binding.club_key}-${binding.team_id}`} className="flex flex-wrap items-center gap-2">
          <span>{binding.team_name} → {rivalry.clubs.find((club) => club.key === binding.club_key)?.name} ({binding.status.toLowerCase()})</span>
          {binding.status === "ACTIVE" && <button type="button" className="mf-button" disabled={!ready} onClick={() => bind("reject", binding.club_key, binding.team_id)}>Reject binding</button>}
          <button type="button" className="mf-button" disabled={!ready} onClick={() => bind("release", binding.club_key, binding.team_id)}>Release decision</button>
        </div>)}
        <form onSubmit={(event) => void searchTeams(event)} className="flex flex-wrap items-end gap-2" aria-label="Find a team">
          <label className="grid gap-1">Find a canonical team<input name="team" className={input} minLength={2} maxLength={80} /></label>
          <button type="submit" className="mf-button" disabled={busy}>Search</button>
        </form>
        {teams && (teams.length === 0 ? <p className="mf-muted">No teams match.</p> : <ul className="space-y-1">{teams.map((team) => <li key={team.team_id} className="flex flex-wrap items-center gap-2">
          <span>{team.name} · {team.country ?? "country unknown"}{team.bound_club ? ` · bound to ${team.bound_club}` : ""}</span>
          {rivalry.clubs.map((club) => <button key={club.key} type="button" className="mf-button" disabled={!ready || team.bound_club !== null} onClick={() => bind("bind", club.key, team.team_id)}>Bind to {club.name}</button>)}
        </li>)}</ul>)}
      </div>
    </details>
  </div>;
}
