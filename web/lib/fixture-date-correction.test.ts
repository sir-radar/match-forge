import { afterEach, describe, expect, it, vi } from "vitest";
import { duplicateResolution, startDuplicateResolution } from "@/lib/duplicate-resolution";
import { fixtureDateCorrection, startFixtureDateCorrection } from "@/lib/fixture-date-correction";

describe("admin same-origin request mechanics", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends same-origin POST/GET requests with JSON headers and parses valid responses", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ run_id: "fdc-1", status: "QUEUED", date: "2026-12-16", timezone: "Africa/Lagos", reused: false }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ run_id: "dr-1", status: "SUCCEEDED", date: "2026-12-16", timezone: "Africa/Lagos", reused: true }),
          { status: 200 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const fdc = await startFixtureDateCorrection("2026-12-16");
    expect(fdc.run_id).toBe("fdc-1");
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/admin/api/fixture-date-correction",
      expect.objectContaining({
        cache: "no-store",
        method: "POST",
        headers: { "Content-Type": "application/json" },
      }),
    );

    const dr = await duplicateResolution("dr-1");
    expect(dr.run_id).toBe("dr-1");
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/admin/api/duplicate-resolution/dr-1",
      expect.objectContaining({
        cache: "no-store",
        headers: { "Content-Type": "application/json" },
      }),
    );
  });

  it("preserves domain error messages and codes on HTTP failures and malformed JSON", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ error: "Busy", code: "LOCKED" }), { status: 409 }))
      .mockResolvedValueOnce(new Response("not-json", { status: 502 }))
      .mockResolvedValueOnce(new Response("not-json", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fixtureDateCorrection("fdc-1")).rejects.toMatchObject({ message: "Busy", code: "LOCKED" });
    await expect(startDuplicateResolution("2026-12-16")).rejects.toMatchObject({
      message: "Duplicate resolution failed. Try again.",
    });
    await expect(fixtureDateCorrection("fdc-2")).rejects.toThrow("invalid fixture date correction");
  });

  it("maps network failures to the domain error with code 'network'", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    await expect(startFixtureDateCorrection("2026-12-16")).rejects.toMatchObject({
      message: "The local API could not be reached. Check that it is running.",
      code: "network",
    });
    await expect(startDuplicateResolution("2026-12-16")).rejects.toMatchObject({
      message: "The local API could not be reached. Check that it is running.",
      code: "network",
    });
  });
});
