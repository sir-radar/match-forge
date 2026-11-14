"use client";

import { useRouter } from "next/navigation";
import { useTransition } from "react";

// Re-renders the current URL on the server; no client-side refetch loop.
export function RetryButton({ label = "Retry" }: { label?: string }) {
  const router = useRouter();
  const [pending, start] = useTransition();
  return <button type="button" className="mf-button" disabled={pending} onClick={() => start(() => router.refresh())}>{pending ? "Checking…" : label}</button>;
}
