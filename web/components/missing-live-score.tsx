import type { Fixture } from "@/lib/contracts";

export function MissingLiveScore({ fixture, status = fixture.status, fallback = null }: {
  fixture: Fixture;
  status?: Fixture["status"];
  fallback?: string | null;
}) {
  const inPlay = fixture.lifecycle_state === "LIVE" && (status === "LIVE" || status === "HALF_TIME");
  const paused = fixture.lifecycle_state === "AWAITING_RESULT"
    && (status === "SUSPENDED" || status === "INTERRUPTED")
    && fixture.score_availability !== undefined;
  if (!inPlay && !paused) return fallback;
  if (fixture.score_availability === "IDENTITY_REVIEW_REQUIRED") return "Score held for identity review";

  return <>
    <abbr aria-hidden="true" title="Final result only">FRO</abbr>
    <span className="sr-only">Final result only</span>
  </>;
}
