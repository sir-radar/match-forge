"use client";

import { useState } from "react";
import { Input } from "@/components/ui/input";
import { Fact, Modal, Problem } from "@/components/backup/modal";
import { useRequest } from "@/components/backup/use-request";
import { backupApi, formatDate, STATE_LABELS, WEEKDAYS, type BackupSchedule, type BackupView } from "@/lib/backup";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";

const DEFAULT: BackupSchedule = { enabled: true, frequency: "DAILY", time: "02:30", timezone: DISPLAY_TIME_ZONE };
const field = "grid gap-1 text-sm";
export const select = "h-9 rounded-sm border border-mf-highest bg-mf-lowest px-2 text-sm text-mf-ink";

export function ScheduleDialog({ schedule, onClose, onSaved }: { schedule: BackupView["schedule"]; onClose: () => void; onSaved: (view: BackupView) => void }) {
  const [draft, setDraft] = useState<BackupSchedule>(schedule.settings ?? DEFAULT);
  const { run, pending, error } = useRequest();
  const change = (part: Partial<BackupSchedule>) => setDraft((current) => ({ ...current, ...part }));
  const save = async () => {
    const view = await run("save", () => backupApi.saveSchedule(requestSchedule(draft)));
    if (view) { onSaved(view); onClose(); }
  };
  return <Modal title="Backup schedule" onClose={onClose}>
    <form className="grid gap-4" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      {schedule.source === "POLICY" && <p className="text-sm">A backup now starts every {Math.round(schedule.interval_days ?? 0)} days under the storage policy. Saving a schedule here replaces that.</p>}
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={draft.enabled} onChange={(event) => change({ enabled: event.target.checked })} />Back up automatically</label>
      <div className="grid grid-cols-2 gap-4">
        <label className={field}>Repeat
          <select className={select} value={draft.frequency} onChange={(event) => change(frequency(event.target.value as BackupSchedule["frequency"], draft))}>
            <option value="DAILY">Every day</option><option value="WEEKLY">On chosen days</option><option value="CUSTOM">Every few days</option>
          </select>
        </label>
        <label className={field}>Time<Input type="time" required value={draft.time} onChange={(event) => change({ time: event.target.value })} /></label>
      </div>
      {draft.frequency === "WEEKLY" && <fieldset className="flex flex-wrap gap-x-4 gap-y-2 text-sm"><legend className="mb-1">Days</legend>
        {WEEKDAYS.map(({ value, name }) => <label key={value} className="flex items-center gap-1.5">
          <input type="checkbox" checked={draft.weekdays?.includes(value) ?? false} onChange={(event) => change({ weekdays: event.target.checked ? [...draft.weekdays ?? [], value] : draft.weekdays?.filter((day) => day !== value) })} />{name}
        </label>)}
      </fieldset>}
      {draft.frequency === "CUSTOM" && <label className={field}>Days between backups
        <Input type="number" required min={1} max={90} value={draft.interval_days ?? ""} onChange={(event) => change({ interval_days: event.target.valueAsNumber || undefined })} />
      </label>}
      <label className={field}>Time zone<Input required value={draft.timezone} onChange={(event) => change({ timezone: event.target.value })} /></label>
      <p className="mf-muted text-sm">The API on this Mac starts scheduled backups. If the drive or the service is away at that time, it tries again every hour.</p>
      <Problem>{error}</Problem>
      <button type="submit" className="mf-button mf-button-primary justify-self-start" disabled={pending !== null || (draft.frequency === "WEEKLY" && !draft.weekdays?.length)}>{pending ? "Saving…" : "Save schedule"}</button>
    </form>
    <ScheduleHistory schedule={schedule} />
  </Modal>;
}

function frequency(value: BackupSchedule["frequency"], draft: BackupSchedule): Partial<BackupSchedule> {
  if (value === "WEEKLY") return { frequency: value, weekdays: draft.weekdays?.length ? draft.weekdays : [7] };
  return value === "CUSTOM" ? { frequency: value, interval_days: draft.interval_days ?? 3 } : { frequency: value };
}

// Only the fields of the chosen frequency are sent.
function requestSchedule({ enabled, frequency: repeat, time, timezone, weekdays, interval_days, anchor }: BackupSchedule): BackupSchedule {
  return {
    enabled, frequency: repeat, time, timezone,
    ...(repeat === "WEEKLY" ? { weekdays } : {}), ...(repeat === "CUSTOM" ? { interval_days, ...(anchor ? { anchor } : {}) } : {}),
  };
}

function ScheduleHistory({ schedule }: { schedule: BackupView["schedule"] }) {
  const last = schedule.last_run;
  return <div className="grid gap-3 border-t border-mf-highest pt-4">
    <dl className="grid grid-cols-2 gap-4">
      <Fact label="Next backup">{schedule.next_run_at ? formatDate(schedule.next_run_at) : "None planned"}</Fact>
      <Fact label="Last scheduled backup">{last ? `${formatDate(last.requested_at)} · ${STATE_LABELS[last.state]}` : "None yet"}</Fact>
    </dl>
    {schedule.skipped.length > 0 && <div className="text-sm"><h3 className="font-semibold">Did not start</h3>
      <ul className="mt-1 grid gap-1">{schedule.skipped.map((event) => <li key={event.id}>{formatDate(event.recorded_at)}: {String(event.detail.reason ?? "Reason not recorded")}</li>)}</ul>
    </div>}
  </div>;
}
