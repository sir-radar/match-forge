import "server-only";

import { OWNER_SESSION_HEADER } from "@/lib/owner-session";
import { AdminRequestError, failureFromException, failureFromResponse, type AdminResult } from "@/lib/admin-errors";

export type { AdminResult };

// Server-side Admin reads. The Next server is the trusted browser origin for
// the private-local API, so pages fetch authorized data before rendering and
// no credential or API address reaches the browser.

// Read at request time; NEXT_PUBLIC_ values are inlined at build time.
export const API_BASE = process.env.MATCHFORGE_API_URL ?? process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8080";
export const ADMIN_ORIGIN = process.env.WEB_ORIGIN ?? "http://127.0.0.1:3000";

export async function adminRequest(path: string, init: { method?: "GET" | "POST"; body?: string; authorization?: string; ownerSession?: string; signal?: AbortSignal; timeoutMs?: number } = {}) {
  const deadline = AbortSignal.timeout(init.timeoutMs ?? 28_000);
  return fetch(`${API_BASE}${path}`, {
    method: init.method ?? "GET",
    cache: "no-store",
    signal: init.signal ? AbortSignal.any([init.signal, deadline]) : deadline,
    headers: {
      Accept: "application/json",
      Origin: ADMIN_ORIGIN,
      ...(init.body === undefined ? {} : { "Content-Type": "application/json" }),
      ...(init.authorization ? { Authorization: init.authorization } : {}),
      ...(init.ownerSession ? { [OWNER_SESSION_HEADER]: init.ownerSession } : {}),
    },
    body: init.body,
  });
}

// timeoutMs shortens the wait for a section whose island can load it itself.
export async function adminGet<T>(path: string, parse: (value: unknown) => T, timeoutMs?: number): Promise<AdminResult<T>> {
  try {
    const response = await adminRequest(path, { timeoutMs });
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) return { ok: false, error: failureFromResponse(response.status, body) };
    return { ok: true, data: parse(body), fetchedAt: new Date().toISOString() };
  } catch (error) {
    return { ok: false, error: failureFromException(error) };
  }
}

function unwrap<T>(result: AdminResult<T>): T {
  if (!result.ok) throw new AdminRequestError(result.error);
  return result.data;
}

export const APPROVAL_STATUS_URL = "https://localhost:8443/admin/approvals/status";

export type ApprovalStatusResult =
  | { kind: "ok"; body: unknown }
  | { kind: "locked" | "expired" | "rejected" | "verifier" | "unconfigured" | "untrusted" | "unavailable" };

const TLS_TRUST = /CERT|SELF_SIGNED|UNABLE_TO_(GET|VERIFY)|ERR_TLS/;

// Reads the protected approval status with the owner session and names the
// reason when it cannot. The session is only forwarded to the loopback
// approval origin, never followed through a redirect.
export async function adminApprovalStatus(ownerSession: string | undefined, expired = false): Promise<ApprovalStatusResult> {
  if (!ownerSession) return { kind: expired ? "expired" : "locked" };
  let response: Response;
  try {
    response = await fetch(APPROVAL_STATUS_URL, {
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(10_000),
      headers: { Accept: "application/json", [OWNER_SESSION_HEADER]: ownerSession },
    });
  } catch (error) {
    const code = String((error as { cause?: { code?: unknown } })?.cause?.code ?? "");
    if (code === "ECONNREFUSED") return { kind: "unconfigured" };
    return { kind: TLS_TRUST.test(code) ? "untrusted" : "unavailable" };
  }
  const body: unknown = await response.json().catch(() => null);
  const code = body && typeof body === "object" && "code" in body ? body.code : undefined;
  if (response.ok) return { kind: "ok", body };
  if (response.status === 403) return { kind: "rejected" };
  if (code === "session_verifier_unavailable") return { kind: "verifier" };
  return { kind: "unavailable" };
}
