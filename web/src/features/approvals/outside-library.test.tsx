import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { ApprovalDetail } from "./approval-detail";
import { StudioProvider } from "@/lib/studio-provider";
import { RequestPlan } from "@/features/requests/request-plan";

beforeAll(() =>
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  ),
);

const entries = [
  {
    name: "@sample/extra",
    ecosystem: "npm",
    purpose: "Parse unusual format",
    reason: "Existing tools lack support",
  },
  { name: "other-pkg", ecosystem: "pypi", purpose: "Handle records", reason: "No equivalent exists" },
] as const;

afterEach(() => {
  cleanup();
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});

it.each([
  [
    "en",
    "Outside the Library",
    "Agents have no rules or checks for these packages.",
    "Purpose",
    "Reason",
    "Tasks and dependencies",
    "Tasks",
  ],
  [
    "vi",
    "Ngoài Library",
    "Agent chưa có quy tắc hoặc kiểm tra cho các gói này.",
    "Mục đích",
    "Lý do",
    "Công việc và phụ thuộc",
    "Công việc",
  ],
] as const)(
  "shows the exact gate plan and request plan in %s",
  async (locale, heading, warning, purpose, reason, tab, tasks) => {
    localStorage.setItem("aegisflow.locale", locale);
    const h = createHarness();
    const snapshot = await h.client.snapshot(h.projectId);
    const gate = snapshot.gates.find((item) => item.gateRunId === "AP-PLAN-1")!;
    const request = snapshot.requests.find((item) => item.data.request_id === gate.requestId)!;
    const plan = request.plans.find((item) => item.data.digest === gate.digest)!;
    plan.data.outside_library = [...entries];
    vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
    const view = render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <ApprovalDetail id="AP-PLAN-1" />
        </StudioProvider>
      </LocaleProvider>,
    );
    expect(await screen.findByRole("heading", { name: heading })).toBeVisible();
    expect(screen.getByText(warning)).toBeVisible();
    for (const value of [
      "@sample/extra",
      "npm",
      "Parse unusual format",
      "Existing tools lack support",
      "other-pkg",
      "pypi",
      "Handle records",
      "No equivalent exists",
      purpose,
      reason,
    ])
      expect(screen.getAllByText(value).length).toBeGreaterThan(0);
    await userEvent.click(screen.getByRole("tab", { name: tab }));
    const block = screen.getByRole("heading", { name: heading });
    const taskHeading = screen.getByRole("heading", { name: tasks });
    expect(block.compareDocumentPosition(taskHeading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    view.unmount();
    render(
      <LocaleProvider>
        <RequestPlan request={request} snapshot={snapshot} />
      </LocaleProvider>,
    );
    const section = screen.getByRole("heading", { name: heading }).closest("section")!;
    expect(within(section).getByText(warning)).toBeVisible();
    for (const value of [
      "@sample/extra",
      "npm",
      "Parse unusual format",
      "Existing tools lack support",
      "other-pkg",
      "pypi",
      "Handle records",
      "No equivalent exists",
    ])
      expect(within(section).getByText(value)).toBeVisible();
  },
);

it.each([undefined, []] as const)(
  "omits the block from approval and request for an empty old plan",
  async (list) => {
    const h = createHarness();
    const snapshot = await h.client.snapshot(h.projectId);
    const gate = snapshot.gates.find((item) => item.gateRunId === "AP-PLAN-1")!;
    const request = snapshot.requests.find((item) => item.data.request_id === gate.requestId)!;
    request.plans.find((item) => item.data.digest === gate.digest)!.data.outside_library =
      list === undefined ? undefined : [];
    vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
    const view = render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <ApprovalDetail id="AP-PLAN-1" />
        </StudioProvider>
      </LocaleProvider>,
    );
    expect(await screen.findByRole("button", { name: /Approve plan/ })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Outside the Library" })).not.toBeInTheDocument();
    view.unmount();
    render(
      <LocaleProvider>
        <RequestPlan request={request} snapshot={snapshot} />
      </LocaleProvider>,
    );
    expect(screen.queryByRole("heading", { name: "Outside the Library" })).not.toBeInTheDocument();
  },
);

it("uses the gate's plan rather than another revision", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((item) => item.gateRunId === "AP-PLAN-1")!;
  const request = snapshot.requests.find((item) => item.data.request_id === gate.requestId)!;
  const approved = request.plans.find((item) => item.data.digest === gate.digest)!;
  const other = request.plans.find((item) => item.data.digest !== gate.digest)!;
  expect(other).toBeDefined();
  approved.data.outside_library = [entries[0]];
  other.data.outside_library = [entries[1]];
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ApprovalDetail id="AP-PLAN-1" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("@sample/extra")).toBeVisible();
  expect(screen.queryByText("other-pkg")).not.toBeInTheDocument();
});
