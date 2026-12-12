import { afterEach, expect, it, vi } from "vitest";
import { backupApi, BackupRequestError, backupReminder, eventLabel, jobStatusLabel, parseBackupJob, parseBackupView, scheduleLabel } from "@/lib/backup";
import fixture from "@/test-fixtures/backup-status.json";

afterEach(() => vi.unstubAllGlobals());

const view = (part: object = {}) => parseBackupView({ ...fixture, ...part });

it("never accepts 100% before the backup is completed", () => {
  expect(() => parseBackupJob({ ...fixture.active, overall_progress: 1 })).toThrow();
  expect(() => parseBackupJob({ ...fixture.active, state: "COMPLETED", overall_progress: 0.9 })).toThrow();
  expect(parseBackupJob({ ...fixture.active, state: "COMPLETED", overall_progress: 1 }).state).toBe("COMPLETED");
});

it("rejects a healthy state that hides a problem", () => {
  expect(() => view({ reasons: ["The last backup failed."] })).toThrow();
});

it("names a running backup after its work", () => {
  const job = parseBackupJob(fixture.active);
  expect(jobStatusLabel(job)).toBe("Uploading");
  expect(jobStatusLabel({ ...job, stage: "RESTORING" })).toBe("Verifying");
  expect(jobStatusLabel({ ...job, state: "PAUSED" })).toBe("Paused");
  expect(eventLabel({ id: 1, recorded_at: "", kind: "STAGE_FINISHED", stage: "UPLOADING", actor: "", detail: {} })).toBe("Finished: encrypting and storing");
  expect(scheduleLabel(view().schedule)).toMatch(/02:30/);
});

it("sends exactly the reviewed scope and repeats the API's refusal", async () => {
  const send = vi.fn(async () => Response.json({ error: "connect the backup drive" }, { status: 409 }));
  vi.stubGlobal("fetch", send);
  const reviewed = { state: "READY", message: "", scope: "RECOVERABLE_ONLY" as const, known_unavailable_dependencies: 2, unavailable_sha256: "a".repeat(64), governed_sha256: "b".repeat(64), excluded_dependencies: null, referenced_files: 1, referenced_bytes: 1, capture_bytes: 1, working_bytes: 1 };
  await expect(backupApi.start("request", reviewed)).rejects.toThrow("Connect the backup drive");
  const [path, init] = send.mock.calls[0] as unknown as [string, RequestInit];
  expect(path).toBe("/admin/api/backup");
  expect(JSON.parse(init.body as string)).toEqual({ request_id: "request", confirmed: true, scope: "RECOVERABLE_ONLY", unavailable_sha256: "a".repeat(64) });
});

it("marks a missing owner approval", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ error: "owner approval is required" }, { status: 403 })));
  const refused = await backupApi.saveRetention(fixture.retention).catch((cause: unknown) => cause);
  expect(refused).toBeInstanceOf(BackupRequestError);
  expect((refused as BackupRequestError).ownerLocked).toBe(true);
});

it("reminds daily while overdue, and a day ahead when the drive is away", () => {
  const away = { ...fixture.destination, check: { ...fixture.destination.check, state: "DISCONNECTED" } };
  const ahead = view({ active: null, destination: away });
  expect(backupReminder(ahead, new Date("2026-12-12T01:29:59Z"))).toBeNull();
  expect(backupReminder(ahead, new Date("2026-12-12T01:30:00Z"))?.message).toMatch(/scheduled for .* Connect the backup drive/);
  expect(backupReminder(view({ active: null }), new Date("2026-12-12T20:00:00Z"))).toBeNull();
  const overdue = view({ active: null, reminder_due: true });
  expect(backupReminder(overdue, new Date("2026-12-20T08:00:00Z"))?.dismissKey).toBe("2026-12-10T01:52:02Z|2026-12-20");
  expect(backupReminder(view({ reminder_due: true }), new Date("2026-12-20T08:00:00Z"))).toBeNull();
});
