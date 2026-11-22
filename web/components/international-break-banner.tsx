"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import type { InternationalBreakReminder } from "@/lib/international-break";

// One value: the last dismissed men's window. A later window shows again.
const STORAGE_KEY = "matchforge.international-break-reminder.dismissed";
const LISTED_COMPETITIONS = 4;
const MAX_TIMER_DELAY = 2_147_483_647;

function readDismissed(): string | null {
  try { return window.localStorage.getItem(STORAGE_KEY); } catch { return null; }
}
// The storage event keeps other open tabs in step.
function subscribe(changed: () => void) {
  window.addEventListener("storage", changed);
  return () => window.removeEventListener("storage", changed);
}

function returningLeagues({ competitions }: InternationalBreakReminder): string {
  const names = competitions.slice(0, LISTED_COMPETITIONS).map(({ name, country }) => `${name} (${country})`);
  const more = competitions.length - names.length;
  return more > 0 ? `${names.join(", ")} and ${more} more` : names.join(", ");
}

export function InternationalBreakBanner({ reminder }: { reminder: InternationalBreakReminder }) {
  // The server snapshot counts as dismissed, so a closed reminder never flashes on load.
  const dismissed = useSyncExternalStore(subscribe, readDismissed, () => reminder.windowId);
  const [closed, setClosed] = useState(false);
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    // A tab left open past Sunday midnight in the display timezone hides the reminder.
    // Browsers fire delays above 2^31-1 ms at once, so a far expiry is capped.
    const delay = Math.min(MAX_TIMER_DELAY, Math.max(0, Date.parse(reminder.expiresAt) - Date.now()));
    const timer = window.setTimeout(() => setExpired(Date.now() >= Date.parse(reminder.expiresAt)), delay);
    return () => window.clearTimeout(timer);
  }, [reminder.expiresAt]);
  if (closed || expired || dismissed === reminder.windowId) return null;
  const close = () => {
    try { window.localStorage.setItem(STORAGE_KEY, reminder.windowId); } catch { /* closes for this page view only */ }
    setClosed(true);
  };
  return <section aria-labelledby="international-break-reminder-title" className="m-4 mb-0 flex flex-wrap items-center gap-3 border-l-4 border-[var(--primary)] bg-[var(--container)] px-4 py-3 text-sm">
    <div className="min-w-0 flex-1">
      <h2 id="international-break-reminder-title" className="font-bold text-[var(--primary)]">International break reminder</h2>
      <p>Men&apos;s club football is returning after the international break. Consider prioritising Goals Markets (Over/Under, BTTS and Team Goals) when reviewing this weekend&apos;s men&apos;s fixtures. Check the published probabilities and data quality first.</p>
      <p className="text-[var(--muted)]">Men&apos;s leagues returning: {returningLeagues(reminder)}.</p>
    </div>
    <button type="button" onClick={close} aria-label="Dismiss international break reminder" className="min-h-11 min-w-11 cursor-pointer border border-[var(--outline)] px-3">Dismiss</button>
  </section>;
}
