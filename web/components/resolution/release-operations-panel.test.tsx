import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ReleaseOperationsPanel } from "@/components/resolution/release-operations-panel";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: () => undefined }) }));
afterEach(() => vi.unstubAllGlobals());

const release = {
  installed: true,
  releases: [],
  pagination: { page: 1, page_size: 20, total_items: 0, total_pages: 0 },
  agent: { health: "CURRENT" },
  recovery: {},
};

async function showRelease(payload: unknown, status = 200) {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json(payload, { status })));
  render(await ReleaseOperationsPanel());
}

it("distinguishes a recorded empty list from a closed operation and missing worker status", async () => {
  await showRelease({
    ...release,
    active_operations: [{
      id: "cancelled", handler: "test@1", classification: "AUTOMATIC", purpose: "Cancelled audit",
      environment: "operating", database: "football", source_pr: 1, merge_sha: "a".repeat(40),
      depends_on: [], status: "CANCELLED",
    }],
  });
  expect(screen.getByText(/No outstanding operations were recorded/)).toBeVisible();
  expect(screen.getByText(/No operation worker report/)).toBeVisible();
  expect(screen.queryByText("Cancelled audit")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Releases" })).toHaveAttribute("href", "/admin/releases");
});

it("keeps recorded blockers and resume review visible when worker status is stale", async () => {
  const checked = "2026-12-03T09:00:00Z";
  await showRelease({
    ...release,
    agent: { health: "STALE" },
    operation_worker: {
      checked_at: checked, worker: "WAITING", worker_pid: null, started_at: null,
      last_exit_at: null, last_exit_status: null, consecutive_failures: 0, next_start_at: null,
      reason: "An old worker report.", stale: true,
    },
    active_operations: [{
      id: "fixture-check", handler: "test@1", classification: "AUTOMATIC", purpose: "Verify fixtures",
      environment: "operating", database: "football", source_pr: 1, merge_sha: "a".repeat(40),
      depends_on: [], status: "PAUSED", reason: "The serving revision changed.",
      failure: { at: checked, summary: "The earlier attempt timed out." },
      resume_review: {
        state: "STALE_RESUME_RECORD", serving_sha: "b".repeat(40),
        changes: [], missing_migrations: [], unexpected_migrations: [],
      },
    }],
  });
  expect(screen.getByText("The release agent status is stale.")).toBeVisible();
  expect(screen.getByText(/Its report is stale/)).toBeVisible();
  expect(screen.queryByText(/An old worker report/)).not.toBeInTheDocument();
  expect(screen.getByText("The serving revision changed.")).toBeVisible();
  expect(screen.getByText("Last reported problem: The earlier attempt timed out.")).toBeVisible();
  expect(screen.getByText("Resume checkpoint review required in Releases.")).toBeVisible();
});

it("shows the current worker state and reason independently of outstanding operations", async () => {
  await showRelease({
    ...release,
    operation_worker: {
      checked_at: "2026-12-03T09:00:00Z", worker: "BACKING_OFF", worker_pid: null, started_at: null,
      last_exit_at: null, last_exit_status: null, consecutive_failures: 2, next_start_at: null,
      reason: "The operation worker exited unexpectedly.", stale: false,
    },
  });
  expect(screen.getByText("Operation worker is backing off after a failure. The operation worker exited unexpectedly.")).toBeVisible();
});

it("shows an uninstalled Release agent as unavailable", async () => {
  await showRelease({ ...release, installed: false, message: "Release agent state is unavailable." });
  expect(screen.getByText(/Release operation status is unavailable/)).toBeVisible();
  expect(screen.queryByText(/No outstanding operations/)).not.toBeInTheDocument();
});

it.each([
  { payload: { code: "service_unavailable" }, status: 503, title: "The service is unavailable" },
  { payload: { ...release, active_operations: "invalid" }, status: 200, title: "The API and web releases do not match" },
])("renders a failed Release read as a classified failure ($status)", async ({ payload, status, title }) => {
  await showRelease(payload, status);
  expect(screen.getByRole("alert")).toHaveTextContent(title);
  expect(screen.queryByText(/No outstanding operations/)).not.toBeInTheDocument();
});
