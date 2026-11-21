"use client";

import { useState } from "react";
import { ActionButton } from "@/components/external-sources/owner-actions";
import { Input } from "@/components/ui/input";
import { postOfficial } from "@/lib/official-source-actions";
import type { OfficialSettings } from "@/lib/official-sources";

// Discovery nominates candidates only; it never admits or trusts a publisher.
export function DiscoveryControls({ settings, catalogPending }: { settings: OfficialSettings; catalogPending: boolean }) {
  const [enabled, setEnabled] = useState(settings.discovery_enabled);
  const [hours, setHours] = useState(String(settings.discovery_interval_hours));
  const [limit, setLimit] = useState(String(settings.discovery_max_candidates));
  const valid = /^\d+$/.test(hours) && Number(hours) >= 1 && Number(hours) <= 2160 && /^\d+$/.test(limit) && Number(limit) >= 1 && Number(limit) <= 200;
  return <div className="grid gap-3">
    <div className="flex flex-wrap gap-2">
      <ActionButton label="Discover new sources" owner primary progressLabel="Official source discovery"
        perform={() => postOfficial("discovery", { action: "run" })} />
      {catalogPending && <ActionButton label="Load seed catalog" owner={false} progressLabel="Official catalog update"
        perform={() => postOfficial("discovery", { action: "reconcile" })} />}
    </div>
    <fieldset className="flex flex-wrap items-end gap-3 border p-3">
      <legend>Recurring discovery</legend>
      <label className="flex items-center gap-2"><input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />Run automatically</label>
      <label className="grid gap-1 text-sm">Every (hours)<Input inputMode="numeric" className="w-24" value={hours} onChange={(event) => setHours(event.target.value)} /></label>
      <label className="grid gap-1 text-sm">Candidates per run<Input inputMode="numeric" className="w-24" value={limit} onChange={(event) => setLimit(event.target.value)} /></label>
      <ActionButton label="Save discovery schedule" owner disabled={!valid}
        perform={() => postOfficial("discovery", { action: "configure", enabled, interval_hours: Number(hours), max_candidates: Number(limit) })} />
    </fieldset>
  </div>;
}
