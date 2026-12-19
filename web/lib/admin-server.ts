import "server-only";

import { OWNER_SESSION_HEADER } from "@/lib/owner-session";
import { failureFromException, failureFromResponse, type AdminResult } from "@/lib/admin-errors";

// Server-side Admin reads. The Next server is the trusted browser origin for
// the private-local API, so pages fetch authorized data before rendering and
// no credential or API address reaches the browser.

// Read at request time; NEXT_PUBLIC_ values are inlined at build time.
export const API_BASE = process.env.MATCHFORGE_API_URL ?? process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8080";
export const ADMIN_ORIGIN = process.env.WEB_ORIGIN ?? "http://127.0.0.1:3000";

export async function adminRequest(path: string, init: { method?: "GET" | "POST"; body?: string; authorization?: string; ownerSession?: string; signal?: AbortSignal; timeoutMs?: number | null } = {}) {
  if (!path.startsWith("/") || path.startsWith("//")) {
    throw new Error("Admin API path must be a single-slash relative path");
  }
  const deadline = init.timeoutMs === null ? undefined : AbortSignal.timeout(init.timeoutMs ?? 28_000);
  const signal = init.signal && deadline
    ? AbortSignal.any([init.signal, deadline])
    : init.signal ?? deadline;
  return fetch(`${API_BASE}${path}`, {
    method: init.method ?? "GET",
    cache: "no-store",
    ...(signal ? { signal } : {}),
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

// timeoutMs shortens a normal request; null disables that deadline but still
// observes the caller's signal (for variable-duration work such as backup checks).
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
