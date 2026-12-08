"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { OwnerUnlock } from "@/components/fixture-duplicates";
import { confirmDeletionManifest, DeletionConfirmationError, loadDeletionManifests, type DeletionManifest } from "@/lib/fixture-deletion";

// Governed deletion (#883): the owner sees the exact manifest (rows per table, its
// manifest_sha256, backup and rolled-back rehearsal) and confirms it once. Deletion runs
// only after this confirmation, and only for fixtures whose plan is still unchanged.
export function DeletionManifests() {
  const [items, setItems] = useState<DeletionManifest[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [needsOwner, setNeedsOwner] = useState(false);
  const [busy, setBusy] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const load = useCallback(() => {
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    loadDeletionManifests(next.signal).then(
      (loaded) => {
        if (!next.signal.aborted) { setItems(loaded); setError(null); }
      },
      (failure: unknown) => {
        if (!next.signal.aborted) setError(failure instanceof Error ? failure.message : "Deletion manifests could not be loaded.");
      },
    );
    return () => next.abort();
  }, []);
  useEffect(() => {
    load();
    return () => controller.current?.abort();
  }, [load]);
  if (!items?.length) {
    return error ? <p role="alert">{error} <button type="button" className="mf-button ml-2" onClick={() => { setError(null); load(); }}>Retry</button></p> : null;
  }
  const confirm = async (manifest: DeletionManifest) => {
    setBusy(true); setError(null);
    try {
      await confirmDeletionManifest(manifest);
      load();
    } catch (failure) {
      if (failure instanceof DeletionConfirmationError && failure.code === "owner_session_required") setNeedsOwner(true);
      setError(failure instanceof Error ? failure.message : "The confirmation was not recorded.");
    } finally {
      setBusy(false);
    }
  };
  return <section aria-labelledby="deletion-manifests" className="space-y-3">
    <h2 id="deletion-manifests">Duplicate deletion manifests</h2>
    {items.map((manifest) => <article key={manifest.manifest_sha256} className="space-y-1 text-sm">
      <p><strong>{manifest.fixtures.toLocaleString()} hidden duplicates</strong> · {manifest.status.replaceAll("_", " ").toLowerCase()}
        {manifest.deleted !== null && ` · ${manifest.deleted.toLocaleString()} deleted`}
        {manifest.status === "AWAITING_OWNER" && (manifest.confirmed ? " · confirmed, deletion runs next" : "")}
        {manifest.status === "READY" && " · runs automatically under your standing authorization"}</p>
      {manifest.error && <p role="alert">Stopped and needs you: <code>{manifest.error}</code></p>}
      <p>Manifest <code>{manifest.manifest_sha256}</code></p>
      <p>Backup <code>{manifest.backup_id}</code> · rehearsal {manifest.rehearsal.counts_match_manifest && manifest.rehearsal.rolled_back ? "matched the manifest and was rolled back" : "did not match"} ({(manifest.rehearsal.duration_ms / 1000).toFixed(1)} s)</p>
      <table><thead><tr><th scope="col">Rows</th><th scope="col">Count</th></tr></thead>
        <tbody>{Object.entries(manifest.tables).map(([table, count]) => <tr key={table}><td>{table.replace(":", " ")}</td><td>{count.toLocaleString()}</td></tr>)}</tbody></table>
      <details><summary>{manifest.retained_records.toLocaleString()} duplicates kept, with reasons</summary>
        <ul>{Object.entries(manifest.retained_reasons).map(([reason, count]) => <li key={reason}><code>{reason}</code>: {count.toLocaleString()}</li>)}</ul></details>
      {manifest.status === "AWAITING_OWNER" && !manifest.confirmed && <button type="button" disabled={busy || !manifest.rehearsal.counts_match_manifest} onClick={() => void confirm(manifest)}>
        Confirm permanent deletion of these rows</button>}
    </article>)}
    {needsOwner && <OwnerUnlock label="Unlock owner actions" onUnlocked={() => { setNeedsOwner(false); setError(null); }} />}
    {error && <p role="alert">{error}</p>}
  </section>;
}
