"use client";

import { useState } from "react";
import { ActionButton } from "@/components/external-sources/owner-actions";
import { postEdit, type OfficialEditPlan } from "@/lib/official-source-actions";
import { PlanReview } from "./source-editor";

// Restoring an earlier revision is itself a new revision: the API previews the
// diff first and the current revision guards against a concurrent change.
export function RestoreRevision({ publisher, scope, revision, target }: { publisher: string; scope: string; revision: number; target: number }) {
  const [plan, setPlan] = useState<OfficialEditPlan | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  async function preview() {
    setPending(true);
    setError("");
    try {
      setPlan((await postEdit(publisher, scope, { preview: true, revision, rollback_to: target })).plan ?? null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Preview failed");
    } finally {
      setPending(false);
    }
  }
  return <div className="grid gap-2">
    <div className="flex flex-wrap gap-2">
      <button type="button" className="mf-button w-fit" disabled={pending} aria-expanded={plan !== null} onClick={() => plan ? setPlan(null) : void preview()}>
        {plan ? "Hide restore preview" : `Preview restoring revision ${target}`}</button>
      {plan?.accepted && <ActionButton label={`Restore revision ${target}`} owner primary progressLabel={`Re-inspection · ${publisher}/${scope}`}
        confirm={`Restore revision ${target}? It is saved as revision ${plan.next_revision}; nothing is deleted.`}
        perform={() => postEdit(publisher, scope, { preview: false, revision, rollback_to: target })} />}
    </div>
    {error && <p role="alert" className="text-sm text-[var(--error)]">{error}</p>}
    {plan && <PlanReview plan={plan} blocking={plan.issues.filter((issue) => issue.severity === "BLOCKING")} warnings={plan.issues.filter((issue) => issue.severity === "WARNING")} />}
  </div>;
}
