import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { BackupCenter } from "@/components/backup/backup-center";
import { OwnerSessionProvider } from "@/components/external-sources/owner-actions";
import { parseBackupView } from "@/lib/backup";
import fixture from "@/test-fixtures/backup-status.json";
import { FakeEventSource } from "@/test-utils/fake-event-source";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

const calls: { path: string; body: unknown }[] = [];
const requests: { path: string; signal: AbortSignal | null | undefined }[] = [];
let answers: Record<string, () => Response>;
const idle = { ...fixture, active: null };
const detail = { ...fixture.latest, job: null, attempts: [], events: [], destination: fixture.destination.configured, verification: null, retention_reason: "LAST_VERIFIED" };

beforeEach(() => {
  calls.length = 0;
  requests.length = 0;
  FakeEventSource.instances = [];
  answers = {
    "/admin/api/backup/jobs": () => Response.json({ backups: [fixture.latest], total: 1, page: 1, page_size: 20 }),
    [`/admin/api/backup/jobs/${fixture.latest.id}`]: () => Response.json(detail),
  };
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.split("?")[0]!;
    requests.push({ path, signal: init?.signal });
    if (init?.method === "POST") calls.push({ path, body: JSON.parse(init.body as string) });
    return answers[path]?.() ?? Response.json({ error: "unexpected request" }, { status: 500 });
  }));
  // jsdom has no modal dialogs.
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event("close")); };
});
afterEach(() => vi.unstubAllGlobals());

const show = (view: object | null) => render(<OwnerSessionProvider initialExpiry={null}>
  <BackupCenter initial={view && parseBackupView(view)} initialError={view ? null : "The API is not running."} />
</OwnerSessionProvider>);
const emit = (name: string, data: unknown) => act(() => FakeEventSource.latest().emit(name, data));
const bar = () => screen.getByRole("progressbar", { name: "Backup progress" });

it("shows measured progress, ignores older updates and other jobs, and stops at 99%", async () => {
  show(fixture);
  expect(bar()).toHaveAttribute("aria-valuenow", "42");
  expect(screen.getByText("25 GB of 71.4 GB")).toBeVisible();
  emit("progress", { ...fixture.active, sequence: 413, overall_progress: 0.5 });
  emit("progress", { ...fixture.active, sequence: 400, overall_progress: 0.1 });
  emit("progress", { ...fixture.active, id: "10000000-0000-4000-8000-000000000009", sequence: 900, overall_progress: 0.9 });
  expect(bar()).toHaveAttribute("aria-valuenow", "50");
  emit("progress", { ...fixture.active, sequence: 414, overall_progress: 0.9999 });
  expect(bar()).toHaveAttribute("aria-valuenow", "99");
  emit("view", idle);
  expect(await screen.findByText("The last backup completed")).toBeVisible();
  expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
});

it("says when the connection or the worker is silent", () => {
  show(fixture);
  act(() => FakeEventSource.latest().emit("error", {}));
  expect(screen.getByText(/last known state/)).toBeVisible();
  emit("view", { ...fixture, active: { ...fixture.active, stale: true } });
  expect(screen.getByText("No update from the worker")).toBeVisible();
});

