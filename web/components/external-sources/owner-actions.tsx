"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { Input } from "@/components/ui/input";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import { parseSyncRun } from "@/lib/contracts";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";

// Shared client behaviour for External Sources actions: one owner unlock per
// session, one click per action, duplicate-click protection, plain-language
// results and live job progress from the tab's committed-event connection.

export type ActionResult = { source?: string; run_id?: string; status?: string; error?: string; runs?: unknown[] };
type OwnerSession = { expiresAt: string | null; unlock: (credential: string) => Promise<void>; lock: () => Promise<void>; expire: () => void };

const OwnerContext = createContext<OwnerSession | null>(null);

export class SourceActionError extends Error {
  constructor(message: string, readonly code?: string, readonly activeRun?: string, readonly retryAt?: string) {
    super(message);
  }
}

export function OwnerSessionProvider({ initialExpiry, children }: { initialExpiry: string | null; children: ReactNode }) {
  const [expiresAt, setExpiresAt] = useState(initialExpiry);
  useEffect(() => {
    if (!expiresAt) return;
    const timer = window.setTimeout(() => setExpiresAt(null), Math.max(0, Date.parse(expiresAt) - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expiresAt]);
  const unlock = useCallback(async (credential: string) => {
    const response = await fetch("/admin/api/owner-session", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ credential }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok || typeof body.expires_at !== "string") throw new SourceActionError(typeof body.error === "string" ? body.error : "Owner actions could not be unlocked");
    setExpiresAt(body.expires_at);
  }, []);
  const lock = useCallback(async () => {
    await fetch("/admin/api/owner-session", { method: "DELETE", headers: { "Content-Type": "application/json" } }).catch(() => null);
    setExpiresAt(null);
  }, []);
  const expire = useCallback(() => setExpiresAt(null), []);
  const value = useMemo(() => ({ expiresAt, unlock, lock, expire }), [expiresAt, unlock, lock, expire]);
  return <OwnerContext.Provider value={value}>{children}</OwnerContext.Provider>;
}

export function useOwnerSession(): OwnerSession {
  const value = useContext(OwnerContext);
  if (!value) throw new Error("OwnerSessionProvider is missing");
  return value;
}

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: DISPLAY_TIME_ZONE });

export function OwnerSessionStatus() {
  const { expiresAt, lock } = useOwnerSession();
  return <p className="mf-muted flex flex-wrap items-center gap-2 text-sm" aria-live="polite">
    {expiresAt ? <>Owner actions unlocked until <time dateTime={expiresAt}>{clock.format(new Date(expiresAt))}</time>
      <button type="button" className="underline" onClick={() => void lock()}>Lock now</button></>
      : "Owner actions are locked. The first owner action asks for your credential once."}
  </p>;
}

export function postSourceAction(code: string, body: object): Promise<ActionResult> {
  return postExternalSource(code ? `${encodeURIComponent(code)}/actions` : "actions", body);
}

export function postFailedSourceRetry(date: string): Promise<ActionResult> {
  return postExternalSource("retry-failed", { date });
}

async function postExternalSource(endpoint: string, body: object): Promise<ActionResult> {
  const response = await fetch(`/admin/api/external-sources/${endpoint}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new SourceActionError(
      typeof result.error === "string" ? result.error : "The request failed. Try again.",
      response.status === 403 ? "owner_locked" : typeof result.code === "string" ? result.code : undefined,
      typeof result.active_run?.run_id === "string" ? result.active_run.run_id : undefined,
      typeof result.retry_at === "string" ? result.retry_at : undefined,
    );
  }
  return { ...result, runs: Array.isArray(result.runs) ? result.runs : undefined } as ActionResult;
}

async function controlSourceRun(runId: string, action: "stop" | "retry"): Promise<ActionResult> {
  const response = await fetch(`/admin/api/external-sources/runs/${encodeURIComponent(runId)}/${action}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new SourceActionError(typeof result.error === "string" ? result.error : "The job request failed", response.status === 403 ? "owner_locked" : undefined);
  return result as ActionResult;
}

type Perform = () => Promise<ActionResult | void>;

// Runs one action at a time. When the owner session is locked, the same
// submission unlocks it and then performs the action.
export function useOwnerAction(owner: boolean) {
  const session = useOwnerSession();
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [needsUnlock, setNeedsUnlock] = useState(false);
  const [retryAt, setRetryAt] = useState<string | null>(null);
  const [activeRun, setActiveRun] = useState<string | null>(null);
  const busy = useRef(false);
  const locked = owner && !session.expiresAt;
  useEffect(() => {
    if (!retryAt) return;
    const timer = window.setTimeout(() => setRetryAt(null), Math.max(0, Date.parse(retryAt) - Date.now()));
    return () => window.clearTimeout(timer);
  }, [retryAt]);

  const run = useCallback(async (perform: Perform, credential?: string, onUnlocked?: () => void) => {
    if (busy.current) return undefined;
    busy.current = true;
    setPending(true);
    setError("");
    try {
      if (credential) {
        await session.unlock(credential);
        onUnlocked?.();
      }
      const result = await perform();
      setNeedsUnlock(false);
      router.refresh();
      return result ?? undefined;
    } catch (cause) {
      const failure = cause instanceof SourceActionError ? cause : new SourceActionError("The request failed. Try again.");
      if (failure.code === "owner_locked") {
        session.expire();
        setNeedsUnlock(true);
      }
      if (failure.activeRun) setActiveRun(failure.activeRun);
      if (failure.retryAt) setRetryAt(failure.retryAt);
      if (failure.code === undefined && failure.message.startsWith("The source changed")) router.refresh();
      setError(failure.message);
      return undefined;
    } finally {
      busy.current = false;
      setPending(false);
    }
  }, [router, session]);

  return { run, pending, error, locked, needsUnlock: needsUnlock || locked, retryAt, activeRun };
}

export function ActionButton({ label, owner, perform, confirm, primary, onResult, pendingLabel, progressLabel, disabled }: {
  label: string;
  owner: boolean;
  perform: Perform;
  confirm?: string;
  primary?: boolean;
  pendingLabel?: string;
  progressLabel?: string;
  disabled?: boolean;
  onResult?: (result: ActionResult) => void;
}) {
  const action = useOwnerAction(owner);
  const [unlocking, setUnlocking] = useState(false);
  const [credential, setCredential] = useState("");
  const [job, setJob] = useState<string | null>(null);
  const className = primary ? "mf-button mf-button-primary" : "mf-button";
  const allowedAt = action.retryAt;

  async function execute(secret?: string) {
    if (confirm && !window.confirm(confirm)) return;
    try {
      const result = await action.run(perform, secret, () => setCredential(""));
      if (!result) return;
      setUnlocking(false);
      if (result.run_id) setJob(result.run_id);
      onResult?.(result);
    } finally {
      if (secret !== undefined) setCredential("");
    }
  }

  function submit() {
    if (action.pending || !credential || disabled) return;
    void execute(credential);
  }

  return <span className="inline-flex flex-col gap-1">
    {unlocking && action.needsUnlock ? <div className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1 text-sm">Owner credential
        <Input type="password" autoComplete="current-password" required value={credential}
          onChange={(event) => setCredential(event.target.value)}
          onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); event.stopPropagation(); submit(); } }}
          className="w-48" autoFocus />
      </label>
      <button type="button" className={className} disabled={action.pending || !credential || disabled} onClick={submit}>{action.pending ? pendingLabel ?? "Working…" : `Unlock & ${label}`}</button>
      <button type="button" className="underline" onClick={() => { setUnlocking(false); setCredential(""); }}>Cancel</button>
    </div> : <button type="button" className={className} disabled={action.pending || !!allowedAt || disabled}
      aria-busy={action.pending || undefined}
      onClick={() => action.needsUnlock ? setUnlocking(true) : void execute()}>
      {action.pending ? pendingLabel ?? "Working…" : allowedAt ? `Retry after ${clock.format(new Date(allowedAt))}` : label}
    </button>}
    {action.error && <span role="alert" className="text-sm text-[var(--error)]">{action.error}</span>}
    {job && <JobProgress runId={job} label={progressLabel} cancellable />}
    {!job && action.activeRun && <JobProgress runId={action.activeRun} label="Another source job" />}
  </span>;
}

