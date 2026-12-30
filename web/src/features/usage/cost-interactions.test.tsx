import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import type { UsageCall, UsageSummary } from "@/lib/studio-client";
import { Cost } from "./cost";
import { apiError } from "@/lib/api/errors";

const row: UsageSummary["total"] = {
  key: null,
  label: null,
  calls: 1,
  missingCalls: 1,
  spent: null,
  input: null,
  cacheRead: null,
  cacheWrite: null,
  output: null,
  failedTokens: null,
  repairTokens: null,
  cost: {},
  unpricedCalls: 1,
};
const call: UsageCall = {
  source: "stage",
  recordId: null,
  projectId: "fixture-workspace",
  requestId: "request-one",
  requestKey: "REQ-071",
  taskKey: null,
  stageId: "plan",
  attemptId: "attempt-one",
  generation: 1,
  cli: null,
  provider: null,
  model: null,
  observedAt: null,
  input: null,
  cacheRead: null,
  cacheWrite: null,
  output: null,
  complete: false,
  cost: null,
  currency: null,
  reservationStatus: null,
};
function view() {
  const harness = createHarness();
  const priced = { ...row, cost: { USD: "1.25", EUR: "2.50" } };
  const summary = {
    items: [priced],
    total: row,
    timezone: "Asia/Ho_Chi_Minh",
    merged: { requests: 0, tokens: null, perRequest: null, missingCalls: 0 },
  } satisfies UsageSummary;
  vi.spyOn(harness.client, "usageSummary").mockResolvedValue(summary);
  render(
    <LocaleProvider>
      <StudioProvider client={harness.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  return { ...harness, summary };
}

it("sends an empty group key and pages calls without repeating the first page", async () => {
  window.history.pushState(null, "", "/cost?range=all");
  const h = view();
  const calls = vi
    .spyOn(h.client, "usageCalls")
    .mockResolvedValueOnce({ items: [call], nextCursor: "cursor-next" })
    .mockResolvedValueOnce({ items: [{ ...call, attemptId: "attempt-two" }], nextCursor: null });
  fireEvent.click(await screen.findByRole("button", { name: "Unknown" }));
  await waitFor(() =>
    expect(calls).toHaveBeenCalledWith(h.projectId, expect.objectContaining({ by: "stage", key: "" })),
  );
  expect((await screen.findAllByText("Usage unknown")).length).toBeGreaterThan(0);
  const link = await screen.findByRole("link", { name: "Open attempt" });
  expect(link.getAttribute("href")).toContain("attemptId=attempt-one");
  expect(link.getAttribute("href")).toContain("project=fixture-workspace");
  expect(screen.getAllByText("No price yet").length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole("button", { name: "Show more" }));
  expect(await screen.findByText("Open attempt")).toBeInTheDocument();
  await waitFor(() => expect(calls).toHaveBeenCalledTimes(2));
  expect(calls.mock.calls[1][1].cursor).toBe("cursor-next");
  expect(screen.getAllByText("Open attempt")).toHaveLength(2);
});

it("shows multiple priced currencies as separate amounts", async () => {
  window.history.pushState(null, "", "/cost?range=all");
  view();
  expect(await screen.findByText("1.25 USD")).toBeInTheDocument();
  const table = screen.getByText("1.25 USD").closest("table")!;
  const headers = Array.from(table.querySelectorAll("thead th"))
    .slice(1)
    .map((h) => h.textContent);
  for (const row of table.querySelectorAll("tbody tr"))
    expect(
      Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
    ).toEqual(headers);
  expect(screen.getByText("2.50 EUR")).toBeInTheDocument();
});

it("drops a late call page after the group changes", async () => {
  window.history.pushState(null, "", "/cost?range=all");
  const h = view();
  let finish!: (page: { items: UsageCall[]; nextCursor: string | null }) => void;
  vi.spyOn(h.client, "usageCalls").mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  fireEvent.click(await screen.findByRole("button", { name: "Unknown" }));
  await waitFor(() => expect(h.client.usageCalls).toHaveBeenCalled());
  fireEvent.change(screen.getByLabelText("Group by"), { target: { value: "cli" } });
  finish({ items: [call], nextCursor: null });
  await waitFor(() => expect(finish).toBeDefined());
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByText("Open attempt")).not.toBeInTheDocument();
});

it("selects an all-project row and writes the project scope to the URL", async () => {
  window.history.pushState(null, "", "/cost?scope=all&by=project&range=all");
  const h = createHarness();
  vi.spyOn(h.client, "allUsageSummary").mockResolvedValue({
    items: [{ ...row, key: h.projectId, label: "Selected project" }],
    total: row,
    timezone: "Asia/Ho_Chi_Minh",
    merged: { requests: 0, tokens: null, perRequest: null, missingCalls: 0 },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Selected project" }));
  expect(window.location.search).toContain("scope=project");
  expect(window.location.search).toContain("by=stage");
});

it("shows call load failures with retry and preserves loaded rows", async () => {
  window.history.pushState(null, "", "/cost?range=all");
  const h = view();
  const calls = vi
    .spyOn(h.client, "usageCalls")
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue({ items: [call], nextCursor: null });
  fireEvent.click(await screen.findByRole("button", { name: "Unknown" }));
  expect(await screen.findByText("Could not load usage calls")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Retry calls" }));
  expect(await screen.findByRole("link", { name: "Open attempt" })).toBeInTheDocument();
  expect(calls).toHaveBeenCalledTimes(2);
});

it("uses usage record ids for rows from the same attempt", async () => {
  window.history.pushState(null, "", "/cost?range=all");
  const h = view();
  vi.spyOn(h.client, "usageCalls").mockResolvedValue({
    items: [call, { ...call, recordId: "record-two" }],
    nextCursor: null,
  });
  fireEvent.click(await screen.findByRole("button", { name: "Unknown" }));
  await waitFor(() => expect(screen.getAllByRole("link", { name: "Open attempt" })).toHaveLength(2));
});

it("keeps request call expansion beside the run link", async () => {
  window.history.pushState(null, "", "/cost?by=request&range=all");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests[0];
  const summary = {
    items: [{ ...row, key: request.data.request_id, label: request.data.key }],
    total: row,
    timezone: "Asia/Ho_Chi_Minh",
    merged: { requests: 0, tokens: null, perRequest: null, missingCalls: 0 },
  } satisfies UsageSummary;
  vi.spyOn(h.client, "usageSummary").mockResolvedValue(summary);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("button", { name: request.data.key })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open run" })).toHaveAttribute("href", `/runs/${request.data.key}`);
});

it("falls back to this project when all projects is forbidden", async () => {
  window.history.pushState(null, "", "/cost?scope=all&by=project&range=all");
  const h = createHarness();
  vi.spyOn(h.client, "allUsageSummary").mockRejectedValue(apiError("all_projects_unavailable"));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByText("Only the owner can see all projects. Showing this project."),
  ).toBeInTheDocument();
  expect(window.location.search).toContain("scope=project");
});

it("retries a failed later page without dropping earlier calls", async () => {
  window.history.pushState(null, "", "/cost?range=all");
  const h = view();
  const calls = vi
    .spyOn(h.client, "usageCalls")
    .mockResolvedValueOnce({ items: [call], nextCursor: "page-2" })
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({
      items: [{ ...call, recordId: "second-record", attemptId: "attempt-two" }],
      nextCursor: null,
    });
  fireEvent.click(await screen.findByRole("button", { name: "Unknown" }));
  expect(await screen.findByRole("link", { name: "Open attempt" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Show more" }));
  expect(await screen.findByText("Could not load usage calls")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Retry calls" }));
  await waitFor(() => expect(screen.getAllByRole("link", { name: "Open attempt" })).toHaveLength(2));
  expect(calls.mock.calls[2][1].cursor).toBe("page-2");
});
