"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { TableScroll } from "@/components/table-scroll";
import { formatStorageBytes, formatStorageTime } from "@/lib/storage";
import {
  storageManagement,
  type LifecyclePlan, type LifecyclePlanItem, type LifecycleRecord, type LifecycleState, type LifecycleStatus, type MaintenanceReport, type MaintenanceStatus,
} from "@/lib/storage-management";

const panel = "rounded-sm border border-[var(--outline)] p-4";
const button = "min-h-11 rounded-sm border border-[var(--outline)] px-3 py-2 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-[var(--secondary)] disabled:cursor-not-allowed disabled:opacity-50";
const stateTone: Record<LifecycleState, string> = {
  ACTIVE: "border-[var(--primary)] text-[var(--primary)]",
  WAITING: "border-[var(--outline)]",
  ELIGIBLE: "border-[var(--secondary)] text-[var(--secondary)]",
  DELETING: "border-[var(--secondary)] text-[var(--secondary)]",
  BLOCKED: "border-[var(--warning)] text-[var(--warning)]",
  DELETED: "border-[var(--outline)]",
  ABSENT: "border-[var(--outline)]",
};
const stateLabel: Record<LifecycleState, string> = {
  ACTIVE: "Active", WAITING: "Waiting", ELIGIBLE: "Eligible", BLOCKED: "Blocked", DELETING: "Deleting", DELETED: "Deleted", ABSENT: "Gone",
};
const severityTone = { INFO: "", WARNING: "text-[var(--warning)]", CRITICAL: "text-[var(--error)]" };

/** Remaining time until a deadline, in hours and minutes; "due" once it passed. */
export function countdown(deadline: string | null, now: number): string {
  if (!deadline) return "Not complete";
  const ms = Date.parse(deadline) - now;
  if (ms <= 0) return "Due";
  const minutes = Math.ceil(ms / 60_000);
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

function useLoader<T>(load: () => Promise<T>) {
  const [value, setValue] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);
  const refresh = useCallback(async () => {
    try {
      const next = await load();
      if (mounted.current) { setValue(next); setError(null); }
    } catch (cause) {
      if (mounted.current) setError(cause instanceof Error ? cause.message : "Unavailable.");
    }
  }, [load]);
  useEffect(() => {
    mounted.current = true;
    let cancelled = false;
    void Promise.resolve().then(() => { if (!cancelled) void refresh(); });
    return () => { cancelled = true; mounted.current = false; };
  }, [refresh]);
  return { value, error, refresh };
}

const classLabel: Record<LifecycleRecord["resource_class"], string> = { TEST_DATABASE: "Test database", WORKTREE: "Worktree", DISPOSABLE_PATH: "Build output or cache" };
const kindLabel: Record<string, string> = { BUILD_OUTPUT: "Build output", DEPENDENCY_CACHE: "Dependency cache", TEMPORARY: "Temporary files" };

function owner(record: LifecycleRecord): string {
  if (record.resource_class === "WORKTREE") return `Branch ${String(record.owner_ref.branch ?? "unknown")}`;
  if (record.resource_class === "DISPOSABLE_PATH") {
    const consumers = Array.isArray(record.owner_ref.consumers) ? (record.owner_ref.consumers as string[]).join(", ") : "";
    return `${kindLabel[String(record.owner_ref.kind)] ?? "Disposable path"}${consumers ? `; used by ${consumers}` : ""}`;
  }
  const pid = record.owner_ref.pid, host = record.owner_ref.host;
  return `${record.owner_kind === "HARNESS_CHILD" ? "Child of test run" : "Test run"} ${String(pid ?? "?")} on ${String(host ?? "?")}`;
}

const outcomeLabel: Record<NonNullable<LifecyclePlanItem["outcome"]>, string> = {
  WOULD_DELETE: "Would delete", DELETED: "Deleted", FAILED: "Failed", REJECTED: "Skipped at revalidation", PENDING: "Running",
};

function runKind(plan: LifecyclePlan): string {
  if (plan.trigger === "MANUAL_DRY_RUN") return "Manual dry run";
  return plan.dry_run ? "Scheduled dry run" : "Scheduled cleanup";
}

