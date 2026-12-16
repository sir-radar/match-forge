"use client";

import { useEffect, useState } from "react";
import { ActionButton } from "@/components/external-sources/owner-actions";
import { StatusBadge } from "@/components/backup/history";
import { RetryButton } from "@/components/backup/live-panel";
import { Fact, Modal, Problem } from "@/components/backup/modal";
import { ownerError } from "@/components/backup/settings-dialog";
import { useRequest } from "@/components/backup/use-request";
import { backupApi, backupScopeLabel, destinationLabel, destinationPath, eventLabel, formatBytes, formatDate, formatDuration, nextAction, retentionReasonLabel, stageLabel, type BackupAttempt, type BackupDetail } from "@/lib/backup";

const heading = "font-semibold";
const section = "grid gap-3 border-t border-mf-highest pt-4";

export function DetailDrawer({ id, revision, onClose }: { id: string; revision: string; onClose: () => void }) {
  const [detail, setDetail] = useState<BackupDetail | null>(null), [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let current = true;
    backupApi.detail(id).then(
      (result) => { if (current) { setDetail(result); setError(null); } },
      (cause: Error) => { if (current) setError(cause.message); },
    );
    return () => { current = false; };
  }, [id, revision]);
  return <Modal title="Backup details" side onClose={onClose}>
    <Problem>{error}</Problem>
    {!detail && !error && <p role="status" className="text-sm">Loading…</p>}
    {detail && <Detail detail={detail} onChange={setDetail} />}
  </Modal>;
}

function Detail({ detail, onChange }: { detail: BackupDetail; onChange: (detail: BackupDetail) => void }) {
  return <>
    <Failure detail={detail} />
    <dl className="grid grid-cols-2 gap-4">
      <Fact label="Status"><StatusBadge backup={detail} /></Fact>
      <Fact label="Type">{detail.trigger === "SCHEDULED" ? "Scheduled" : "Manual"}</Fact>
      <Fact label="Started">{formatDate(detail.started_at)}</Fact>
      <Fact label="Finished">{detail.finished_at ? formatDate(detail.finished_at) : "Not finished"}</Fact>
      <Fact label="Covers">{backupScopeLabel(detail.scope)}</Fact>
      <Fact label="Destination">{destinationLabel(detail.destination)}
        {destinationPath(detail.destination) && <code className="mf-muted mt-0.5 block text-xs break-all">{destinationPath(detail.destination)}</code>}
      </Fact>
      <Fact label="Backup ID"><code className="text-xs">{detail.id}</code></Fact>
      {detail.snapshot_id && <Fact label="Snapshot"><code className="text-xs">{detail.snapshot_id}</code></Fact>}
    </dl>
    <Verification detail={detail} />
    <Keeping detail={detail} onChange={onChange} />
    {detail.attempts.length > 0 && <section aria-labelledby="backup-attempts" className={section}>
      <h3 id="backup-attempts" className={heading}>Attempts</h3>
      <ol className="grid gap-2 text-sm">{detail.attempts.map((attempt) => <Attempt key={attempt.run_id} attempt={attempt} />)}</ol>
    </section>}
    {detail.events.length > 0 && <section aria-labelledby="backup-activity" className={section}>
      <h3 id="backup-activity" className={heading}>Activity</h3>
      <ol className="grid gap-1 text-sm">{detail.events.map((event) => <li key={event.id} className="grid grid-cols-[9.5rem_1fr] gap-3">
        <time dateTime={event.recorded_at} className="mf-muted">{formatDate(event.recorded_at)}</time><span>{eventLabel(event)}</span></li>)}</ol>
    </section>}
    <Log id={detail.id} />
  </>;
}

function Failure({ detail }: { detail: BackupDetail }) {
  if (detail.state !== "FAILED") return null;
  return <div className="grid gap-2 border-l-2 border-mf-error pl-4 text-sm">
    <p className="font-semibold">Failed while: {stageLabel(detail.job?.error_stage).toLowerCase()}</p>
    <p>{detail.error_message}</p>
    <p>{nextAction(detail.error_code)}</p>
    {detail.can_retry ? <div className="flex items-center gap-3"><RetryButton id={detail.id} /><span className="mf-muted">Continues from saved progress when it is still valid.</span></div>
      : <p className="mf-muted">This attempt cannot be retried.</p>}
  </div>;
}

