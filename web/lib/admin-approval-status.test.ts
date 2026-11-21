import { afterEach, describe, expect, it, vi } from "vitest";
import { adminApprovalHandoff, adminApprovalStatus } from "@/lib/admin-server";

const token = "4102444800.abc." + "0".repeat(64);

function failWith(code: string) {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(Object.assign(new TypeError("fetch failed"), { cause: { code } })));
}

function respond(status: number, body: object) {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status })));
}

afterEach(() => vi.unstubAllGlobals());

describe("adminApprovalStatus", () => {
  it("does not contact the service without a session and says whether one expired", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    expect(await adminApprovalStatus(undefined)).toEqual({ kind: "locked" });
    expect(await adminApprovalStatus(undefined, true)).toEqual({ kind: "expired" });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("forwards the session only to the protected HTTPS origin without redirects", async () => {
    respond(200, { reviews: [], shadow: false });
    expect(await adminApprovalStatus(token)).toEqual({ kind: "ok", body: { reviews: [], shadow: false } });
    const [url, init] = vi.mocked(fetch).mock.calls[0];
    expect(url).toBe("https://localhost:8443/admin/approvals/status");
    expect(init).toMatchObject({ redirect: "error", cache: "no-store", headers: { "X-MatchForge-Owner-Session": token } });
  });

  it.each([
    [403, { code: "owner_session_invalid" }, "rejected"],
    [503, { code: "session_verifier_unavailable" }, "verifier"],
    [503, { error: "down" }, "unavailable"],
  ])("maps HTTP %i to %s", async (status, body, kind) => {
    respond(status, body);
    expect(await adminApprovalStatus(token)).toEqual({ kind });
  });

  it("names a GitHub outage instead of a generic unavailable state", async () => {
    respond(503, { code: "github_unavailable", error: "GitHub could not be reached (connection timed out or failed)." });
    expect(await adminApprovalStatus(token)).toEqual({
      kind: "github", detail: "GitHub could not be reached (connection timed out or failed).",
    });
  });

  it.each([
    ["ECONNREFUSED", "unconfigured"],
    ["UNABLE_TO_VERIFY_LEAF_SIGNATURE", "untrusted"],
    ["DEPTH_ZERO_SELF_SIGNED_CERT", "untrusted"],
    ["ERR_TLS_CERT_ALTNAME_INVALID", "untrusted"],
    ["ETIMEDOUT", "unavailable"],
  ])("maps %s to %s", async (code, kind) => {
    failWith(code);
    expect(await adminApprovalStatus(token)).toEqual({ kind });
  });
});

describe("adminApprovalHandoff", () => {
  const code = "ab".repeat(32);

  it("needs an unlocked session and never contacts the service without one", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    expect(await adminApprovalHandoff(undefined)).toEqual({ kind: "locked" });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("sends the session server to server and puts only a one-time code in the URL", async () => {
    respond(200, { code, expires_in: 60 });
    expect(await adminApprovalHandoff(token, 427)).toEqual({
      kind: "ok", location: `https://localhost:8443/admin/approvals/session?code=${code}&pr=427`,
    });
    const [url, init] = vi.mocked(fetch).mock.calls[0];
    expect(url).toBe("https://localhost:8443/admin/approvals/handoff");
    expect(init).toMatchObject({ method: "POST", redirect: "error", headers: { "X-MatchForge-Owner-Session": token } });
    expect(String(url)).not.toContain(token);
  });

  it.each([
    [403, { code: "owner_session_invalid" }, "rejected"],
    [503, { code: "session_verifier_unavailable" }, "verifier"],
    [200, { code: "not-a-code" }, "unavailable"],
  ])("maps HTTP %i to %s", async (status, body, kind) => {
    respond(status, body);
    expect(await adminApprovalHandoff(token)).toEqual({ kind });
  });

  it("explains a stopped or untrusted approval service", async () => {
    failWith("ECONNREFUSED");
    expect(await adminApprovalHandoff(token)).toEqual({ kind: "unconfigured" });
    failWith("DEPTH_ZERO_SELF_SIGNED_CERT");
    expect(await adminApprovalHandoff(token)).toEqual({ kind: "untrusted" });
  });
});
