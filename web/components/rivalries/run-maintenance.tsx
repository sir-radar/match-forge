"use client";

import Link from "next/link";
import { useState } from "react";

/** Starts RIVALRY_MAINTENANCE through the existing sync runner; progress shows in Data Sync. */
export function RunRivalryMaintenance() {
  const [state, setState] = useState<{ busy: boolean; text: string; error: boolean }>({ busy: false, text: "", error: false });
  async function start() {
    setState({ busy: true, text: "", error: false });
    try {
      const response = await fetch("/admin/api/sync/rivalry-maintenance", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof payload.error === "string" ? payload.error : "Maintenance did not start");
      setState({ busy: false, text: "Maintenance queued.", error: false });
    } catch (cause) {
      setState({ busy: false, text: cause instanceof Error ? cause.message : "Maintenance did not start", error: true });
    }
  }
  return <div className="flex flex-wrap items-center gap-3">
    <button type="button" className="mf-button" disabled={state.busy} onClick={() => void start()}>Import registry and refresh bindings</button>
    {state.text && <span role={state.error ? "alert" : "status"}>{state.text} {!state.error && <Link prefetch={false} className="underline" href="/admin/data-sync">View in Data Sync</Link>}</span>}
  </div>;
}
