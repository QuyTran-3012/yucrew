import { render, screen, fireEvent, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { fixtureSummary } from "@/lib/fixture/usage";
import { Cost } from "./cost";
import { CostCalls } from "./cost-calls";

it("shows usage and preserves the grouping and range in the URL", async () => {
  window.history.pushState(null, "", "/cost?range=all");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByLabelText("Group by")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Group by"), { target: { value: "request" } });
  expect(window.location.search).toContain("by=request");
  expect(window.location.search).toContain("range=all");
  expect(await screen.findByText("Cost estimate")).toBeInTheDocument();
});

it("defaults to seven days and shows controls before the empty state without a total", async () => {
  window.history.pushState(null, "", "/cost");
  const h = createHarness();
  const summary = await h.client.usageSummary(h.projectId, { by: "stage", from: "9999-01-01" });
  h.client.usageSummary = async () => summary;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByLabelText("Range")).toHaveValue("week");
  expect(screen.queryByText("Total")).not.toBeInTheDocument();
  expect(screen.queryByText("Manager fixing errors")).not.toBeInTheDocument();
  expect(screen.queryByText("Try again")).not.toBeInTheDocument();
});

it("offers CLI and provider groups and keeps scope in the URL", async () => {
  window.history.pushState(null, "", "/cost?range=all");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByLabelText("Group by")).toHaveValue("stage");
  expect(screen.getByRole("option", { name: "CLI" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "Provider" })).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Scope"), { target: { value: "all" } });
  expect(window.location.search).toContain("scope=all");
  // Màn toàn cục không có nhóm theo stage, task, request: API từ chối.
  expect(await screen.findByLabelText("Group by")).toHaveValue("project");
  expect(window.location.search).toContain("by=project");
  expect(
    within(screen.getByLabelText("Group by"))
      .getAllByRole("option")
      .map((option) => option.getAttribute("value")),
  ).toEqual(["project", "model", "day", "cli", "provider"]);
  for (const group of ["model", "day", "cli", "provider"]) {
    fireEvent.change(await screen.findByLabelText("Group by"), { target: { value: group } });
    expect(await screen.findByLabelText("Group by")).toHaveValue(group);
  }
});

it("offers every project group in this project scope", async () => {
  window.history.pushState(null, "", "/cost?range=all&scope=project");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  for (const group of ["stage", "task", "request", "model", "day", "cli", "provider"]) {
    fireEvent.change(await screen.findByLabelText("Group by"), { target: { value: group } });
    expect(await screen.findByLabelText("Group by")).toHaveValue(group);
  }
  expect(
    within(screen.getByLabelText("Group by")).queryByRole("option", { name: "Project" }),
  ).not.toBeInTheDocument();
});

it("falls back to stage when project grouping is selected for one project", async () => {
  window.history.pushState(null, "", "/cost?by=project&scope=project");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByLabelText("Group by")).toHaveValue("stage");
  expect(window.location.search).toContain("by=stage");
});

it("gets the first date range from the server timezone near midnight", async () => {
  vi.stubEnv("TZ", "Pacific/Honolulu");
  expect(Intl.DateTimeFormat().resolvedOptions().timeZone).toBe("Pacific/Honolulu");
  window.history.pushState(null, "", "/cost?range=week");
  const h = createHarness();
  h.client.now = () => "2026-12-24T17:30:00Z";
  const actual = h.client.usageSummary.bind(h.client);
  const requests: { by: import("@/lib/studio-client").UsageGroup; from?: string; to?: string }[] = [];
  vi.spyOn(h.client, "usageSummary").mockImplementation((id, options) => {
    requests.push(options);
    return actual(id, options);
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByLabelText("Group by");
  await vi.waitFor(() => expect(requests.some((request) => request.from !== undefined)).toBe(true));
  expect(requests[0].from).toBeUndefined();
  expect(requests[0].to).toBeUndefined();
  expect(requests.find((request) => request.by === "stage" && request.from)).toMatchObject({
    from: "2026-12-19",
    to: "2026-12-25",
  });
  vi.unstubAllEnvs();
});

it("renders Ask Manager calls without stage metadata or a link", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "usageCalls").mockResolvedValue({
    items: [
      {
        source: "ask_manager",
        recordId: "ask-call",
        projectId: null,
        requestId: null,
        requestKey: null,
        taskKey: null,
        stageId: null,
        attemptId: null,
        generation: null,
        cli: null,
        provider: "simulated",
        model: "cheap-model",
        observedAt: "2026-12-23T08:00:00Z",
        input: 10,
        cacheRead: null,
        cacheWrite: null,
        output: 5,
        complete: true,
        cost: null,
        currency: null,
        reservationStatus: "settled",
      },
    ],
    nextCursor: null,
  });
  render(
    <LocaleProvider>
      <CostCalls
        client={h.client}
        projectId={h.projectId}
        by="model"
        keyValue="cheap-model"
        timezone="Asia/Ho_Chi_Minh"
      />
    </LocaleProvider>,
  );
  const row = await screen.findByText("Ask Manager");
  expect(row.parentElement).toHaveTextContent("Question");
  expect(row.parentElement).toHaveTextContent("cheap-model");
  expect(row.parentElement).not.toHaveTextContent("Whole request");
  expect(
    Array.from(row.parentElement!.children)
      .slice(1, 4)
      .map((child) => child.textContent),
  ).toEqual(["Ask Manager", "Question", "cheap-model"]);
  expect(within(row.parentElement!).queryByRole("link")).not.toBeInTheDocument();
});

