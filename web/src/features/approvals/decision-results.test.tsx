import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import type { DecisionResult } from "@/lib/studio-client";
import { ApprovalDetail } from "./approval-detail";

beforeAll(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});
function setup(result?: DecisionResult) {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  const spy = vi.spyOn(h.client, "decide");
  if (result) spy.mockResolvedValueOnce(result);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ApprovalDetail id="AP-PLAN-1" />
      </StudioProvider>
    </LocaleProvider>,
  );
  return { h, spy };
}
describe("decision results", () => {
  it.each([
    [
      { kind: "conflict", code: "intent_changed" },
      "This command conflicts with an earlier intent. Reload and review before deciding.",
    ],
    [
      { kind: "stale", currentRevision: 3 },
      "The version changed. Review the latest evidence before deciding.",
    ],
    [
      { kind: "precondition_required", reloadUrl: "/approvals/AP-PLAN-1" },
      "The version precondition is missing. Reload and review before deciding.",
    ],
  ] satisfies [DecisionResult, string][])("locks %j until explicit review", async (result, message) => {
    const user = userEvent.setup();
    setup(result);
    await user.click(await screen.findByRole("button", { name: "Approve plan v2" }));
    expect(await screen.findByText(message)).toBeVisible();
    expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Request changes" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Review latest version" })).toBeVisible();
  });
  it("keeps request changes available when approval is blocked and translates each reason", async () => {
    const user = userEvent.setup();
    setup({ kind: "blocked", reasons: ["blocking_findings", "evidence_stale"] });
    await user.click(await screen.findByRole("button", { name: "Approve plan v2" }));
    await screen.findAllByText("Approval is blocked");
    expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Request changes" })).toBeEnabled();
    expect(
      screen.getAllByRole("link", { name: "Resolve blocking security findings." }).length,
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByRole("link", { name: "Evidence does not match the candidate." }).length,
    ).toBeGreaterThan(0);
  });
  it("locks pending decisions and follows their status", async () => {
    const user = userEvent.setup();
    const { spy } = setup();
    let finish: ((result: DecisionResult) => void) | undefined;
    spy.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    await user.click(await screen.findByRole("button", { name: "Approve plan v2" }));
    vi.useFakeTimers();
    try {
      await act(async () => {
        finish?.({ kind: "pending", statusUrl: "/commands/test-command" });
      });
      expect(screen.getByText("Decision pending. Follow its status before trying again.")).toBeVisible();
      expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeDisabled();
      expect(screen.queryByRole("link", { name: "Follow command status" })).not.toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10001);
      });
      expect(screen.getByRole("link", { name: "Follow command status" })).toHaveAttribute(
        "href",
        expect.stringContaining("/commands/test-command"),
      );
    } finally {
      vi.useRealTimers();
    }
  });
  it("reconciles a lost response and retries with exactly the same idempotency key", async () => {
    const user = userEvent.setup();
    const { h, spy } = setup();
    h.dropNextResponse();
    await user.click(await screen.findByRole("button", { name: "Approve plan v2" }));
    expect(
      await screen.findByText("Result unknown, check again. Retry with the same intent after checking."),
    ).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Check again" }));
    await user.click(screen.getByRole("button", { name: "Retry same intent" }));
    expect(await screen.findByText("Decision recorded")).toBeVisible();
    expect(spy).toHaveBeenCalledTimes(2);
    expect(spy.mock.calls[0][0]).toEqual(spy.mock.calls[1][0]);
  });
  it("locks writes offline and shows the time of retained data", async () => {
    setup();
    await screen.findByRole("button", { name: "Approve plan v2" });
    act(() => window.dispatchEvent(new Event("offline")));
    expect(await screen.findByText(/^Offline\. Showing data from/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Request changes" })).toBeDisabled();
  });
  it("reaches the comment and requests changes using only the keyboard, then focuses the result", async () => {
    const user = userEvent.setup();
    setup();
    const field = await screen.findByLabelText("Comment");
    for (let i = 0; i < 90 && document.activeElement !== field; i++) await user.tab();
    expect(field).toHaveFocus();
    await user.keyboard("Please split this task");
    await user.tab();
    expect(screen.getByRole("button", { name: "Request changes" })).toHaveFocus();
    await user.keyboard("{Enter}");
    const message = await screen.findByText("Decision recorded");
    await waitFor(() => expect(message.closest('[role="status"]')).toHaveFocus());
  });
});

it("shows a follow link after a decision promise itself has taken ten seconds", async () => {
  const { spy } = setup();
  let finish: ((value: DecisionResult) => void) | undefined;
  spy.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  const approve = await screen.findByRole("button", { name: "Approve plan v2" });
  vi.useFakeTimers();
  try {
    fireEvent.click(approve);
    expect(screen.queryByRole("link", { name: "Follow command status" })).not.toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10001);
    });
    expect(screen.getByRole("link", { name: "Follow command status" })).toBeVisible();
    expect(screen.getAllByRole("button", { name: "Submitting…" })).toHaveLength(2);
    await act(async () => {
      finish?.({ kind: "conflict", code: "intent_changed" });
    });
  } finally {
    vi.useRealTimers();
  }
});
