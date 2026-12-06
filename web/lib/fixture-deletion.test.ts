import { describe, expect, it } from "vitest";
import { confirmationRequest, parseDeletionManifests } from "@/lib/fixture-deletion";

describe("fixture deletion manifests", () => {
  it("parses a manifest and confirms exactly what the owner was shown", () => {
    const sha = "a".repeat(64);
    const [manifest] = parseDeletionManifests({ items: [{
      manifest_sha256: sha, status: "AWAITING_OWNER", backup_id: "fixture-deletion/x/y", confirmed: false,
      prepared_at: "2026-12-06T18:00:00Z", execution: null,
      summary: { fixtures: 2, tables: { "delete:matches.id": 2 }, retained_records: 1, retained_reasons: { "PUBLISHED_FORECAST:product_forecasts.fixture_id": 1 } },
      rehearsal: { counts_match_manifest: true, rolled_back: true, duration_ms: 1200 },
    }] });
    expect(manifest.fixtures).toBe(2);
    expect(confirmationRequest(manifest)).toEqual({
      subject_kind: "DELETION_MANIFEST", subject: { manifest_sha256: sha },
      shown: { tables: { "delete:matches.id": 2 }, fixtures: 2, backup_id: "fixture-deletion/x/y", rehearsal: { counts_match_manifest: true, rolled_back: true, duration_ms: 1200 } },
    });
    expect(() => parseDeletionManifests({ items: [{ manifest_sha256: "short", status: "AWAITING_OWNER" }] })).toThrow();
    const [failed] = parseDeletionManifests({ items: [{ manifest_sha256: sha, status: "FAILED", execution: { error: "batch verification failed" } }] });
    expect(failed).toMatchObject({ status: "FAILED", error: "batch verification failed", deleted: null });
    expect(parseDeletionManifests({ items: [{ manifest_sha256: sha, status: "READY" }] })[0].status).toBe("READY");
  });
});