it("labels Ask Manager groups consistently", async () => {
  const { fixtureSummary } = await import("@/lib/fixture/usage");
  const h = createHarness();
  const all = await h.client.allUsageSummary({ by: "cli" });
  expect(all.items.find((row) => row.key === "ask-manager")?.label).toBe("Ask Manager");
  expect(fixtureSummary(await h.client.snapshot(h.projectId), { by: "stage" }).items).not.toContainEqual(
    expect.objectContaining({ key: "ask-manager" }),
  );
});

it("keeps cost filters while switching tabs", async () => {
  window.history.pushState(null, "", "/cost?project=fixture-workspace&scope=project&by=model&range=all");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByLabelText("Group by");
  fireEvent.mouseDown(screen.getByRole("tab", { name: /Reconciliation/ }), { button: 0 });
  expect(window.location.search).toContain("tab=reconciliation");
  fireEvent.change(screen.getByLabelText("Range"), { target: { value: "month" } });
  expect(window.location.search).toContain("tab=reconciliation");
  fireEvent.change(await screen.findByLabelText("Range"), { target: { value: "all" } });
  for (const value of ["project=fixture-workspace", "scope=project", "by=model", "range=all"])
    expect(window.location.search).toContain(value);
  fireEvent.mouseDown(screen.getByRole("tab", { name: /Budget and usage/ }), { button: 0 });
  fireEvent.change(await screen.findByLabelText("Group by"), { target: { value: "day" } });
  fireEvent.mouseDown(screen.getByRole("tab", { name: /Reconciliation/ }), { button: 0 });
  expect(window.location.search).toContain("by=day");
  expect(window.location.search).toContain("tab=reconciliation");
});

it.each([
  [{ requests: 0, tokens: null, perRequest: null, missingCalls: 0 }, ["No request was merged in this range"]],
  [
    { requests: 3, tokens: 36_000, perRequest: 12_000, missingCalls: 0 },
    ["12,000", "Merged in this range: 3. Counts everything they used from start to finish."],
  ],
  [{ requests: 2, tokens: 17, perRequest: 8, missingCalls: 1 }, ["at least 8", /1 incomplete calls/]],
  [{ requests: 1, tokens: null, perRequest: null, missingCalls: 1 }, ["Unknown", /1 incomplete calls/]],
])(
  "shows tokens per merged request, also when nothing was called in the range: %o",
  async (merged, texts) => {
    window.history.pushState(null, "", "/cost");
    const h = createHarness();
    const empty = await h.client.usageSummary(h.projectId, { by: "stage", from: "9999-01-01" });
    h.client.usageSummary = async () => ({ ...empty, merged });
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <Cost />
        </StudioProvider>
      </LocaleProvider>,
    );
    const card = (await screen.findByRole("heading", { name: "Tokens per merged request" })).closest(
      "section",
    )!;
    for (const text of texts) expect(within(card).getByText(text)).toBeVisible();
  },
);

it("counts the whole life of the merged sample requests", async () => {
  const h = createHarness();
  const snapshot = structuredClone(await h.client.snapshot(h.projectId));
  expect(fixtureSummary(snapshot, { by: "stage" }).merged.requests).toBe(0);
  const request = snapshot.requests.find((item) => item.data.key === "REQ-071")!;
  request.data.status = "merged";
  const known = fixtureSummary(snapshot, { by: "request" }).items.find(
    (item) => item.key === request.data.request_id,
  )!;
  expect(known.spent).toBeGreaterThan(0);
  expect(fixtureSummary(snapshot, { by: "stage" }).merged).toMatchObject({
    requests: 1,
    tokens: known.spent,
    perRequest: known.spent,
  });
  expect(fixtureSummary(snapshot, { by: "stage", from: "9999-01-01" }).merged.requests).toBe(0);
});

it.each([
  ["en", "Manager fixing errors"],
  ["vi", "Manager xử lý lỗi"],
])("labels manager usage in %s", async (locale, label) => {
  localStorage.setItem("aegisflow.locale", locale);
  window.history.pushState(null, "", "/cost?range=all");
  const h = createHarness();
  const summary = await h.client.usageSummary(h.projectId, { by: "stage" });
  const row = { ...summary.total, key: "manager", label: "manager", spent: 123 };
  h.client.usageSummary = async () => ({ ...summary, items: [row] });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Cost />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(label)).toBeVisible();
  localStorage.removeItem("aegisflow.locale");
});
