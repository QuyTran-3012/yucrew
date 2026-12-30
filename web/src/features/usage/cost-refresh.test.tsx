import { act, render, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Cost } from "./cost";
import type { UsageSummary } from "@/lib/studio-client";

const context = vi.hoisted(() => ({ value: {} as Record<string, unknown> }));
vi.mock("@/lib/studio-provider", async (load) => ({
  ...(await load<typeof import("@/lib/studio-provider")>()),
  useStudio: () => context.value,
}));
afterEach(() => vi.useRealTimers());
it("refreshes periodically during continuous snapshot changes", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const summary = vi.spyOn(h.client, "usageSummary");
  context.value = {
    client: h.client,
    projectId: h.projectId,
    snapshot,
    status: "ready",
    lastSyncedAt: null,
    refresh: vi.fn(),
  };
  vi.useFakeTimers();
  const view = render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1);
  });
  summary.mockClear();
  for (let i = 0; i < 20; i++) {
    context.value = { ...context.value, snapshot: { ...snapshot, streamSeq: i } };
    view.rerender(
      <LocaleProvider>
        <Cost />
      </LocaleProvider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
  }
  expect(summary.mock.calls.length / 2).toBeGreaterThanOrEqual(3);
  expect(summary.mock.calls.length / 2).toBeLessThanOrEqual(5);
});

it("waits for a date scoped answer after learning the server timezone", async () => {
  const { screen, waitFor } = await import("@testing-library/react");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const actual = await h.client.usageSummary(h.projectId, { by: "stage" });
  let finish!: (value: UsageSummary) => void;
  const dated = new Promise<UsageSummary>((resolve) => {
    finish = resolve;
  });
  const summary = vi
    .spyOn(h.client, "usageSummary")
    .mockImplementation((_project, options) => (options.from ? dated : Promise.resolve(actual)));
  context.value = {
    client: h.client,
    projectId: h.projectId,
    snapshot,
    status: "ready",
    lastSyncedAt: null,
    refresh: vi.fn(),
  };
  render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  await waitFor(() =>
    expect(summary.mock.calls.some(([, options]) => options.from && options.to)).toBe(true),
  );
  expect(screen.queryByText("Total")).not.toBeInTheDocument();
  finish(actual);
  expect(await screen.findByText("Total")).toBeInTheDocument();
});

it("retries a failed load and keeps previous values on a later failure", async () => {
  const { screen, fireEvent } = await import("@testing-library/react");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const actual = await h.client.usageSummary(h.projectId, { by: "stage" });
  const value = { ...actual, total: { ...actual.total, spent: 123456 } };
  const summary = vi
    .spyOn(h.client, "usageSummary")
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue(value);
  context.value = {
    client: h.client,
    projectId: h.projectId,
    snapshot,
    status: "ready",
    lastSyncedAt: null,
    refresh: vi.fn(),
  };
  render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  await screen.findAllByRole("button", { name: "Try again" });
  fireEvent.click(
    within(document.querySelector('[role="tabpanel"][data-state="active"]') as HTMLElement).getByRole(
      "button",
      { name: "Try again" },
    ),
  );
  expect((await screen.findAllByText("123,456")).length).toBeGreaterThan(0);
  summary.mockRejectedValue(new Error("offline"));
  fireEvent.change(screen.getByLabelText("Range"), { target: { value: "month" } });
  expect(
    await within(document.querySelector('[role="tabpanel"][data-state="active"]') as HTMLElement).findByText(
      "Something went wrong",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText("123,456")).not.toBeInTheDocument();
});

it.each([
  ["en", "Unknown", "1 of 1 calls have incomplete usage"],
  ["vi", "Chưa rõ", "1 trong 1 lượt gọi thiếu số liệu"],
])("shows unknown usage and coverage in %s", async (locale, unknown, coverage) => {
  const { screen } = await import("@testing-library/react");
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const actual = await h.client.usageSummary(h.projectId, { by: "stage" });
  const row = {
    ...actual.total,
    key: null,
    label: null,
    calls: 1,
    missingCalls: 1,
    spent: null,
    unpricedCalls: 1,
  };
  vi.spyOn(h.client, "usageSummary").mockResolvedValue({
    items: [row],
    total: row,
    timezone: "Asia/Ho_Chi_Minh",
    merged: { requests: 0, tokens: null, perRequest: null, missingCalls: 0 },
  });
  vi.spyOn(h.client, "budget").mockResolvedValue({ funds: [], time: null });
  context.value = {
    client: h.client,
    projectId: h.projectId,
    snapshot,
    status: "ready",
    lastSyncedAt: null,
    refresh: vi.fn(),
  };
  render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  expect(await screen.findByText(coverage)).toBeInTheDocument();
  expect(screen.getAllByText(unknown).length).toBeGreaterThan(0);
  expect(
    screen.queryByText(locale === "en" ? "System daily budget" : "Ngân sách ngày toàn hệ thống"),
  ).not.toBeInTheDocument();
  localStorage.removeItem("aegisflow.locale");
});

it("hides the previous project's numbers during a project switch", async () => {
  const { screen } = await import("@testing-library/react");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const actual = await h.client.usageSummary(h.projectId, { by: "stage" });
  const value = { ...actual, total: { ...actual.total, spent: 123456 } };
  vi.spyOn(h.client, "usageSummary").mockImplementation(async (project) =>
    project === h.projectId ? value : new Promise(() => {}),
  );
  context.value = {
    client: h.client,
    projectId: h.projectId,
    snapshot,
    status: "ready",
    lastSyncedAt: null,
    refresh: vi.fn(),
  };
  const view = render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  expect((await screen.findAllByText("123,456")).length).toBeGreaterThan(0);
  context.value = { ...context.value, projectId: "other-project" };
  view.rerender(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  expect(screen.queryByText("123,456")).not.toBeInTheDocument();
});

it("shows the global fund only when returned", async () => {
  const { screen } = await import("@testing-library/react");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  vi.spyOn(h.client, "budget").mockResolvedValue({
    time: { limitMinutes: 90, usedMinutes: 12 },
    funds: [
      {
        scope: "global_day",
        key: "global",
        period: null,
        limit: null,
        spent: 1,
        held: 0,
        pending: 0,
        available: null,
      },
    ],
  });
  context.value = {
    client: h.client,
    projectId: h.projectId,
    snapshot,
    status: "ready",
    lastSyncedAt: null,
    refresh: vi.fn(),
  };
  render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  expect(await screen.findByText("System daily budget")).toBeInTheDocument();
});
