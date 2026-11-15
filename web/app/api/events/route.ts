import { NextResponse, type NextRequest } from "next/server";
import { ADMIN_ORIGIN, API_BASE } from "@/lib/admin-server";

// Same-origin bridge for the tab's committed-event stream. The browser never
// reaches the API directly and never holds a credential: the Next server
// forwards with the trusted Admin origin, and only for same-origin requests.
// Admin scopes go to the Admin stream, which applies the local Admin policy.

export const dynamic = "force-dynamic";

const SCOPES = /^(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync)(,(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync)){0,7}$/;
const CHECKPOINT = /^v1(;(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync)=[0-9]{1,18})*$/;

function denied(status: number, error: string) {
  return NextResponse.json({ error, retryable: false }, { status, headers: { "Cache-Control": "private, no-store" } });
}

function sameOrigin(request: NextRequest) {
  const origin = request.headers.get("origin");
  if (origin !== null) return origin === ADMIN_ORIGIN || origin === request.nextUrl.origin;
  return request.headers.get("sec-fetch-site") === "same-origin";
}

export async function GET(request: NextRequest) {
  if (!sameOrigin(request)) return denied(403, "Same-origin live update requests only");
  const scopes = request.nextUrl.searchParams.get("scopes") ?? "";
  const checkpoint = request.headers.get("last-event-id") || request.nextUrl.searchParams.get("checkpoint") || "";
  if (!SCOPES.test(scopes) || checkpoint.length > 512 || (checkpoint && !CHECKPOINT.test(checkpoint))) {
    return denied(400, "Invalid live update scopes or checkpoint");
  }
  const path = scopes.split(",").includes("admin:sync") ? "/v1/admin/events" : "/v1/events";
  const query = new URLSearchParams({ scopes, ...(checkpoint ? { checkpoint } : {}) });
  let upstream: Response;
  try {
    upstream = await fetch(`${API_BASE}${path}?${query}`, {
      cache: "no-store",
      signal: request.signal,
      headers: { Accept: "text/event-stream", Origin: ADMIN_ORIGIN },
    });
  } catch {
    return denied(502, "The local API could not be reached");
  }
  if (!upstream.ok || !upstream.body) {
    const retryAfter = upstream.headers.get("retry-after");
    return new NextResponse(await upstream.text(), { status: upstream.status, headers: {
      "Content-Type": "application/json", "Cache-Control": "private, no-store", ...(retryAfter ? { "Retry-After": retryAfter } : {}),
    } });
  }
  return new Response(upstream.body, { headers: {
    "Content-Type": "text/event-stream", "Cache-Control": "private, no-store, no-transform",
    "X-Accel-Buffering": "no", Connection: "keep-alive",
  } });
}
