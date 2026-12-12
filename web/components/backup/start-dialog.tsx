"use client";

import { useEffect, useRef, useState } from "react";
import { Fact, Modal, Problem } from "@/components/backup/modal";
import { useRequest } from "@/components/backup/use-request";
import { backupApi, backupScopeLabel, formatBytes, type BackupPreflight } from "@/lib/backup";

/** Checks the destination, files and space, shows what the backup covers, then starts it. */
export function StartDialog({ onClose }: { onClose: () => void }) {
  const [preflight, setPreflight] = useState<BackupPreflight | null>(null);
  const { run, pending, error } = useRequest();
  // One ID per opened dialog: pressing Start twice cannot create two backups.
  const requestId = useRef<string>(undefined);
  const check = () => run("check", backupApi.preview).then((result) => setPreflight(result ?? null));
  useEffect(() => { void run("check", backupApi.preview).then((result) => setPreflight(result ?? null)); }, [run]);
  const ready = preflight?.state === "READY";
  const start = async (reviewed: BackupPreflight) => {
    requestId.current ??= crypto.randomUUID();
    const id = requestId.current;
    if (await run("start", () => backupApi.start(id, reviewed))) onClose();
  };
  return <Modal title="Back up now" onClose={onClose}>
    {pending === "check" && <p role="status" className="text-sm">Checking the destination, files and free space…</p>}
    {preflight && pending !== "check" && <p role={ready ? undefined : "alert"} className={`text-sm ${ready ? "" : "text-mf-error"}`}>{preflight.message}</p>}
    {ready && <dl className="grid grid-cols-2 gap-4">
      <Fact label="Covers">{backupScopeLabel(preflight.scope)}</Fact>
      <Fact label="Data to back up">About {formatBytes(preflight.capture_bytes)}</Fact>
      <Fact label="Registered files">{preflight.referenced_files.toLocaleString("en-GB")}</Fact>
      <Fact label="Temporary space on this Mac">{formatBytes(preflight.working_bytes)}</Fact>
    </dl>}
    {ready && <Exclusions preflight={preflight} />}
    <Problem>{error}</Problem>
    <div className="flex flex-wrap gap-2">
      <button type="button" className="mf-button mf-button-primary" disabled={!ready || pending !== null} onClick={() => preflight && void start(preflight)}>{pending === "start" ? "Starting…" : "Start backup"}</button>
      {!ready && <button type="button" className="mf-button" disabled={pending !== null} onClick={() => void check()}>Check again</button>}
    </div>
  </Modal>;
}

function Exclusions({ preflight }: { preflight: BackupPreflight }) {
  const count = preflight.scope === "GOVERNED_SCOPE" ? preflight.excluded_dependencies : preflight.scope === "RECOVERABLE_ONLY" ? preflight.known_unavailable_dependencies : 0;
  if (!count) return null;
  return <p className="text-sm text-mf-warning">{count.toLocaleString("en-GB")} {preflight.scope === "GOVERNED_SCOPE" ? "missing files are left out under recorded owner approvals" : "files are already missing and cannot be included"}. This backup cannot restore them.</p>;
}