const RUN_STATES: Record<string, string> = {
  QUEUED: "Queued", RUNNING: "Running", SUCCEEDED: "Completed", FAILED: "Failed", CANCELLED: "Cancelled",
};
const TERMINAL = new Set(["SUCCEEDED", "FAILED", "CANCELLED"]);

// Follows one source job through admin:sync changes on the tab's shared
// connection. It reads the run once on mount and once per change, and
// refreshes the server-rendered sections when the job finishes.
type JobProgressProps = {
  runId: string;
  label?: string;
  cancellable?: boolean;
  retryable?: boolean;
  initial?: { status: string; error?: string };
};

export function JobProgress(props: JobProgressProps) {
  // A new job is a new progress record, never the previous job's final state.
  return <RunProgress key={props.runId} {...props} />;
}

function RunProgress({ runId, label = "Source job", cancellable, retryable, initial }: JobProgressProps) {
  const router = useRouter();
  const [state, setState] = useState(initial ?? { status: "QUEUED" });
  const finished = useRef(TERMINAL.has(state.status));
  const fetchRun = useCallback(() => {
    if (finished.current) return;
    void fetch(`/admin/api/sync-runs/${encodeURIComponent(runId)}`, { cache: "no-store" })
      .then(async (response) => response.ok ? parseSyncRun(await response.json()) : null)
      .then((run) => {
        if (!run || finished.current) return;
        setState((prior) => prior.status === "RUNNING" && run.status === "QUEUED" ? prior
          : { status: run.status, ...(run.error_message ? { error: run.error_message } : {}) });
        if (TERMINAL.has(run.status)) { finished.current = true; router.refresh(); }
      })
      .catch(() => undefined);
  }, [router, runId]);
  // Read at once on mount, then once per burst of changes to this run.
  useEffect(() => { fetchRun(); }, [fetchRun]);
  const read = useCoalesced(fetchRun, 250);
  useLiveScope("admin:sync", "", {
    onChange: (event) => { if (event.entity_id === runId) read(); },
    onReset: read,
  });
  return <span role="status" aria-live="polite" className="inline-flex flex-wrap items-center gap-2 text-sm">
    <span className="mf-badge" data-priority={state.status === "FAILED" ? "1" : state.status === "SUCCEEDED" ? "2" : undefined}>
      {label} · {RUN_STATES[state.status] ?? state.status.toLowerCase()}
    </span>
    {state.error && <span>{state.error}</span>}
    <SourceJobControl runId={runId} status={state.status} cancellable={cancellable} retryable={retryable} />
  </span>;
}

function SourceJobControl({ runId, status, cancellable, retryable }: Pick<JobProgressProps, "runId" | "cancellable" | "retryable"> & { status: string }) {
  if (cancellable && !TERMINAL.has(status)) {
    return <ActionButton key="stop" label="Cancel" owner perform={() => controlSourceRun(runId, "stop")} />;
  }
  if (retryable && (status === "FAILED" || status === "CANCELLED")) {
    return <ActionButton key="retry" label="Retry source job" owner perform={() => controlSourceRun(runId, "retry")} />;
  }
  return null;
}