it("explains a pause before sending it and waits for the API to confirm", async () => {
  answers[`/admin/api/backup/jobs/${fixture.active.id}/pause`] = () => Response.json({ ...detail, id: fixture.active.id });
  show(fixture);
  await userEvent.click(screen.getByRole("button", { name: "Pause" }));
  expect(calls).toEqual([]);
  const dialog = screen.getByRole("dialog", { name: "Pause this backup?" });
  expect(dialog).toHaveTextContent("Up to about 80 MB");
  await userEvent.click(within(dialog).getByRole("button", { name: "Pause backup" }));
  expect(calls).toEqual([{ path: `/admin/api/backup/jobs/${fixture.active.id}/pause`, body: {} }]);
  expect(screen.getByRole("status")).toHaveTextContent("Uploading");
  emit("view", { ...fixture, active: { ...fixture.active, state: "PAUSED", paused_at: fixture.generated_at, can_pause: false, can_resume: true } });
  expect(screen.getByRole("button", { name: "Resume" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
});

it("keeps the cancel dialog open with the API's reason when it is refused", async () => {
  answers[`/admin/api/backup/jobs/${fixture.active.id}/cancel`] = () => Response.json({ error: "this backup has already finished" }, { status: 409 });
  show(fixture);
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await userEvent.click(screen.getByRole("button", { name: "Cancel backup" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This backup has already finished");
});

it("blocks a start that the preflight refuses and shows detected drives", async () => {
  answers["/admin/api/backup/preview"] = () => Response.json({
    state: "DISCONNECTED",
    message: "Connect the enrolled external drive and retry.",
    destination: { kind: "DRIVE", mount_path: "/Volumes/MatchForge Backup", repository_path: "/Volumes/MatchForge Backup/MatchForgeBackup" },
    detected_drives: [{ volume_name: "Other SSD", mount_point: "/Volumes/Other SSD", volume_uuid: "other-1", filesystem: "apfs", filesystem_encrypted: false, free_bytes: 500000000, capacity_bytes: 1000000000, enrolled: false }],
  });
  show(idle);
  await userEvent.click(screen.getByRole("button", { name: "Back up now" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Connect the enrolled external drive");
  expect(requests.find((request) => request.path === "/admin/api/backup/preview")?.signal).toBeUndefined();
  const dialog = screen.getByRole("dialog", { name: "Back up now" });
  expect(within(dialog).getByText("/Volumes/MatchForge Backup/MatchForgeBackup")).toBeVisible();
  expect(within(dialog).getByText(/Other SSD/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Start backup" })).toBeDisabled();
});

it("shows destination volume name and repository path on active and completed backups", () => {
  show(fixture);
  expect(screen.getAllByText(/External drive · MatchForge Backup/).length).toBeGreaterThan(0);
  expect(screen.getAllByText("/Volumes/MatchForge Backup/MatchForgeBackup").length).toBeGreaterThan(0);
  expect(screen.getByRole("list", { name: "Backup stages" })).toBeVisible();
  emit("view", idle);
  expect(screen.getByText(/Stored on External drive · MatchForge Backup/)).toBeVisible();
});

it("shows Queued rather than Preparing when a job is queued", () => {
  show({ ...fixture, active: { ...fixture.active, state: "QUEUED", stage: "PREPARING", overall_progress: 0 } });
  expect(screen.getAllByRole("status")[0]).toHaveTextContent("Queued");
});

it("explains a failure and offers a retry", async () => {
  const failed = { ...fixture.latest, state: "FAILED", error_code: "DISCONNECTED", error_message: "The drive was disconnected.", can_retry: true };
  answers[`/admin/api/backup/jobs/${failed.id}/retry`] = () => Response.json(detail);
  show({ ...idle, health: "FAILED", reasons: ["The last backup failed."], last_finished: failed });
  expect(screen.getByText(/The drive was disconnected. Connect the backup drive, then retry./)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(calls[0]?.path).toBe(`/admin/api/backup/jobs/${failed.id}/retry`);
});

it("lets an external-drive connection test finish and names the failed action", async () => {
  show(idle);
  await userEvent.click(screen.getByRole("button", { name: "Settings" }));
  const requests: { path: string; signal: AbortSignal | null | undefined }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    requests.push({ path: url.split("?")[0]!, signal: init?.signal });
    throw new TypeError("Failed to fetch");
  }));
  await userEvent.click(screen.getByRole("button", { name: "Test connection" }));
  expect(await screen.findByText(/test the external-drive connection/i)).toBeVisible();
  expect(requests.find((request) => request.path === "/admin/api/backup/destination/check")?.signal).toBeUndefined();
});

it("saves only the fields of the chosen schedule", async () => {
  answers["/admin/api/backup/schedule"] = () => Response.json(idle);
  show(idle);
  await userEvent.click(screen.getByRole("button", { name: "Manage schedule" }));
  expect(screen.getByText(/Connect the enrolled backup drive/)).toBeVisible();
  await userEvent.selectOptions(screen.getByLabelText("Repeat"), "WEEKLY");
  await userEvent.click(screen.getByRole("button", { name: "Save schedule" }));
  expect(calls[0]?.body).toEqual({ enabled: true, frequency: "WEEKLY", time: "02:30", timezone: "Africa/Lagos", weekdays: [7] });
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("shows what a retention policy deletes before it can be saved, then asks for the owner", async () => {
  answers["/admin/api/backup/retention/preview"] = () => Response.json({ backups: [{ id: "a", captured_at: "2026-01-01T00:00:00Z", keep: false, reason: "EXPIRED" }, { id: "b", captured_at: "2026-12-01T00:00:00Z", keep: true, reason: "LAST_VERIFIED" }] });
  answers["/admin/api/backup/retention"] = () => Response.json({ error: "owner approval is required" }, { status: 403 });
  show(idle);
  await userEvent.click(screen.getByRole("button", { name: "Settings" }));
  expect(screen.queryByRole("button", { name: "Save retention" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Preview effect" }));
  expect(await screen.findByText("1 of 2 backups would be deleted after the next backup.")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Save retention" }));
  expect(calls.some((call) => call.path.endsWith("/backup/retention"))).toBe(false);
  expect(screen.getByLabelText(/credential/i)).toBeVisible();
});

it("opens a backup from the history", async () => {
  show(idle);
  await userEvent.click(await screen.findByRole("button", { name: /^View backup/ }));
  expect(await screen.findByText("Kept: newest verified backup")).toBeVisible();
});

it("recovers from an unavailable API without a reload", () => {
  show(null);
  expect(screen.getByRole("alert")).toHaveTextContent("The API is not running.");
  expect(screen.getByRole("button", { name: "Back up now" })).toBeDisabled();
  emit("view", idle);
  expect(screen.getByRole("button", { name: "Back up now" })).toBeEnabled();
});
