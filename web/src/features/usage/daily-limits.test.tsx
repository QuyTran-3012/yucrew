import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import type { CommandResult, DailyLimitView, DailyLimitWrite, StudioClient } from "@/lib/studio-client";
import { DailyLimits } from "./daily-limits";
import { Cost } from "./cost";

const policy = (overrides: Partial<DailyLimitView> = {}): DailyLimitView => ({
  dayTokens: 100,
  dayTokensSource: "settings",
  alertPercent: 80,
  alertPercentSource: "settings",
  spent: 30,
  held: 20,
  pending: 5,
  revision: 1,
  timezone: "Pacific/Auckland",
  history: [],
  nextCursor: null,
  etag: '"daily-test-1"',
  ...overrides,
});

function view(options: {
  projectId?: string | null;
  initial?: DailyLimitView;
  pages?: Record<string, DailyLimitView>;
  change?: (input: DailyLimitWrite) => Promise<CommandResult<{ revision: number }>>;
}) {
  const h = createHarness();
  const client: StudioClient = h.client;
  const dailyLimit = vi
    .spyOn(client, "dailyLimit")
    .mockImplementation(
      async (_projectId, cursor) => options.pages?.[cursor ?? ""] ?? options.initial ?? policy(),
    );
  const changeDailyLimit = vi
    .spyOn(client, "changeDailyLimit")
    .mockImplementation(options.change ?? (async () => ({ kind: "recorded", value: { revision: 2 } })));
  const rendered = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <DailyLimits projectId={options.projectId === undefined ? h.projectId : options.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  return { client, dailyLimit, changeDailyLimit, projectId: h.projectId, ...rendered };
}

it("loads project and all-project limits with server timezone and settings fallback", async () => {
  const project = view({ initial: policy() });
  await screen.findByText(/Pacific\/Auckland/);
  expect(project.dailyLimit).toHaveBeenCalledWith(project.projectId);
  project.unmount();
  const { dailyLimit } = view({
    projectId: null,
    initial: policy({ dayTokens: 100, dayTokensSource: "settings" }),
  });
  expect(await screen.findByText("All projects")).toBeInTheDocument();
  await screen.findByText(/From settings/);
  expect(screen.getByText(/From settings/)).toBeInTheDocument();
  expect(dailyLimit).toHaveBeenCalledWith(null);
});

it("discards form state and late history pages when scope changes", async () => {
  let resolvePage!: (value: DailyLimitView) => void;
  const h = createHarness();
  vi.spyOn(h.client, "dailyLimit").mockImplementation(async (scope, cursor) => {
    if (cursor)
      return await new Promise((resolve) => {
        resolvePage = resolve;
      });
    return policy({ dayTokens: scope === null ? 300 : 100, nextCursor: scope === null ? null : "next" });
  });
  const changeDailyLimit = vi.spyOn(h.client, "changeDailyLimit");
  const rendered = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DailyLimits projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Change" }));
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "75" } });
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Project only" } });
  fireEvent.click(screen.getByRole("button", { name: "Show more" }));
  await waitFor(() => expect(resolvePage).toBeTypeOf("function"));
  fireEvent.change(screen.getByRole("combobox", { name: "Limit applies to" }), { target: { value: "all" } });
  expect(screen.queryByLabelText("New daily limit")).not.toBeInTheDocument();
  resolvePage(
    policy({
      history: [
        {
          time: "2026-12-24T10:00:00Z",
          dayTokens: 200,
          alertPercent: 80,
          actorName: "Owner",
          reason: "Late",
          revision: 2,
        },
      ],
    }),
  );
  await waitFor(() => expect(screen.queryByText(/Late/)).not.toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  expect(screen.getByLabelText("New daily limit")).toHaveValue(300);
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(changeDailyLimit).not.toHaveBeenCalled();
  rendered.unmount();
});

