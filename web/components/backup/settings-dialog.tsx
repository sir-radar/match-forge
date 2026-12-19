"use client";

import { useState } from "react";
import { ActionButton, SourceActionError } from "@/components/external-sources/owner-actions";
import { Input } from "@/components/ui/input";
import { Fact, Modal, Problem } from "@/components/backup/modal";
import { useRequest } from "@/components/backup/use-request";
import { backupApi, BackupRequestError, destinationLabel, destinationPath, formatBytes, formatDate, retentionReasonLabel, type BackupRetention, type BackupView, type RetentionItem } from "@/lib/backup";

const COUNTS = [["keep_last", "Latest"], ["keep_daily", "Daily"], ["keep_weekly", "Weekly"], ["keep_monthly", "Monthly"]] as const;
const DEFAULT: BackupRetention = { enabled: true, keep_last: 7, keep_daily: 7, keep_weekly: 4, keep_monthly: 6 };

export function SettingsDialog({ view, onClose, onSaved }: { view: BackupView; onClose: () => void; onSaved: (view: BackupView) => void }) {
  return <Modal title="Backup settings" onClose={onClose}>
    <Destination initial={view.destination} />
    <Retention view={view} onSaved={onSaved} />
  </Modal>;
}

function Destination({ initial }: { initial: BackupView["destination"] }) {
  const [check, setCheck] = useState(initial.check);
  const { run, pending, error } = useRequest();
  const place = check?.destination ?? initial.configured, connected = check?.state === "READY";
  return <section aria-labelledby="backup-destination" className="grid gap-3">
    <h3 id="backup-destination" className="font-semibold">Destination</h3>
    <dl className="grid grid-cols-2 gap-4">
      <Fact label="Location">{destinationLabel(place)}
        {destinationPath(place) && <code className="mf-muted mt-0.5 block text-xs break-all">{destinationPath(place)}</code>}
      </Fact>
      <Fact label="Connection">{!check ? "Not checked yet" : connected ? "Connected" : check.message}</Fact>
      {place?.kind === "S3" && <>
        <Fact label="Region">{place.region || "Not set"}</Fact>
        <Fact label="Folder">{place.prefix || "Bucket root"}</Fact>
      </>}
      {check?.drive && <Fact label="Free space">{formatBytes(check.drive.free_bytes)} of {formatBytes(check.drive.capacity_bytes)}</Fact>}
      <Fact label="Encryption">{check?.encryption ?? "AES-256, encrypted before upload"}</Fact>
      <Fact label="Last backup stored">{formatDate(initial.last_upload_at)}</Fact>
      <Fact label="Last checked">{formatDate(check?.checked_at)}</Fact>
    </dl>
    <Problem>{error}</Problem>
    <button type="button" className="mf-button justify-self-start" disabled={pending !== null}
      onClick={() => void run("destination-check", backupApi.checkDestination).then((result) => { if (result) setCheck(result); })}>{pending ? "Testing…" : "Test connection"}</button>
    <p className="mf-muted text-sm">The destination and its keys are set in the server configuration, never in the browser.</p>
  </section>;
}

function Retention({ view, onSaved }: { view: BackupView; onSaved: (view: BackupView) => void }) {
  const [draft, setDraft] = useState<BackupRetention>(view.retention ?? { ...DEFAULT, enabled: false });
  const [plan, setPlan] = useState<RetentionItem[] | null>(null);
  const [saved, setSaved] = useState(false);
  const { run, pending, error } = useRequest();
  const change = (part: Partial<BackupRetention>) => { setDraft((current) => ({ ...current, ...part })); setPlan(null); setSaved(false); };
  const valid = draft.keep_last >= 1 && COUNTS.every(([key]) => Number.isInteger(draft[key]) && draft[key] >= 0 && draft[key] <= 366);
  // Turning the policy on can delete backups, so its effect is shown before it can be saved.
  const reviewed = !draft.enabled || plan !== null;
  return <section aria-labelledby="backup-retention" className="grid gap-3 border-t border-mf-highest pt-4">
    <h3 id="backup-retention" className="font-semibold">Retention</h3>
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={draft.enabled} onChange={(event) => change({ enabled: event.target.checked })} />Delete old backups automatically</label>
    {draft.enabled && <>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">{COUNTS.map(([key, label]) => <label key={key} className="grid gap-1 text-sm">{label}
        <Input type="number" min={key === "keep_last" ? 1 : 0} max={366} value={Number.isNaN(draft[key]) ? "" : draft[key]} onChange={(event) => change({ [key]: event.target.valueAsNumber })} />
      </label>)}</div>
      <button type="button" className="mf-button justify-self-start" disabled={!valid || pending !== null}
        onClick={() => void run("preview", () => backupApi.previewRetention(draft)).then((result) => { if (result) setPlan(result.backups ?? []); })}>Preview effect</button>
      {plan && <RetentionPlan plan={plan} />}
    </>}
    <Problem>{error}</Problem>
    {valid && reviewed && <div><ActionButton label="Save retention" owner primary onResult={() => setSaved(true)} perform={async () => {
      try { onSaved(await backupApi.saveRetention(draft)); } catch (cause) { throw ownerError(cause); }
    }} /></div>}
    {saved && <p role="status" className="text-sm">Retention saved.</p>}
    <p className="mf-muted text-sm">Cleanup runs after each verified backup and can leave one extra until the next. The newest verified backup, protected backups and backups made before this page existed are never deleted.{view.last_cleanup?.at && ` Last cleanup ${formatDate(view.last_cleanup.at)}: ${view.last_cleanup.removed ?? 0} removed.`}</p>
  </section>;
}

export const ownerError = (cause: unknown) => cause instanceof BackupRequestError
  ? new SourceActionError(cause.message, cause.ownerLocked ? "owner_locked" : undefined) : cause;

function RetentionPlan({ plan }: { plan: RetentionItem[] }) {
  const removed = plan.filter((item) => !item.keep);
  return <div className="text-sm">
    <p role="status" className="font-semibold">{removed.length === 0 ? "No backup would be deleted now." : `${removed.length} of ${plan.length} backups would be deleted after the next backup.`}</p>
    <ul className="mt-1 max-h-48 overflow-y-auto">{plan.map((item) => <li key={item.id} className={`flex justify-between gap-4 py-0.5 ${item.keep ? "" : "text-mf-error"}`}><span>{formatDate(item.captured_at)}</span><span>{retentionReasonLabel(item.reason)}</span></li>)}</ul>
  </div>;
}
