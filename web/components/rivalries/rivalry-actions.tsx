"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { ActionButton, SourceActionError, type ActionResult } from "@/components/external-sources/owner-actions";
import { parseRivalryTeams, type RivalryTeam } from "@/lib/contracts";

// One-click rivalry decisions. The first owner action asks for the credential
// once; the API decides eligibility and explains any refusal.

async function post(path: string, body: object): Promise<ActionResult> {
  const response = await fetch(`/admin/api/${path}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new SourceActionError(
      typeof result.error === "string" ? result.error : "The change was not applied. Try again.",
      response.status === 403 ? "owner_locked" : undefined,
    );
  }
  return { status: "done" };
}

const rivalryAction = (id: string, body: object) => () => post(`rivalries/${encodeURIComponent(id)}/actions`, body);
const linkAction = (action: "bind" | "reject", clubKey: string, teamId: string) => () =>
  post("rivalry-bindings", { action, club_key: clubKey, team_id: teamId });

export function ReviewButtons({ id, name }: { id: string; name: string }) {
  return <div className="flex flex-wrap gap-2">
    <ActionButton label="Approve" owner primary perform={rivalryAction(id, { action: "approve" })} />
    <ActionButton label="Reject" owner confirm={`Reject ${name}? It will never be shown to users.`}
      perform={rivalryAction(id, { action: "reject", confirmed: true })} />
  </div>;
}

export function BulkApprove({ ids }: { ids: string[] }) {
  if (ids.length === 0) return null;
  return <ActionButton owner primary label={`Approve all ${ids.length} with a cited source`}
    confirm={`Approve ${ids.length} rivalries that each cite a dedicated article or report?`}
    perform={() => post("rivalries/bulk", { action: "approve", rivalry_ids: ids, confirmed: true })} />;
}

export function DisableButton({ id, name }: { id: string; name: string }) {
  return <ActionButton label="Disable" owner confirm={`Stop showing ${name} on fixtures?`}
    perform={rivalryAction(id, { action: "disable", confirmed: true })} />;
}

const TYPES = [
  { value: "SAME_CITY", label: "Same-city derby" },
  { value: "REGIONAL", label: "Regional derby" },
  { value: "HISTORIC", label: "National or historic rivalry" },
] as const;

/** Changing the type also sets the badge: derbies show Derby, others Rivalry. */
export function CorrectType({ id, current }: { id: string; current: string }) {
  const [type, setType] = useState(current);
  return <div className="flex flex-wrap items-center gap-2">
    <label className="sr-only" htmlFor={`type-${id}`}>Rivalry type</label>
    <select id={`type-${id}`} className="min-h-11 rounded-sm border border-[var(--line)] bg-[var(--low)] px-2" value={type} onChange={(event) => setType(event.target.value)}>
      {TYPES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
    </select>
    <ActionButton label="Save type" owner disabled={type === current}
      perform={rivalryAction(id, { action: "update", changes: { types: [type] } })} />
  </div>;
}

export function LinkButtons({ clubKey, teamId, teamName, clubName, unlinkOnly }: { clubKey: string; teamId: string; teamName: string; clubName: string; unlinkOnly?: boolean }) {
  return <div className="flex flex-wrap gap-2">
    {!unlinkOnly && <ActionButton label="Link" owner primary perform={linkAction("bind", clubKey, teamId)} />}
    <ActionButton label="Not this club" owner perform={linkAction("reject", clubKey, teamId)}
      confirm={`${teamName} is not ${clubName}? It will not be suggested again.`} />
  </div>;
}

/** Finds a canonical team by name when no suggestion fits. */
export function FindTeam({ clubKey, clubName }: { clubKey: string; clubName: string }) {
  const [teams, setTeams] = useState<RivalryTeam[] | null>(null);
  const [error, setError] = useState("");
  const [searching, setSearching] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const term = String(new FormData(event.currentTarget).get("team") ?? "").trim();
    if (term.length < 2) return;
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    setError("");
    setSearching(true);
    try {
      const response = await fetch(`/admin/api/rivalries?${new URLSearchParams({ team: term })}`, { cache: "no-store", signal: next.signal });
      const payload = await response.json().catch(() => ({}));
      if (next.signal.aborted) return;
      if (!response.ok) { setError(typeof payload.error === "string" ? payload.error : "Team search failed"); return; }
      setTeams(parseRivalryTeams(payload));
    } catch (cause) {
      if (next.signal.aborted) return;
      setError(cause instanceof Error ? cause.message : "Team search failed");
    } finally {
      if (!next.signal.aborted) setSearching(false);
    }
  }
  return <div className="space-y-2">
    <form onSubmit={(event) => void search(event)} className="flex flex-wrap items-end gap-2" aria-label={`Find a team for ${clubName}`}>
      <label className="grid gap-1">Find the team in MatchForge<input name="team" minLength={2} maxLength={80} className="min-h-11 rounded-sm border border-[var(--line)] bg-[var(--low)] px-2" /></label>
      <button type="submit" className="mf-button" disabled={searching}>{searching ? "Searching…" : "Search"}</button>
    </form>
    {error && <p role="alert" className="mf-notice mf-notice-error">{error}</p>}
    {teams && (teams.length === 0 ? <p className="mf-muted">No team matches that name.</p>
      : <ul className="space-y-2">{teams.map((team) => <li key={team.team_id} className="flex flex-wrap items-center gap-3">
        <span>{team.name} · {team.country ?? "country unknown"}{team.bound_club ? " · already linked to another club" : ""}</span>
        {!team.bound_club && <ActionButton label="Link" owner perform={linkAction("bind", clubKey, team.team_id)} />}
      </li>)}</ul>)}
  </div>;
}
