"use client";

import { useState } from "react";
import { DetailDrawer } from "@/components/backup/detail-drawer";
import { BackupHistory } from "@/components/backup/history";
import { LivePanel } from "@/components/backup/live-panel";
import { Fact } from "@/components/backup/modal";
import { ScheduleDialog } from "@/components/backup/schedule-dialog";
import { SettingsDialog } from "@/components/backup/settings-dialog";
import { StartDialog } from "@/components/backup/start-dialog";
import { useBackupStream } from "@/hooks/use-backup-stream";
import { backupScopeLabel, destinationLabel, destinationPath, formatBytes, formatDate, releaseDecisionLabel, scheduleLabel, type BackupView } from "@/lib/backup";

const HEALTH = { HEALTHY: ["Healthy", "2"], ATTENTION: ["Attention required", undefined], FAILED: ["Failed", "1"] } as const;

export function BackupCenter({ initial, initialError = null }: { initial: BackupView | null; initialError?: string | null }) {
  const { view, setView, stream } = useBackupStream(initial);
  const [dialog, setDialog] = useState<"start" | "schedule" | "settings" | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const close = () => setDialog(null);
  const blocked = !view?.ready || view.active !== null;
  return <div className="page grid content-start gap-8">
    <header className="flex flex-wrap items-center justify-between gap-4">
      <div><h1 className="text-2xl font-semibold">Backup &amp; Recovery</h1><p className="mf-muted mt-1 text-sm">Manage database backups and recovery.</p></div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="mf-button" disabled={!view?.ready} onClick={() => setDialog("schedule")}>Manage schedule</button>
        <button type="button" className="mf-button" disabled={!view?.ready} onClick={() => setDialog("settings")}>Settings</button>
        <button type="button" className="mf-button mf-button-primary" disabled={blocked} onClick={() => setDialog("start")}>Back up now</button>
      </div>
    </header>
    {!view && <p role="alert">{initialError ?? "Backup status is unavailable."} This page connects again by itself.</p>}
    {view && <>
      <Overview view={view} />
      {view.ready && <LivePanel view={view} stream={stream} onOpen={setOpenId} />}
      {view.ready && <BackupHistory revision={revision(view)} onOpen={setOpenId} />}
      <Recovery view={view} />
      {dialog === "start" && <StartDialog onClose={close} />}
      {dialog === "schedule" && <ScheduleDialog schedule={view.schedule} onClose={close} onSaved={setView} />}
      {dialog === "settings" && <SettingsDialog view={view} onClose={close} onSaved={setView} />}
      {openId && <DetailDrawer key={openId} id={openId} revision={revision(view)} onClose={() => setOpenId(null)} />}
    </>}
  </div>;
}

// Changes with a state, stage or attempt, not with every progress update.
const revision = ({ active, last_finished }: BackupView) =>
  [active?.id, active?.state, active?.stage, active?.attempts, last_finished?.id, last_finished?.finished_at].join("|");

function Overview({ view }: { view: BackupView }) {
  const [label, priority] = HEALTH[view.health];
  return <section aria-label="Overview" className="grid gap-4">
    <div className="flex flex-wrap items-center gap-3 text-sm"><span className="mf-badge" data-priority={priority}>{label}</span>{view.reasons.join(" ")}</div>
    {view.ready && <dl className="grid grid-cols-2 gap-x-6 gap-y-4 border-y border-mf-highest py-4 md:grid-cols-5">
      <Fact label="Latest verified backup">{view.latest ? formatDate(view.latest.finished_at) : "None"}</Fact>
      <Fact label="Backups stored">{view.stored.backups}</Fact>
      <Fact label="Storage used">{formatBytes(view.stored.repository_bytes)}</Fact>
      <Fact label="Next backup">{view.schedule.next_run_at ? formatDate(view.schedule.next_run_at) : "None planned"}<span className="mf-muted block text-xs">{scheduleLabel(view.schedule)}</span></Fact>
      <Fact label="Destination">{destinationLabel(view.destination.configured)}
        {destinationPath(view.destination.configured) && <code className="mf-muted block text-xs break-all">{destinationPath(view.destination.configured)}</code>}
        <DestinationNote view={view} />
      </Fact>
    </dl>}
  </section>;
}

function DestinationNote({ view }: { view: BackupView }) {
  const { check, configured } = view.destination;
  const drive = configured?.kind !== "S3";
  const note = !check ? "Not checked yet" : check.state !== "READY" ? check.message : drive && view.drive_in_use ? "In use: do not disconnect" : "Connected";
  return <span className="mf-muted block text-xs">{note}</span>;
}

function Recovery({ view }: { view: BackupView }) {
  const { latest, release_copies: copies, release_readiness: readiness } = view;
  return <section aria-labelledby="backup-recovery" className="grid gap-3">
    <h2 id="backup-recovery" className="text-lg font-semibold">Recovery</h2>
    <dl className="grid gap-x-6 gap-y-4 sm:grid-cols-2 lg:grid-cols-4">
      <Fact label="You can restore to">{latest?.captured_at ? formatDate(latest.captured_at) : "No verified backup yet"}</Fact>
      <Fact label="Last test restore">{latest?.verified_at ? `Passed ${formatDate(latest.verified_at)}` : "Not run yet"}</Fact>
      <Fact label="Covers">{latest ? backupScopeLabel(latest.scope) : "Not recorded"}</Fact>
      <Fact label="Point-in-time recovery">{view.wal && view.wal.archive_status !== "DISABLED" ? "Not verified" : "Off: changes after a backup cannot be restored"}</Fact>
      {copies?.destinations.map((copy) => <Fact key={copy.name} label={`Release safety copy · ${copy.name}`}>
        {copy.latest_point ? formatDate(copy.latest_point.captured_at) : "None"}{!copy.available && " · not available now"}
        {copies.copy_status?.[copy.name] && copies.copy_status[copy.name].state !== "COMPLETED" &&
          <span className="mf-muted block text-xs">{copies.copy_status[copy.name].pending_points} newer point(s) not yet copied: {copies.copy_status[copy.name].detail}</span>}</Fact>)}
      {readiness && <Fact label="Release check">{releaseDecisionLabel(readiness.decision)}<span className="mf-muted block text-xs">{readiness.reason}</span></Fact>}
    </dl>
    <p className="mf-muted text-sm">Every backup is restored into a separate test database before it counts. This page never restores over the live database; follow the recovery guide in docs/recovery.md for that.</p>
  </section>;
}
