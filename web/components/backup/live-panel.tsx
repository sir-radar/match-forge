"use client";

import { useEffect, useState, type ReactNode } from "react";
import { Fact, Modal, Problem } from "@/components/backup/modal";
import { useRequest } from "@/components/backup/use-request";
import type { StreamState } from "@/hooks/use-backup-stream";
import { backupApi, destinationLabel, destinationPath, formatBytes, formatDate, formatDuration, jobStatusLabel, nextAction, STAGES, stageLabel, type BackupJob, type BackupRecord, type BackupView } from "@/lib/backup";

const panel = "grid gap-5 rounded-sm border border-mf-highest bg-mf-lowest p-6";

export function LivePanel({ view, stream, onOpen }: { view: BackupView; stream: StreamState; onOpen: (id: string) => void }) {
  if (view.active) return <ActiveBackup key={view.active.id} job={view.active} stream={stream} generatedAt={view.generated_at} onOpen={onOpen} />;
  return <IdlePanel view={view} onOpen={onOpen} />;
}

// The clock starts at the API's time, so the server and the browser render the same text.
function useNow(start: string, running: boolean): number {
  const [now, setNow] = useState(() => Date.parse(start));
  useEffect(() => {
    if (!running) return;
    const tick = () => setNow(Date.now());
    const first = window.setTimeout(tick, 0), timer = window.setInterval(tick, 1000);
    return () => { window.clearTimeout(first); window.clearInterval(timer); };
  }, [running]);
  return now;
}

/** 100% is reserved for a verified backup. */
export const percent = (job: BackupJob) => job.state === "COMPLETED" ? 100 : Math.min(99, Math.floor(job.overall_progress * 100));

function ActiveBackup({ job, stream, generatedAt, onOpen }: { job: BackupJob; stream: StreamState; generatedAt: string; onOpen: (id: string) => void }) {
  const working = job.state !== "PAUSED";
  const now = useNow(generatedAt, working);
  const started = job.started_at ?? job.requested_at;
  const value = percent(job);
  return <section aria-labelledby="live-backup" className={panel}>
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div>
        <h2 id="live-backup" className="flex flex-wrap items-center gap-3 text-xl font-semibold">
          <span role="status">{jobStatusLabel(job)}</span>
          <LiveState job={job} stream={stream} now={now} />
        </h2>
        <p className="mf-muted mt-1 text-sm">{currentOperation(job)}</p>
      </div>
      <Controls job={job} />
    </div>
    <div>
      <div className="flex items-baseline justify-between gap-4">
        <span className="text-3xl font-semibold tabular-nums">{value}%</span>
        {job.progress_is_estimated && <span className="mf-muted text-xs">Estimated from completed work</span>}
      </div>
      <div role="progressbar" aria-label="Backup progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={value} aria-valuetext={`${value}%, ${stageLabel(job.stage)}`}
        className="mt-2 h-2.5 overflow-hidden rounded-sm border border-transparent bg-mf-highest">
        <div className={`h-full transition-[width] duration-700 motion-reduce:transition-none ${job.state === "PAUSED" ? "bg-mf-outline" : "bg-mf-primary"}`} style={{ width: `${value}%` }} />
      </div>
      <StageStepper current={job.stage} />
    </div>
    <dl className="grid grid-cols-2 gap-4 md:grid-cols-4">
      <Fact label="Processed in this step">{job.bytes_total === null ? "Not measured" : `${formatBytes(job.bytes_processed ?? 0)} of ${formatBytes(job.bytes_total)}`}</Fact>
      <Fact label="New data stored">{formatBytes(job.bytes_uploaded)}</Fact>
      <Fact label="Speed">{(job.bytes_per_second ?? 0) >= 1000 ? `${formatBytes(job.bytes_per_second)}/s` : "Not measured"}</Fact>
      <Fact label="Time left in this step">{job.remaining_seconds === null ? "Not known yet" : `About ${formatDuration(job.remaining_seconds)}`}</Fact>
      <Fact label="Started">{formatDate(started)}</Fact>
      <Fact label="Elapsed">{formatDuration(((job.paused_at ? Date.parse(job.paused_at) : now) - Date.parse(started)) / 1000)}</Fact>
      <Fact label="Last update">{lastUpdate(job, now)}</Fact>
      <Fact label="Attempt">{job.attempts || "Not started"} · <button type="button" className="underline" onClick={() => onOpen(job.id)}>Activity and log</button></Fact>
      {job.destination && <Fact label="Destination">{destinationLabel(job.destination)}
        {destinationPath(job.destination) && <code className="mf-muted mt-0.5 block text-xs break-all">{destinationPath(job.destination)}</code>}
      </Fact>}
    </dl>
  </section>;
}

function StageStepper({ current }: { current: BackupJob["stage"] }) {
  const activeIndex = STAGES.indexOf(current);
  return <ol aria-label="Backup stages" className="mt-3 grid grid-cols-2 gap-2 text-xs sm:grid-cols-3 lg:grid-cols-6">
    {STAGES.map((stage, index) => {
      const done = index < activeIndex;
      const active = index === activeIndex;
      return <li key={stage} className={`rounded-sm border px-2 py-1 ${active ? "border-mf-primary font-semibold" : done ? "border-mf-highest mf-muted" : "border-mf-highest/50 mf-muted"}`}>
        {done ? "✓ " : active ? "● " : ""}{stageLabel(stage)}
      </li>;
    })}
  </ol>;
}

