import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { RunDetail } from "@/features/runs/run-detail";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { RaiseLimit } from "./raise-limit";
import { useRequestBudget } from "./use-request-budget";
import type { RequestView } from "@/lib/studio-client";

function RaiseLimitWithBudget({ request }: { request: RequestView }) {
  const { budget, reload } = useRequestBudget(request);
  return <RaiseLimit request={request} budget={budget} reload={reload} />;
}

it.each(["offline", "stale"] as const)("disables raising limits when %s", async (scenario) => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-072")!;
  request.data.status = "blocked";
  request.blockedReason = "budget";
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  const raise = vi.spyOn(h.client, "raiseBudget");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client} scenario={scenario}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const button = await screen.findByRole("button", { name: "Raise limit" });
  expect(button).toBeDisabled();
  expect(screen.getByRole("link", { name: "Open the request to retry it" })).toHaveAttribute(
    "href",
    "/requests/REQ-072",
  );
  fireEvent.click(button);
  expect(raise).not.toHaveBeenCalled();
});

it("locks the action after a stale server response", async () => {
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests[0];
  request.blockedReason = "budget";
  vi.spyOn(h.client, "raiseBudget").mockResolvedValue({
    kind: "stale",
    currentRevision: request.revision + 1,
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RaiseLimitWithBudget request={request} />
      </StudioProvider>
    </LocaleProvider>,
  );
  const trigger = await screen.findByRole("button", { name: "Raise limit" });
  await waitFor(() => expect(trigger).toBeEnabled());
  fireEvent.click(trigger);
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("request changed");
  expect(screen.getByRole("button", { name: "Save limit" })).toBeDisabled();
});

it("shows the Vietnamese budget explanation and controls", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  window.dispatchEvent(new Event("aegisflow-locale-change"));
  try {
    const h = createHarness();
    const request = (await h.client.snapshot(h.projectId)).requests[0];
    request.blockedReason = "budget";
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <RaiseLimitWithBudget request={request} />
        </StudioProvider>
      </LocaleProvider>,
    );
    expect(await screen.findByText("Đã hết ngân sách token.")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "Nâng hạn mức" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(screen.getByRole("spinbutton", { name: "Hạn mức mới" })).toBeInTheDocument();
  } finally {
    localStorage.removeItem("aegisflow.locale");
    window.dispatchEvent(new Event("aegisflow-locale-change"));
  }
});

it("shows time without a request fund and formats the current limit", async () => {
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests[0];
  request.blockedReason = "budget_time";
  vi.spyOn(h.client, "budget").mockResolvedValue({
    funds: [],
    time: { limitMinutes: 1234, usedMinutes: 45 },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RaiseLimitWithBudget request={request} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Used: 45.*Limit: 1,234/)).toBeInTheDocument();
  const trigger = screen.getByRole("button", { name: "Raise limit" });
  expect(trigger).toBeEnabled();
  fireEvent.click(trigger);
  expect(screen.getByText("Current limit: 1,234")).toBeInTheDocument();
  expect(screen.getByRole("spinbutton")).toHaveValue(1234);
  expect(screen.getByRole("spinbutton")).toHaveAttribute("min", "1");
});

it("shows both token funds and the daily shortage", async () => {
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests[0];
  request.blockedReason = "budget";
  const fund = { key: "x", period: null, limit: 100, spent: 20, held: 10, pending: 0, available: 70 };
  vi.spyOn(h.client, "budget").mockResolvedValue({
    funds: [
      { ...fund, scope: "request" },
      { ...fund, scope: "project_day", available: 5, spent: 85 },
    ],
    time: null,
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RaiseLimitWithBudget request={request} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Request budget.*Used: 20.*Held: 10.*Limit: 100/)).toBeInTheDocument();
  expect(screen.getByText(/Daily project budget.*Used: 85.*Held: 10.*Limit: 100/)).toBeInTheDocument();
  expect(screen.getByText(/continue the next day/)).toBeInTheDocument();
});

it("reloads after success and unlocks stale on a newer revision", async () => {
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests[0];
  request.blockedReason = "budget";
  const budget = vi.spyOn(h.client, "budget");
  const raise = vi
    .spyOn(h.client, "raiseBudget")
    .mockResolvedValueOnce({ kind: "stale", currentRevision: request.revision + 1 })
    .mockResolvedValueOnce({
      kind: "recorded",
      value: { requestId: request.data.request_id, revision: request.revision + 2 },
    } as never);
  const view = (r: typeof request) => (
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RaiseLimitWithBudget request={r} />
      </StudioProvider>
    </LocaleProvider>
  );
  const { rerender } = render(view(request));
  const trigger = await screen.findByRole("button", { name: "Raise limit" });
  await waitFor(() => expect(trigger).toBeEnabled());
  fireEvent.click(trigger);
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  const before = budget.mock.calls.length;
  rerender(view({ ...request, revision: request.revision + 1 }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Save limit" })).toBeEnabled());
  await waitFor(() => expect(budget.mock.calls.length).toBeGreaterThan(before));
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  await waitFor(() => expect(raise).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(budget.mock.calls.length).toBeGreaterThan(before + 1));
});

it("shows Vietnamese daily shortage and formats minutes", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  window.dispatchEvent(new Event("aegisflow-locale-change"));
  try {
    const h = createHarness();
    const request = (await h.client.snapshot(h.projectId)).requests[0];
    request.blockedReason = "budget";
    const fund = { key: "x", period: null, limit: 100, spent: 20, held: 10, pending: 0, available: 70 };
    vi.spyOn(h.client, "budget").mockResolvedValue({
      funds: [
        { ...fund, scope: "request" },
        { ...fund, scope: "project_day", available: 5 },
      ],
      time: { limitMinutes: 1234, usedMinutes: 45 },
    });
    const view = (r: typeof request) => (
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <RaiseLimitWithBudget request={r} />
        </StudioProvider>
      </LocaleProvider>
    );
    const { rerender } = render(view(request));
    expect(await screen.findByText(/Ngân sách ngày không đủ/)).toHaveTextContent(
      "Nâng hạn mức yêu cầu không giúp được",
    );
    rerender(view({ ...request, blockedReason: "budget_time" }));
    expect(await screen.findByText(/Đã dùng: 45.*Hạn mức: 1.234 phút/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Nâng hạn mức" }));
    expect(screen.getByText("Hạn mức hiện tại: 1.234")).toBeInTheDocument();
  } finally {
    localStorage.removeItem("aegisflow.locale");
    window.dispatchEvent(new Event("aegisflow-locale-change"));
  }
});
