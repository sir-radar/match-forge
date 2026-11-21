"use client";

import { useEffect, useTransition } from "react";
import { useRouter } from "next/navigation";
import { ActionButton, useOwnerSession } from "@/components/external-sources/owner-actions";

// Shows Load approvals whenever the owner session is locked, including when it
// expires while the page is open, so it can be renewed without a reload.
export function ApprovalRefresh({ locked }: { locked: boolean }) {
  const router = useRouter();
  const { expiresAt } = useOwnerSession();
  const [refreshing, startTransition] = useTransition();
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") router.refresh();
    }, 30_000);
    return () => window.clearInterval(timer);
  }, [router]);
  if (locked || !expiresAt) return <ActionButton owner label="Load approvals" perform={async () => {
    router.refresh();
    return {};
  }} />;
  return <button type="button" className="secondary-button" disabled={refreshing}
    onClick={() => startTransition(() => router.refresh())}>
    {refreshing ? "Refreshing…" : "Refresh approval status"}
  </button>;
}
