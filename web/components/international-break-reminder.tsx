import { api } from "@/lib/api";
import { InternationalBreakBanner } from "@/components/international-break-banner";

// Rendered inside Suspense on the Matches page, so the check never delays fixtures.
// The API answers from a cache and reads nothing outside a return weekend; any
// failure shows no reminder rather than an unsupported one.
export async function InternationalBreakReminder() {
  const reminder = await api.internationalBreak(AbortSignal.timeout(5_000)).catch(() => null);
  return reminder ? <InternationalBreakBanner reminder={reminder} /> : null;
}
