"use client";

import { useEffect, useState } from "react";
import { RetryButton } from "@/components/backup/live-panel";
import { Problem } from "@/components/backup/modal";
import { TableScroll } from "@/components/table-scroll";
import { Input } from "@/components/ui/input";
import { backupApi, formatBytes, formatDate, formatDuration, STATE_LABELS, type BackupFilter, type BackupHistoryPage, type BackupRecord } from "@/lib/backup";

const FILTERS: [BackupFilter, string][] = [["", "All"], ["successful", "Successful"], ["failed", "Failed"], ["in_progress", "In progress"]];
const cell = "text-sm!";

/** `revision` changes when a backup starts, stops or is changed, which reloads the page shown. */
export function BackupHistory({ revision, onOpen }: { revision: string; onOpen: (id: string) => void }) {
  const [filter, setFilter] = useState<BackupFilter>(""), [search, setSearch] = useState(""), [page, setPage] = useState(1);
  const [data, setData] = useState<BackupHistoryPage | null>(null), [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let current = true;
    const timer = window.setTimeout(() => {
      backupApi.history(filter, search.trim(), page).then(
        (result) => { if (current) { setData(result); setError(null); } },
        () => { if (current) setError("The history could not be loaded. It reloads with the next change."); },
      );
    }, search ? 250 : 0);
    return () => { current = false; window.clearTimeout(timer); };
  }, [filter, search, page, revision]);
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  return <section aria-labelledby="backup-history" className="grid gap-3">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 id="backup-history" className="text-lg font-semibold">History</h2>
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Filter backups" className="flex flex-wrap gap-1">{FILTERS.map(([value, label]) =>
          <button key={value} type="button" aria-pressed={filter === value} onClick={() => { setFilter(value); setPage(1); }}
            className={`mf-button ${filter === value ? "border-mf-secondary" : ""}`}>{label}</button>)}</div>
        <Input type="search" aria-label="Search by date or ID" placeholder="Date or ID" maxLength={64} className="w-40!" value={search} onChange={(event) => { setSearch(event.target.value); setPage(1); }} />
      </div>
    </div>
    <Problem>{error}</Problem>
    {!data ? !error && <p role="status" className="text-sm">Loading history…</p>
      : data.backups.length === 0 ? <p className="mf-muted text-sm">{filter || search ? "No backup matches." : "Backups appear here after the first one."}</p>
        : <TableScroll label="Backup history"><table>
          <thead><tr>{["Backup", "Date", "Size", "Duration", "Status"].map((name) => <th key={name} scope="col" className="text-xs!">{name}</th>)}<th scope="col" className="text-xs!">Actions</th></tr></thead>
          <tbody>{data.backups.map((backup) => <Row key={backup.id} backup={backup} onOpen={onOpen} />)}</tbody>
        </table></TableScroll>}
    {pages > 1 && <nav aria-label="Backup history pages" className="flex items-center gap-3 text-sm">
      <button type="button" className="mf-button" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</button>
      <span>Page {page} of {pages}</span>
      <button type="button" className="mf-button" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button>
    </nav>}
  </section>;
}

function Row({ backup, onOpen }: { backup: BackupRecord; onOpen: (id: string) => void }) {
  return <tr>
    <th scope="row" className={cell}>{backup.trigger === "SCHEDULED" ? "Scheduled" : "Manual"} <span className="mf-muted font-mono text-xs">{backup.id.slice(0, 8)}</span></th>
    <td className={cell}>{formatDate(backup.started_at ?? backup.requested_at)}</td>
    <td className={cell}>{backup.original_bytes === null ? "—" : formatBytes(backup.original_bytes)}</td>
    <td className={cell}>{backup.started_at && backup.finished_at ? formatDuration((Date.parse(backup.finished_at) - Date.parse(backup.started_at)) / 1000) : "—"}</td>
    <td className={cell}><StatusBadge backup={backup} /></td>
    <td className={cell}><div className="flex items-center gap-2">
      <button type="button" className="mf-button" aria-label={`View backup ${backup.id.slice(0, 8)}`} onClick={() => onOpen(backup.id)}>View</button>
      {backup.can_retry && <RetryButton id={backup.id} />}
    </div></td>
  </tr>;
}

export function StatusBadge({ backup }: { backup: BackupRecord }) {
  const priority = backup.state === "FAILED" ? "1" : backup.state === "COMPLETED" && !backup.expired_at ? "2" : undefined;
  return <span className="inline-flex gap-1.5"><span className="mf-badge" data-priority={priority}>{backup.expired_at ? "Deleted" : backup.state === "COMPLETED" ? "Verified" : STATE_LABELS[backup.state]}</span>
    {backup.protected && <span className="mf-badge">Protected</span>}</span>;
}