function lastUpdate(job: BackupJob, now: number): string {
  if (!job.heartbeat_at) return "Not started";
  if (job.state === "PAUSED") return formatDate(job.heartbeat_at);
  return `${formatDuration(Math.max(0, now - Date.parse(job.heartbeat_at)) / 1000)} ago`;
}

function currentOperation(job: BackupJob): string {
  if (job.state === "QUEUED") {
    const reason = job.waiting_reason ?? "Waiting to start";
    return job.next_attempt_at ? `${reason} Next try ${formatDate(job.next_attempt_at)}.` : reason;
  }
  if (job.state === "PAUSED") return `${stageLabel(job.stage)} · paused ${formatDate(job.paused_at)}. Resume within three days to keep the saved progress.`;
  if (job.state === "PAUSING") return "Stopping safely and saving progress.";
  if (job.state === "CANCELLING") return "Stopping and removing temporary files.";
  return [stageLabel(job.stage), job.detail].filter(Boolean).join(" · ");
}

function LiveState({ job, stream, now }: { job: BackupJob; stream: StreamState; now: number }) {
  if (stream === "offline") return <span className="mf-badge" data-priority="1">Reconnecting · last known state</span>;
  const silent = job.state === "RUNNING" && job.heartbeat_at !== null && now - Date.parse(job.heartbeat_at) > 60_000;
  if (job.stale || silent) return <span className="mf-badge" data-priority="1">No update from the worker</span>;
  return stream === "live" && job.state !== "PAUSED" ? <span className="mf-badge" data-priority="2">Live</span> : null;
}

function Controls({ job }: { job: BackupJob }) {
  const [confirming, setConfirming] = useState<"pause" | "cancel" | null>(null);
  const { run, pending, error } = useRequest();
  // The new state arrives over the live connection, so the buttons never guess it.
  const send = (action: "pause" | "resume" | "cancel") => run(action, () => backupApi.control(job.id, action));
  const confirm = async (action: "pause" | "cancel") => { if (await send(action)) setConfirming(null); };
  return <div className="flex flex-wrap items-center gap-2">
    {job.can_resume && <button type="button" className="mf-button mf-button-primary" disabled={pending !== null} onClick={() => void send("resume")}>Resume</button>}
    {job.can_pause && <button type="button" className="mf-button" disabled={pending !== null} onClick={() => setConfirming("pause")}>Pause</button>}
    {job.can_cancel && <button type="button" className="mf-button" disabled={pending !== null} onClick={() => setConfirming("cancel")}>Cancel</button>}
    {!confirming && <Problem>{error}</Problem>}
    {confirming && <Modal title={confirming === "pause" ? "Pause this backup?" : "Cancel this backup?"} onClose={() => setConfirming(null)}>
      <p className="text-sm">{confirming === "pause" ? job.pause_effect ?? "This step is almost done and can no longer be paused."
        : "The backup stops, and its temporary files and unfinished data are removed. Earlier backups are not affected."}</p>
      <Problem>{error}</Problem>
      <button type="button" className="mf-button mf-button-primary justify-self-start" disabled={pending !== null || (confirming === "pause" && !job.can_pause)}
        onClick={() => void confirm(confirming)}>{confirming === "pause" ? "Pause backup" : "Cancel backup"}</button>
    </Modal>}
  </div>;
}

function IdlePanel({ view, onOpen }: { view: BackupView; onOpen: (id: string) => void }) {
  const last = view.last_finished;
  const title: ReactNode = !last ? "No backup yet" : last.state === "FAILED" ? "The last backup failed" : last.state === "CANCELLED" ? "The last backup was cancelled" : "The last backup completed";
  return <section aria-labelledby="live-backup" className={panel}>
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="max-w-2xl">
        <h2 id="live-backup" className="text-xl font-semibold"><span role="status">{title}</span></h2>
        <p className="mf-muted mt-1 text-sm">{last ? lastOutcome(last) : "Progress appears here while a backup runs."}</p>
        {last?.state === "COMPLETED" && (last.destination ?? view.destination.configured) && (
          <p className="mf-muted mt-1 text-xs">
            Stored on {destinationLabel(last.destination ?? view.destination.configured)}
            {destinationPath(last.destination ?? view.destination.configured) && <> at <code className="break-all">{destinationPath(last.destination ?? view.destination.configured)}</code></>}
          </p>
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        {last && <button type="button" className="mf-button" onClick={() => onOpen(last.id)}>View details</button>}
        {last?.can_retry && <RetryButton id={last.id} />}
      </div>
    </div>
  </section>;
}

function lastOutcome(last: BackupRecord): string {
  if (last.state === "FAILED") return `${last.error_message ?? "It did not finish."} ${nextAction(last.error_code)}`;
  if (last.state === "CANCELLED") return `Stopped ${formatDate(last.finished_at)}. Earlier backups were not affected.`;
  return `Stored, read back and test-restored ${formatDate(last.verified_at ?? last.finished_at)}.`;
}

export function RetryButton({ id, onDone }: { id: string; onDone?: () => void }) {
  const { run, pending, error } = useRequest();
  return <>
    <button type="button" className="mf-button mf-button-primary" disabled={pending !== null}
      onClick={() => void run("retry", () => backupApi.control(id, "retry")).then((done) => { if (done) onDone?.(); })}>{pending ? "Retrying…" : "Retry"}</button>
    <Problem>{error}</Problem>
  </>;
}