function sizeOf(item: LifecyclePlanItem): string {
  return item.estimated_bytes == null ? "Measured at deletion" : formatStorageBytes(item.estimated_bytes);
}

/** One cleanup plan: what is selected and why everything else is not. */
function PlanView({ plan }: { plan: LifecyclePlan }) {
  const free = plan.host_free_bytes == null ? "unknown" : formatStorageBytes(plan.host_free_bytes);
  return <div className="grid gap-3" aria-label={`${runKind(plan)} plan`}>
    <p className="text-sm">
      {runKind(plan)} at {formatStorageTime(plan.planned_at)}: {plan.dry_run ? "would delete" : "selected"} {plan.selected.length}
      {" "}resource{plan.selected.length === 1 ? "" : "s"}, estimated {formatStorageBytes(plan.estimated_bytes)}
      {plan.unestimated_count > 0 && ` plus ${plan.unestimated_count} not measured yet`}.
      {!plan.dry_run && ` Deleted ${plan.deleted}, failed ${plan.failed}, verified reclaimed ${formatStorageBytes(plan.reclaimed_bytes)}.`}
      {" "}Free space {free}
      {plan.pressure_free_bytes_below != null && (plan.pressure
        ? `, below the ${formatStorageBytes(plan.pressure_free_bytes_below)} pressure threshold: largest first, up to ${plan.limit} per check.`
        : `, above the ${formatStorageBytes(plan.pressure_free_bytes_below)} pressure threshold.`)}
      {plan.pressure_free_bytes_below == null && "."}
    </p>
    <TableScroll label="Selected for deletion">
      <table className="w-full min-w-[40rem] text-left text-sm">
        <caption className="sr-only">Resources selected by this plan, in deletion order</caption>
        <thead><tr><th scope="col">Order</th><th scope="col">Resource</th><th scope="col">Estimated</th><th scope="col">Outcome</th><th scope="col">Reclaimed</th></tr></thead>
        <tbody>
          {plan.selected.length === 0 && <tr><td colSpan={5}>Nothing is eligible.</td></tr>}
          {plan.selected.map((item, i) => <tr key={item.identity_key} className="border-t border-[var(--outline)] align-top">
            <td>{i + 1}</td>
            <td><span className="font-semibold">{classLabel[item.resource_class] ?? item.resource_class}</span><br /><span className="break-all">{item.location}</span></td>
            <td>{sizeOf(item)}</td>
            <td>{item.outcome ? outcomeLabel[item.outcome] : "—"}</td>
            <td>{item.reclaimed_bytes == null ? "—" : formatStorageBytes(item.reclaimed_bytes)}</td>
          </tr>)}
        </tbody>
      </table>
    </TableScroll>
    {plan.deferred.length > 0 && <p className="text-sm">
      Deferred to a later check by the per-run limit: {plan.deferred.map((d) => d.location).join(", ")}.
    </p>}
    {plan.excluded.length > 0 && <details className={panel}>
      <summary className="cursor-pointer font-semibold">Not selected ({plan.excluded.length}) and why</summary>
      <ul className="mt-2 grid gap-2 text-sm">{plan.excluded.map((item) => <li key={item.identity_key}>
        <span className="break-all font-semibold">{item.location}</span> · {stateLabel[item.state as LifecycleState] ?? item.state}
        {item.estimated_bytes != null && ` · ${formatStorageBytes(item.estimated_bytes)}`}
        <ul className="list-disc pl-5">{item.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
      </li>)}</ul>
    </details>}
    {plan.excluded.length === 0 && plan.excluded_count > 0 && <p className="text-sm">
      {plan.excluded_count} other tracked resource{plan.excluded_count === 1 ? " was" : "s were"} not eligible; their reasons are in Tracked resources below.
    </p>}
  </div>;
}

function RunHistory({ runs, onView }: { runs: LifecyclePlan[]; onView: (plan: LifecyclePlan) => void }) {
  if (runs.length === 0) return <p className="text-sm">No cleanup checks have selected anything yet, and no dry run has been recorded.</p>;
  return <TableScroll label="Cleanup run history">
    <table className="w-full min-w-[48rem] text-left text-sm">
      <caption className="sr-only">Lifecycle cleanup runs and dry runs, newest first</caption>
      <thead><tr><th scope="col">Planned</th><th scope="col">Run</th><th scope="col">Pressure</th><th scope="col">Selected</th>
        <th scope="col">Estimated</th><th scope="col">Deleted / failed</th><th scope="col">Reclaimed</th><th scope="col"><span className="sr-only">Plan</span></th></tr></thead>
      <tbody>{runs.map((r) => <tr key={r.run_id ?? r.planned_at} className="border-t border-[var(--outline)]">
        <td>{formatStorageTime(r.planned_at)}</td><td>{runKind(r)}</td><td>{r.pressure ? "Yes" : "No"}</td>
        <td>{r.selected.length}{r.deferred.length ? ` (+${r.deferred.length} deferred)` : ""}</td>
        <td>{formatStorageBytes(r.estimated_bytes)}</td>
        <td>{r.dry_run ? "—" : `${r.deleted} / ${r.failed}`}</td>
        <td>{r.dry_run ? "—" : formatStorageBytes(r.reclaimed_bytes)}</td>
        <td><button type="button" className={button} onClick={() => onView(r)}>View plan</button></td>
      </tr>)}</tbody>
    </table>
  </TableScroll>;
}

function DeploymentCleanupStatus({ seconds, released }: { seconds: number; released: number | null }) {
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return <p className="mt-1 text-sm">
    {seconds > 0
      ? `After deployment, eligible worktrees and temporary dumps use a ${minutes}-minute${remainder ? ` ${remainder}-second` : ""} inactivity window.`
      : "The shorter deployment cleanup window is off. Eligible deployed PR resources use the standard inactivity window."}
    {" "}{released === null ? "Deployed pull request count unavailable."
      : `${released} deployed pull request${released === 1 ? "" : "s"} recorded by the release agent.`}
  </p>;
}

function LastCleanupCheck({ run }: { run: LifecycleStatus["last_run"] }) {
  if (!run) return <p className="mt-1 text-sm">No scheduled check reported by this API process.</p>;
  return <p className="mt-1 text-sm">
    Last scheduled {run.dry_run ? "dry run" : "check"} at {formatStorageTime(run.checked_at)}. {run.tracked} tracked, {run.eligible} eligible.
    {" "}{run.dry_run ? "Nothing deleted." : `${run.deleted} deleted, ${run.failed} failed, ${formatStorageBytes(run.reclaimed_bytes)} reclaimed.`}
    {run.stopped && <> <span className="text-[var(--error)]">Check stopped. See the API logs for details.</span></>}
  </p>;
}

export function LifecyclePanel() {
  const { value, error, refresh } = useLoader<LifecycleStatus>(storageManagement.lifecycle);
  const [shown, setShown] = useState<LifecyclePlan | null>(null);
  const [dryRunning, setDryRunning] = useState(false);
  const [dryRunNote, setDryRunNote] = useState("");
  const dryRun = async () => {
    setDryRunning(true); setDryRunNote("");
    try {
      const result = await storageManagement.dryRun();
      if (result.state === "COMPLETE") { setShown(result.plan); setDryRunNote("Dry run finished. Nothing was deleted."); }
      else setDryRunNote("The dry run is still running. Its plan appears in the run history when it finishes.");
      await refresh();
    } catch (cause) {
      setDryRunNote(cause instanceof Error ? cause.message : "Dry run failed.");
    } finally { setDryRunning(false); }
  };
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);
  if (error) return <p role="alert" className="text-[var(--error)]">{error} <button type="button" className={button} onClick={() => void refresh()}>Retry</button></p>;
  if (!value) return <p>Loading five-hour cleanup…</p>;
  if (!value.deployed) return <p className={panel}>The lifecycle migration has not been deployed. Nothing is tracked or deleted automatically.</p>;
  const p = value.policy;
  return <div className="grid gap-4">
    <div className={panel}>
      <h3 className="text-lg font-semibold">Five-hour cleanup policy</h3>
      {p ? <p className="mt-1 text-sm">
        Deletes completed {[p.test_databases && "test databases", p.worktrees && `worktrees merged into ${p.worktrees.target_ref}`,
          p.paths?.length && `${p.paths.length} build output and cache director${p.paths.length === 1 ? "y" : "ies"}`].filter(Boolean).join(", ")} after{" "}
        {Math.round(p.inactivity_seconds / 3600)} hours without activity. Checks every {Math.round(p.check_interval_seconds / 60)} minutes,
        at most {p.max_per_run} per run. Approved by {p.approved_by} ({p.approval_record}).
        {p.pressure && ` When free space falls below ${formatStorageBytes(p.pressure.free_bytes_below)}, eligible resources go largest first, up to ${p.pressure.max_per_run} per check; eligibility rules do not change.`}
      </p> : <p className="mt-1 text-sm">Not enabled by the storage policy. Resources are tracked only after it is enabled.</p>}
      {p && <DeploymentCleanupStatus seconds={p.released_inactivity_seconds ?? 0} released={value.released_pulls} />}
      {p?.dry_run && <p className="mt-1 text-sm font-semibold" role="note">Dry-run mode: checks record what they would delete and delete nothing.</p>}
      <p className="mt-1 text-sm">Measured reclaimed by this policy: {formatStorageBytes(value.reclaimed_bytes)}.</p>
      {p && <LastCleanupCheck run={value.last_run} />}
    </div>
    {p && <section className={panel} aria-labelledby="cleanup-plan-heading">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="cleanup-plan-heading" className="text-lg font-semibold">Cleanup plan</h3>
        <button type="button" className={button} disabled={dryRunning || value.dry_run_running} onClick={() => void dryRun()}>
          {dryRunning || value.dry_run_running ? "Dry run running…" : "Run dry run"}</button>
      </div>
      <p className="mt-1 text-sm">A dry run evaluates every tracked resource exactly as the next check would, with fresh observations, and deletes nothing.</p>
      <div role="status" aria-live="polite" className="text-sm">{dryRunNote}</div>
      {(shown ?? value.runs[0]) ? <div className="mt-3"><PlanView plan={(shown ?? value.runs[0])!} /></div>
        : <p className="mt-2 text-sm">No plan yet. Run a dry run to see what would be deleted.</p>}
      <h4 className="mt-4 font-semibold">Run history</h4>
      <RunHistory runs={value.runs} onView={setShown} />
    </section>}
    <TableScroll label="Tracked resources">
      <table className="w-full min-w-[56rem] text-left text-sm">
        <caption className="sr-only">Resources tracked by the five-hour cleanup policy</caption>
        <thead><tr><th scope="col">Resource</th><th scope="col">State</th><th scope="col">Owner</th><th scope="col">Last activity</th>
          <th scope="col">Eligible in</th><th scope="col">Blockers</th><th scope="col">Reclaimed</th></tr></thead>
        <tbody>
          {value.resources.length === 0 && <tr><td colSpan={7}>No tracked resources.</td></tr>}
          {value.resources.map((r) => <tr key={r.identity_key} className="border-t border-[var(--outline)] align-top">
            <td><span className="font-semibold">{classLabel[r.resource_class]}</span><br /><span className="break-all">{r.location}</span></td>
            <td><span className={`inline-block rounded-sm border px-2 text-xs font-semibold ${stateTone[r.state]}`}>{stateLabel[r.state]}</span></td>
            <td>{owner(r)}</td>
            <td>{formatStorageTime(r.last_activity_at)}</td>
            <td>{r.state === "WAITING" ? countdown(r.eligible_at, now) : r.state === "ELIGIBLE" ? "Due" : "—"}</td>
            <td>{r.blockers.length ? <ul className="list-disc pl-4">{r.blockers.map((b) => <li key={b}>{b}</li>)}</ul> : "None"}</td>
            <td>{r.reclaimed_bytes == null ? "—" : formatStorageBytes(r.reclaimed_bytes)}</td>
          </tr>)}
        </tbody>
      </table>
    </TableScroll>
    {value.unregistered_test_databases.length > 0 && <div className={panel} role="note">
      <h3 className="font-semibold">Test databases without a creation record</h3>
      <p className="text-sm">These are never deleted automatically. Review them in Databases and record a disposition.</p>
      <ul className="mt-2 list-disc pl-5 text-sm">{value.unregistered_test_databases.map((u) => <li key={u.oid}>{u.name} ({formatStorageBytes(u.bytes)})</li>)}</ul>
    </div>}
    {value.protected === null ? <p className={panel}>Protected resource list unavailable.</p> : <details className={panel}>
      <summary className="cursor-pointer font-semibold">Always protected ({value.protected.length})</summary>
      <ul className="mt-2 grid gap-1 text-sm">{value.protected.map((resource) => <li key={resource.name} className="break-words">
        <span className="font-semibold">{resource.name}</span> · {resource.reason}
      </li>)}</ul>
    </details>}
    <details className={panel}>
      <summary className="cursor-pointer font-semibold">Audit trail ({value.events.length} latest events)</summary>
      <ul className="mt-2 grid gap-1 text-sm">{value.events.map((e, i) => <li key={`${e.identity_key}-${e.recorded_at}-${i}`}>
        {formatStorageTime(e.recorded_at)} · <span className="font-semibold">{e.event}</span> · <span className="break-all">{e.identity_key}</span>
      </li>)}</ul>
    </details>
  </div>;
}