it("requires a separate confirmation only below spent plus held", async () => {
  const { changeDailyLimit } = view({ initial: policy() });
  fireEvent.click(await screen.findByRole("button", { name: "Change" }));
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "49" } });
  expect(screen.getByText(/spent \(30\).*held \(20\).*50.*Running calls continue/)).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /I understand/ })).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "50" } });
  expect(screen.queryByText(/Running calls continue/)).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "49" } });
  fireEvent.click(screen.getByRole("checkbox", { name: /I understand/ }));
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "5" } });
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Reduce budget" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Confirm the warning");
  expect(changeDailyLimit).not.toHaveBeenCalled();
});

it("keeps typed values after 412 and waits for an explicit refresh", async () => {
  const change = vi.fn(async (): Promise<CommandResult<{ revision: number }>> => ({
    kind: "stale",
    currentRevision: 2,
  }));
  let reads = 0;
  const { dailyLimit, changeDailyLimit, projectId } = view({ change });
  dailyLimit.mockImplementation(async () => policy({ held: reads++ === 0 ? 20 : 60 }));
  // Reload the initial policy with the controlled values before opening the form.
  await waitFor(() => expect(dailyLimit).toHaveBeenCalled());
  fireEvent.click(await screen.findByRole("button", { name: "Change" }));
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Capacity update" } });
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "49" } });
  fireEvent.click(screen.getByRole("checkbox", { name: /I understand/ }));
  reads = 1;
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByRole("status")).toHaveTextContent(/changed elsewhere/);
  expect(screen.getByLabelText("New daily limit")).toHaveValue(49);
  expect(await screen.findByText(/Held: 55/)).toBeInTheDocument();
  expect(changeDailyLimit).toHaveBeenCalledTimes(1);
  expect(dailyLimit.mock.calls.some(([scope]) => scope === projectId)).toBe(true);
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "40" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Confirm the warning");
  expect(changeDailyLimit).toHaveBeenCalledTimes(1);
});

it("requires a reason and pages policy history", async () => {
  const first = policy({
    history: [
      {
        time: "2026-12-25T10:00:00Z",
        dayTokens: 200,
        alertPercent: 90,
        actorName: "Owner",
        reason: "More room",
        revision: 2,
      },
    ],
    nextCursor: "next",
  });
  const second = policy({
    history: [
      {
        time: "2026-12-24T10:00:00Z",
        dayTokens: 100,
        alertPercent: 80,
        actorName: "Owner",
        reason: "Initial",
        revision: 1,
      },
    ],
  });
  const { dailyLimit } = view({ pages: { "": first, next: second } });
  expect(await screen.findByText(/Pacific\/Auckland/)).toBeInTheDocument();
  expect(screen.getByText(/11:00 PM/)).toBeInTheDocument();
  expect(screen.getByLabelText("in an older entry")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "150" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Enter a reason");
  fireEvent.click(screen.getByRole("button", { name: "Show more" }));
  await waitFor(() => expect(dailyLimit).toHaveBeenCalledWith(expect.any(String), "next"));
  expect(await screen.findByText(/More room/)).toBeInTheDocument();
  expect(screen.getByText(/100 → 200/)).toBeInTheDocument();
  expect(screen.getByText(/From settings → 100/)).toBeInTheDocument();
});

it("refreshes numbers while retaining the open form and typed values", async () => {
  const h = createHarness();
  const dailyLimit = vi.spyOn(h.client, "dailyLimit").mockResolvedValue(policy());
  const rendered = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DailyLimits projectId={h.projectId} refreshKey={0} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Change" }));
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "49" } });
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Keep this" } });
  dailyLimit.mockResolvedValueOnce(policy({ spent: 30, held: 25 }));
  rendered.rerender(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DailyLimits projectId={h.projectId} refreshKey={1} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Held: 20/)).toBeInTheDocument();
  expect(screen.getByLabelText("New daily limit")).toHaveValue(49);
  expect(screen.getByLabelText("Reason")).toHaveValue("Keep this");
  expect(screen.getByRole("checkbox", { name: /I understand/ })).not.toBeChecked();
});

