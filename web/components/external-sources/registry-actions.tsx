"use client";

import Link from "next/link";
import { useState } from "react";
import type { SourceAction } from "@/lib/external-source-actions";
import { ActionButton, postFailedSourceRetry, postSourceAction } from "./owner-actions";

// The actions valid for one source, shown in its row. Actions that need a
// review of evidence open the source manager; the rest run in one click.
export function SourceRowActions({ code, name, day, primary, secondary, version }: {
  code: string; name: string; day: string; primary: SourceAction | null; secondary: SourceAction[]; version: number | null;
}) {
  const manage = `?${new URLSearchParams({ date: day, manage: code })}#manage-source`;
  return <div className="flex flex-wrap items-center gap-2">
    {primary && <RowAction action={primary} code={code} name={name} day={day} version={version} manage={manage} primary />}
    {secondary.map((action) => <RowAction key={action.kind} action={action} code={code} name={name} day={day} version={version} manage={manage} />)}
    <Link className="inline-flex min-h-11 items-center underline" href={manage}>Manage<span className="sr-only"> {name}</span></Link>
  </div>;
}

function RowAction({ action, code, name, day, version, manage, primary }: {
  action: SourceAction; code: string; name: string; day: string; version: number | null; manage: string; primary?: boolean;
}) {
  const run = (body: object) => () => postSourceAction(code, { version, ...body });
  switch (action.kind) {
    case "pause": case "resume":
      return <ActionButton primary={primary} label={action.label} owner perform={run({ action: action.kind })} pendingLabel={action.kind === "pause" ? "Pausing…" : "Resuming…"} />;
    case "retry":
      return <ActionButton primary={primary} label={action.label} owner perform={run({ action: "collect", date: day })} pendingLabel="Starting…" progressLabel="Collection" />;
    case "complete_setup": case "fix_mapping":
      return <ActionButton primary={primary} label={action.label} owner={false} perform={run({ action: "repair", date: day })} pendingLabel="Checking…" progressLabel="Checking website" />;
    case "remove_draft":
      return <ActionButton label={action.label} owner confirm={`Remove the unused draft ${name}? This cannot be undone.`} perform={run({ action: "remove_draft", confirmed: true })} />;
    default:
      return <Link className={primary ? "mf-button mf-button-primary" : "mf-button"} href={manage}>{action.label}<span className="sr-only"> for {name}</span></Link>;
  }
}

// The direct next step beside a collection attempt. A retry reuses the
// attempt's source and prediction day; the API checks the cooldown, current
// state and whether a job is already running before it starts work.
export function AttemptAction({ action, code, day, name }: { action: SourceAction; code: string; day: string; name: string }) {
  const manage = `?${new URLSearchParams({ date: day, manage: code })}#manage-source`;
  switch (action.kind) {
    case "retry":
      return <ActionButton label="Retry" owner perform={() => postSourceAction(code, { action: "collect", date: day })} pendingLabel="Starting…" progressLabel="Retry" />;
    case "resume":
      return <ActionButton label="Resume" owner perform={() => postSourceAction(code, { action: "resume" })} pendingLabel="Resuming…" />;
    case "fix_mapping":
      return <ActionButton label="Fix Mapping" owner={false} perform={() => postSourceAction(code, { action: "repair", date: day })} pendingLabel="Checking…" progressLabel="Checking website" />;
    default:
      return <Link className="mf-button" href={manage}>{action.label}<span className="sr-only"> for {name}</span></Link>;
  }
}

export function RetryFailedSources({ day }: { day: string }) {
  const [message, setMessage] = useState("");
  return <>
    <ActionButton label="Retry failed sources" owner pendingLabel="Starting…"
      perform={async () => {
        setMessage("");
        const result = await postFailedSourceRetry(day);
        const count = result.runs?.length ?? 0;
        setMessage(`Started ${count} source ${count === 1 ? "retry" : "retries"}.`);
        return result;
      }} />
    <p role="status">{message}</p>
  </>;
}