function Verification({ detail }: { detail: BackupDetail }) {
  const facts = detail.verification;
  if (!facts) return null;
  const size = (key: string) => formatBytes(typeof facts[key] === "number" ? facts[key] as number : null);
  const stageTimings = typeof facts.stage_timings === "object" && facts.stage_timings !== null && !Array.isArray(facts.stage_timings)
    ? Object.entries(facts.stage_timings as Record<string, unknown>).filter((entry): entry is [string, number] => typeof entry[1] === "number")
    : [];
  return <section aria-labelledby="backup-verification" className={section}>
    <h3 id="backup-verification" className={heading}>Verification</h3>
    <ul className="grid gap-1 text-sm">
      <li>✓ Stored and found at the destination</li>
      <li>✓ Read back in full; every file matched its SHA-256 checksum</li>
      <li>✓ Restored into a separate test database{facts.globals_restored === true && ", including roles and ownership"}</li>
    </ul>
    <dl className="grid grid-cols-2 gap-4">
      <Fact label="Data captured">{formatDate(detail.captured_at)}</Fact>
      <Fact label="Verified">{formatDate(detail.verified_at)}</Fact>
      <Fact label="Original size">{formatBytes(detail.original_bytes)}</Fact>
      <Fact label="Added to the destination">{formatBytes(detail.added_bytes)}</Fact>
      <Fact label="Database part">{size("database_dump_bytes")}</Fact>
      <Fact label="Compression">Restic (Zstandard), deduplicated</Fact>
      <Fact label="PostgreSQL">{typeof facts.postgres_version === "string" ? facts.postgres_version.replace(/^PostgreSQL | \(.*| on .*/g, "") : "Not recorded"}</Fact>
      {typeof facts.snapshot_lsn === "string" && <Fact label="Snapshot WAL LSN"><code className="text-xs">{facts.snapshot_lsn}</code></Fact>}
      {typeof facts.manifest_sha256 === "string" && <Fact label="Manifest SHA-256"><code className="text-xs">{facts.manifest_sha256}</code></Fact>}
    </dl>
    {stageTimings.length > 0 && <div className="text-xs">
      <p className="mf-muted font-semibold">Stage timings</p>
      <p className="mt-1">{stageTimings.map(([k, v]) => `${k}: ${formatDuration(v)}`).join(" · ")}</p>
    </div>}
  </section>;
}

function Keeping({ detail, onChange }: { detail: BackupDetail; onChange: (detail: BackupDetail) => void }) {
  const { run, pending, error } = useRequest();
  if (detail.state !== "COMPLETED") return null;
  if (detail.expired_at) return <p className="text-sm">Deleted by the retention policy {formatDate(detail.expired_at)}.</p>;
  if (detail.source === "LEGACY") return <p className="mf-muted text-sm">Made before this page existed. The retention policy never deletes it.</p>;
  return <section aria-labelledby="backup-keeping" className={section}>
    <h3 id="backup-keeping" className={heading}>Retention</h3>
    <p className="text-sm">{detail.retention_reason ? retentionReasonLabel(detail.retention_reason) : detail.protected ? "Kept: protected" : "Kept: no retention policy is on"}</p>
    {detail.protected ? <div><ActionButton label="Remove protection" owner perform={async () => {
      try { onChange(await backupApi.protect(detail.id, false)); } catch (cause) { throw ownerError(cause); }
    }} /></div> : <button type="button" className="mf-button justify-self-start" disabled={pending !== null}
      onClick={() => void run("protect", () => backupApi.protect(detail.id, true)).then((result) => { if (result) onChange(result); })}>Protect from deletion</button>}
    <Problem>{error}</Problem>
  </section>;
}

const KINDS = { START: "Started", RESUME: "Resumed after a pause", RECOVER: "Continued after an interruption", RETRY: "Retried" } as const;
const OUTCOMES = { COMPLETED: "completed", PAUSED: "paused", CANCELLED: "cancelled", INTERRUPTED: "interrupted", FAILED: "failed" } as const;

function Attempt({ attempt }: { attempt: BackupAttempt }) {
  const seconds = attempt.finished_at ? (Date.parse(attempt.finished_at) - Date.parse(attempt.started_at)) / 1000 : null;
  return <li><span className="font-semibold">{attempt.attempt}.</span> {KINDS[attempt.kind]} {formatDate(attempt.started_at)} at “{stageLabel(attempt.from_stage).toLowerCase()}”
    {attempt.outcome ? ` · ${OUTCOMES[attempt.outcome]}${seconds === null ? "" : ` after ${formatDuration(seconds)}`}` : " · running"}
    {attempt.error_message && <span className="mf-muted block">{attempt.error_message}</span>}</li>;
}

function Log({ id }: { id: string }) {
  const [lines, setLines] = useState<{ attempt: number; text: string }[] | null>(null);
  const { run, pending, error } = useRequest();
  const load = () => run("log", () => backupApi.log(id)).then((result) => { if (result) setLines(result.lines); });
  return <details className={section} onToggle={(event) => { if (event.currentTarget.open) void load(); }}>
    <summary className="cursor-pointer text-sm font-semibold">View logs</summary>
    {pending && !lines && <p role="status" className="text-sm">Loading…</p>}
    <Problem>{error}</Problem>
    {lines && (lines.length === 0 ? <p className="mf-muted mt-2 text-sm">No log is kept for this backup.</p>
      : <pre tabIndex={0} aria-label="Backup log" className="mt-2 max-h-80 overflow-auto bg-mf-lowest p-3 text-xs whitespace-pre-wrap wrap-anywhere">{lines.map((line) => `[${line.attempt}] ${line.text}`).join("\n")}</pre>)}
  </details>;
}
