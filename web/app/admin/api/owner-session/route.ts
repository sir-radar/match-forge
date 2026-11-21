import { NextResponse, type NextRequest } from "next/server";
import { ADMIN_ORIGIN, adminRequest } from "@/lib/admin-server";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";

// Exchanges the owner credential for a short-lived owner session. The
// credential is forwarded once and never stored; the signed session token is
// kept in an HttpOnly cookie that only Admin requests send back.

const headers = { "Cache-Control": "private, no-store" };

function sameOrigin(request: NextRequest) {
  const origin = request.headers.get("origin");
  return origin !== null && (origin === ADMIN_ORIGIN || origin === request.nextUrl.origin);
}

function reply(status: number, body: object) {
  return NextResponse.json(body, { status, headers });
}

export async function POST(request: NextRequest) {
  if (!sameOrigin(request)) return reply(403, { error: "Same-origin Admin requests only", code: "forbidden" });
  const input: unknown = await request.json().catch(() => null);
  const credential = input && typeof input === "object" && "credential" in input ? input.credential : null;
  if (typeof credential !== "string" || !credential || credential.length > 512) {
    return reply(400, { error: "Enter the owner credential", code: "invalid_request" });
  }
  let response: Response;
  try {
    response = await adminRequest("/v1/admin/owner-session", { method: "POST", body: "{}", authorization: `Bearer ${credential}`, signal: request.signal });
  } catch {
    return reply(502, { error: "The local API could not be reached. Check that it is running.", code: "network" });
  }
  const body: unknown = await response.json().catch(() => null);
  const token = body && typeof body === "object" && "token" in body && typeof body.token === "string" ? body.token : "";
  const expires = ownerSessionExpiry(token);
  if (response.status === 403) {
    return reply(403, { error: "The owner credential was not accepted. Check it and try again.", code: "owner_approval_required" });
  }
  const code = body && typeof body === "object" && "code" in body ? body.code : undefined;
  if (code === "owner_credential_unconfigured") {
    return reply(503, { error: "The owner credential is not configured on the API. Set it in the protected runtime environment and restart the API.", code });
  }
  if (!response.ok || !expires) {
    return reply(502, { error: "Owner actions could not be unlocked. The local API returned an unexpected response.", code: "unavailable" });
  }
  const result = reply(201, { expires_at: expires });
  result.cookies.set(OWNER_SESSION_COOKIE, token, {
    httpOnly: true, sameSite: "strict", path: "/admin", secure: request.nextUrl.protocol === "https:",
    expires: new Date(expires),
  });
  return result;
}

export async function DELETE(request: NextRequest) {
  if (!sameOrigin(request)) return reply(403, { error: "Same-origin Admin requests only", code: "forbidden" });
  const result = reply(200, { expires_at: null });
  result.cookies.set(OWNER_SESSION_COOKIE, "", { httpOnly: true, sameSite: "strict", path: "/admin", maxAge: 0 });
  return result;
}