function ReportCard({ report }: { report: MaintenanceReport }) {
  return <li className={panel}>
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h4 className="font-semibold">{report.cadence[0] + report.cadence.slice(1).toLowerCase()} report {report.slot}</h4>
      <span className={report.alerts ? "text-[var(--warning)]" : ""}>{report.state === "RUNNING" ? "Running" : `${report.alerts} alert${report.alerts === 1 ? "" : "s"}`}</span>
    </div>
    {report.error && <p role="alert" className="text-[var(--error)]">Check failed: {report.error}</p>}
    <ul className="mt-2 grid gap-1 text-sm">{report.findings.map((f, i) => <li key={`${f.task}-${i}`} className={severityTone[f.severity]}>
      <span className="font-semibold">{f.severity === "INFO" ? "" : `${f.severity}: `}{f.task.replace(/_/g, " ")}</span> — {f.message}
      {f.bytes != null && ` (${formatStorageBytes(f.bytes)})`}{f.count != null && ` · ${f.count}`}
      {f.items && f.items.length > 0 && <details><summary className="cursor-pointer">Details</summary><ul className="list-disc pl-5">{f.items.map((item) => <li key={item} className="break-all">{item}</li>)}</ul></details>}
    </li>)}</ul>
    <p className="mt-1 text-xs">Started {formatStorageTime(report.started_at)}{report.finished_at ? `, finished ${formatStorageTime(report.finished_at)}` : ""}</p>
  </li>;
}

export function MaintenancePanel() {
  const { value, error, refresh } = useLoader<MaintenanceStatus>(storageManagement.maintenance);
  if (error) return <p role="alert" className="text-[var(--error)]">{error} <button type="button" className={button} onClick={() => void refresh()}>Retry</button></p>;
  if (!value) return <p>Loading maintenance reports…</p>;
  return <div className="grid gap-4">
    <div className={panel}>
      <h3 className="text-lg font-semibold">Scheduled maintenance</h3>
      {value.policy ? <p className="mt-1 text-sm">Daily: capacity, growth (warning above {formatStorageBytes(value.policy.growth_warning_bytes_per_day)} a day), abandoned
        resources (more than {value.policy.max_non_operating_databases} non-operating databases) and backup health. Weekly: artifacts unchanged for{" "}
        {value.policy.stale_after_days} days and measured savings. Monthly: recovery integrity and redundant databases. Reports never delete anything.</p>
        : <p className="mt-1 text-sm">Not enabled by the storage policy.</p>}
    </div>
    {value.reports.length === 0 ? <p>No maintenance reports yet.</p>
      : <ul className="grid gap-3">{value.reports.map((r) => <ReportCard key={r.run_id} report={r} />)}</ul>}
  </div>;
}