it("hides forbidden policy and offers retry for other load failures", async () => {
  const h = createHarness();
  const dailyLimit = vi
    .spyOn(h.client, "dailyLimit")
    .mockRejectedValueOnce(new (await import("@/lib/api/errors")).ApiClientError("project_unavailable"));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DailyLimits projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  await waitFor(() => expect(screen.queryByText("Daily token limits")).toBeInTheDocument());
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Change" })).not.toBeInTheDocument();
  dailyLimit.mockRejectedValueOnce(new Error("server failure"));
  const retryView = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DailyLimits projectId={h.projectId} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load daily limits");
  dailyLimit.mockResolvedValue(policy());
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText(/Pacific\/Auckland/)).toBeInTheDocument();
  retryView.unmount();
});

it("reloads the Cost budget after a successful daily limit change", async () => {
  const h = createHarness();
  const budget = vi.spyOn(h.client, "budget");
  vi.spyOn(h.client, "dailyLimit").mockResolvedValue(policy());
  vi.spyOn(h.client, "changeDailyLimit").mockResolvedValue({ kind: "recorded", value: { revision: 2 } });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("button", { name: "Change" });
  const initialCalls = budget.mock.calls.length;
  fireEvent.click(screen.getByRole("button", { name: "Change" }));
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Update limit" } });
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "150" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Daily limit saved");
  await waitFor(() => expect(budget.mock.calls.length).toBeGreaterThan(initialCalls));
});

it("reuses an idempotency key after a lost answer and changes it with edited values", async () => {
  const keys: string[] = [];
  const change = vi.fn(async (input: unknown) => {
    keys.push((input as { idempotencyKey: string }).idempotencyKey);
    throw new Error("network");
  });
  view({ change });
  fireEvent.click(await screen.findByRole("button", { name: "Change" }));
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "120" } });
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Capacity update" } });
  const submit = screen.getByRole("button", { name: "Save limit" });
  fireEvent.click(submit);
  await screen.findByRole("alert");
  fireEvent.click(submit);
  await waitFor(() => expect(keys).toHaveLength(2));
  expect(keys[0]).toBe(keys[1]);
  fireEvent.change(screen.getByLabelText("New daily limit"), { target: { value: "121" } });
  fireEvent.click(submit);
  await waitFor(() => expect(keys).toHaveLength(3));
  expect(keys[2]).not.toBe(keys[0]);
});

it("puts a new entry on top after a refresh and keeps the loaded pages once", async () => {
  const entry = (revision: number) => ({
    time: `2026-12-2${revision}T10:00:00Z`,
    dayTokens: revision * 100,
    alertPercent: 80,
    actorName: "Owner",
    reason: `Change ${revision}`,
    revision,
  });
  const h = createHarness();
  let first = policy({ history: [entry(2)], nextCursor: "next" });
  vi.spyOn(h.client, "dailyLimit").mockImplementation(async (_scope, cursor) =>
    cursor ? policy({ history: [entry(1)] }) : first,
  );
  const at = (refreshKey: number) => (
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DailyLimits projectId={h.projectId} refreshKey={refreshKey} />
      </StudioProvider>
    </LocaleProvider>
  );
  const { rerender } = render(at(0));
  fireEvent.click(await screen.findByRole("button", { name: "Show more" }));
  await screen.findByText(/Change 1/);
  first = policy({ history: [entry(3), entry(2)], nextCursor: "next" });
  rerender(at(1));
  await screen.findByText(/Change 3/);
  expect(screen.getAllByText(/Change \d/).map((item) => item.textContent?.match(/Change \d/)?.[0])).toEqual([
    "Change 3",
    "Change 2",
    "Change 1",
  ]);
  expect(screen.queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
});

it("shows held tokens separately from pending tokens", async () => {
  view({});
  expect(await screen.findByText("Held: 15")).toBeInTheDocument();
  expect(screen.getByText("Awaiting reconciliation: 5")).toBeInTheDocument();
});
