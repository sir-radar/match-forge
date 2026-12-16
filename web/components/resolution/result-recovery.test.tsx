import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ResultRecovery } from "@/components/resolution/result-recovery";
import { resolutionApi } from "@/lib/resolution";

afterEach(() => {
  vi.restoreAllMocks();
});

const baseItem = {
  case_key: "result_recovery:fix-1",
  status: "OPEN",
  next_step: "Recover result",
  fixture_id: "fix-1",
  problem: "Missing full-time score",
  fixture_status: "FINISHED",
  identity_status: "VERIFIED",
  routed: true,
  in_progress: false,
  providers: ["soccerway"],
  detail: {
    soccerway: { outcome: "NOT_RETURNED" },
  },
};

describe("ResultRecovery", () => {
  it("explains when identity is unverified and disables recovery button", () => {
    render(<ResultRecovery item={{ ...baseItem, identity_status: "UNVERIFIED", routed: false }} />);
    expect(screen.getByText(/Verify the fixture identity first/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Recover this result/i })).not.toBeInTheDocument();
  });

  it("triggers result recovery and checks progress on queued run", async () => {
    const user = userEvent.setup();
    vi.spyOn(resolutionApi, "recoverResult").mockResolvedValue({
      run_id: "run-1",
      sync_type: "RESULT_RECOVERY",
      status: "QUEUED",
      requested_at: "2026-11-14T10:00:00Z",
      started_at: null,
      finished_at: null,
      requested_date: null,
      parameters: {},
      summary: {},
      error_message: null,
      log_path: null,
    });
    vi.spyOn(resolutionApi, "run").mockResolvedValue({
      run_id: "run-1",
      sync_type: "RESULT_RECOVERY",
      status: "SUCCEEDED",
      requested_at: "2026-11-14T10:00:00Z",
      started_at: "2026-11-14T10:00:01Z",
      finished_at: "2026-11-14T10:00:05Z",
      requested_date: null,
      parameters: {},
      summary: { request_outcome: "RECOVERED" },
      error_message: null,
      log_path: null,
    });

    render(<ResultRecovery item={baseItem} />);
    await user.click(screen.getByRole("button", { name: /Recover this result/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Check progress/i })).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: /Check progress/i }));
    await waitFor(() => expect(screen.getByText(/Recovered and verified/i)).toBeInTheDocument());
  });
});
