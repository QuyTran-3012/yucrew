import { render, screen, fireEvent, within, waitFor } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { StudioProvider, useStudio } from "@/lib/studio-provider";
import { useProjectLink } from "@/lib/use-project-link";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Manager } from "./manager";

it("shows portfolio projects and owner queue from the fixture", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("table", { name: "Projects" })).toBeInTheDocument();
  expect(screen.getByRole("table", { name: "Waiting for you" })).toBeInTheDocument();
  for (const name of ["Projects", "Waiting for you"]) {
    const table = screen.getByRole("table", { name });
    const headers = within(table)
      .getAllByRole("columnheader")
      .slice(1)
      .map((h) => h.textContent);
    for (const row of within(table).getAllByRole("row").slice(1))
      expect(
        Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
      ).toEqual(headers);
  }
  expect(screen.getByLabelText("Period")).toBeInTheDocument();
  expect(screen.getByText(/Not recorded \/ No limit/)).toBeInTheDocument();
});

it("shows waiting kinds, links, counts and project values", async () => {
  const h = createHarness({ allProjects: true });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  const queue = await screen.findByRole("table", { name: "Waiting for you" });
  for (const text of [
    "Plan approval",
    "Design approval",
    "PR approval",
    "Blocked",
    "Failed",
    "Dependency cancelled",
  ])
    expect(within(queue).getByText(new RegExp(text))).toBeInTheDocument();
  expect(within(queue).getByRole("link", { name: /REQ-0/ })).toHaveAttribute(
    "href",
    "/approvals/gate-0?project=fixture-workspace",
  );
  expect(within(queue).getByRole("link", { name: /REQ-3/ })).toHaveAttribute(
    "href",
    "/requests/REQ-3?project=fixture-sandbox",
  );
  expect(screen.getByText("Planning: 2")).toBeInTheDocument();
  expect(screen.getByText("1 not shown")).toBeInTheDocument();
  expect(screen.getByText(/and 2 more/)).toBeInTheDocument();
  expect(screen.getByText("0 / 1,000")).toBeInTheDocument();
});

it("restores period from the URL", async () => {
  window.history.pushState(null, "", "/manager?period=7d");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByLabelText("Period")).toHaveValue("7d");
  fireEvent.change(screen.getByLabelText("Period"), { target: { value: "30d" } });
  expect(window.location.search).toContain("period=30d");
  window.history.pushState(null, "", "/manager?period=24h");
  fireEvent.popState(window);
  expect(screen.getByLabelText("Period")).toHaveValue("24h");
});

it("keeps a previous answer when refresh fails", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("table", { name: "Projects" });
  h.client.portfolio = async () => {
    throw new Error("offline");
  };
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Showing the last answer");
  expect(screen.getByRole("table", { name: "Projects" })).toBeInTheDocument();
});

it("ignores an older response after changing period", async () => {
  window.history.pushState(null, "", "/manager");
  const h = createHarness();
  const original = h.client.portfolio;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("table", { name: "Projects" });
  let resolveOld: ((value: Awaited<ReturnType<typeof original>>) => void) | undefined;
  h.client.portfolio = () =>
    new Promise((resolve) => {
      resolveOld = resolve;
    });
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() => expect(resolveOld).toBeDefined());
  h.client.portfolio = original;
  fireEvent.change(screen.getByLabelText("Period"), { target: { value: "7d" } });
  await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
  const old = await original(new Date().toISOString());
  old.projects[0].name = "Obsolete";
  resolveOld?.(old);
  await waitFor(() => expect(screen.queryByText("Obsolete")).not.toBeInTheDocument());
});

it("shows initial errors, empty data and unknown codes", async () => {
  const h = createHarness();
  h.client.portfolio = async () => {
    throw new Error("offline");
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load");
  expect(screen.queryByRole("table", { name: "Projects" })).not.toBeInTheDocument();
  h.client.portfolio = async (since) => ({
    agentVersionState: "ok",
    projects: [],
    waitingForOwner: { items: [], total: 0 },
    digest: { since, until: since, entries: [{ code: "future_code", count: null, sources: [] }] },
  });
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await screen.findAllByText("Nothing to do.")).toHaveLength(2);
  expect(screen.getByText(/future_code/)).toBeInTheDocument();
});

it("shows unrecognized reasons and untrusted titles as text", async () => {
  const h = createHarness();
  const original = h.client.portfolio;
  h.client.portfolio = async (since) => {
    const data = await original(since);
    data.waitingForOwner.items[0].reason = "future_reason";
    data.waitingForOwner.items[0].title = "<img src=x>";
    return data;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/future_reason/)).toBeInTheDocument();
  expect(screen.getByText(/<img src=x>/)).toBeInTheDocument();
  expect(document.querySelector("img[src=x]")).not.toBeInTheDocument();
});

it("opens a link of another project in that project", async () => {
  window.history.pushState(null, "", "/requests/REQ-3");
  const h = createHarness({ allProjects: true });
  window.history.replaceState(null, "", `/requests/REQ-3?project=${h.foreignProjectId}`);
  function Target() {
    useProjectLink();
    return <p>{`current ${useStudio().projectId}`}</p>;
  }
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Target />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(`current ${h.foreignProjectId}`)).toBeInTheDocument();
  expect(window.location.search).toBe("");
});

it("shows quota waits separately for each project", async () => {
  const h = createHarness();
  const original = h.client.portfolio;
  h.client.portfolio = async (since) => {
    const data = await original(since);
    data.projects[0].waitingQuota = 2;
    data.projects[0].nextQuotaTryAt = "2000-01-01T00:00:00Z";
    data.projects[1].waitingQuota = 1;
    data.projects[1].nextQuotaTryAt = "2000-01-01T00:00:00Z";
    return data;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Waiting for quota: 2/)).toHaveTextContent("any moment now");
  expect(screen.getByText(/Waiting for quota: 1/)).toBeInTheDocument();
});

it("keeps portfolio available when health fails and retries health independently", async () => {
  const h = createHarness();
  const original = h.client.systemHealth;
  h.client.systemHealth = async () => {
    throw new Error("offline");
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Could not load system status.", { exact: false })).toBeInTheDocument();
  expect(await screen.findByRole("table", { name: "Projects" })).toBeInTheDocument();
  h.client.systemHealth = original;
  fireEvent.click(screen.getByRole("button", { name: "Retry system status" }));
  expect(await screen.findByRole("table", { name: "System status" })).toBeInTheDocument();
});

it("keeps health available when portfolio fails and retries portfolio", async () => {
  const h = createHarness();
  const original = h.client.portfolio;
  h.client.portfolio = async () => {
    throw new Error("offline");
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("table", { name: "System status" })).toBeInTheDocument();
  expect(await screen.findByText("Could not load the portfolio.", { exact: false })).toBeInTheDocument();
  h.client.portfolio = original;
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await screen.findByRole("table", { name: "Projects" })).toBeInTheDocument();
});

it("sorts health groups and counts their states", async () => {
  const h = createHarness();
  const original = h.client.systemHealth;
  h.client.systemHealth = async () => {
    const data = await original();
    const group = data.groups[0];
    data.groups = [
      { ...group, id: "workflow", state: "ok" },
      { ...group, id: "approvals", state: "no_data", reasonCode: "source_unavailable" },
      { ...group, id: "cost", state: "attention" },
      { ...group, id: "github", state: "down" },
    ];
    return data;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  const table = await screen.findByRole("table", { name: "System status" });
  const rows = within(table).getAllByRole("row").slice(1);
  const headers = within(table)
    .getAllByRole("columnheader")
    .slice(1)
    .map((h) => h.textContent);
  for (const row of rows)
    expect(
      Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
    ).toEqual(headers);
  expect(rows.map((row) => within(row).getAllByRole("cell")[0].textContent)).toEqual([
    "GitHub",
    "Cost",
    "Approvals",
    "Workflow",
  ]);
  expect(within(rows[2]).getByText("No data")).toBeInTheDocument();
  const header = screen.getByRole("heading", { name: "System status" }).parentElement!;
  for (const label of ["Down", "Needs attention", "No data", "OK"]) {
    expect(within(header).getByText(label).parentElement).toHaveTextContent(`${label} 1`);
  }
});

it("shows five decisions with project-scoped trace links and view-only limits", async () => {
  const h = createHarness();
  const original = h.client.systemHealth;
  h.client.systemHealth = async () => {
    const data = await original();
    data.decisions = Array.from({ length: 6 }, (_, i) => ({
      at: "2026-01-01T00:00:00Z",
      projectId: "p1",
      projectName: "Alpha",
      requestId: "r1",
      requestKey: `REQ-${i}`,
      code: "verification_retry",
      action: "future_action",
      rule: null,
      stageRunId: i === 0 ? "run-1" : null,
    }));
    data.limits.projectDayTokensMin = 100;
    data.limits.projectDayTokensMax = 200;
    return data;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  const table = await screen.findByRole("table", { name: "Recent decisions" });
  expect(within(table).getAllByRole("row")).toHaveLength(6);
  expect(within(table).getAllByText("Repair and retest", { selector: "td" })).toHaveLength(5);
  const traceLinks = within(table).getAllByRole("link", { name: "Open Run Trace" });
  expect(traceLinks).toHaveLength(1);
  expect(traceLinks[0]).toHaveAttribute("href", "/runs/REQ-0?project=p1");
  const requestLink = within(table).getAllByRole("link", { name: "Open request" })[0];
  expect(requestLink).toHaveAttribute("href", "/requests/REQ-1?project=p1");
  expect(screen.getByText("100 – 200")).toBeInTheDocument();
  expect(screen.getByText("View only")).toBeInTheDocument();
});

const askMock = vi.hoisted(() => ({ openAsk: vi.fn(), enabled: false }));
vi.mock("@/features/ask-manager/ask-provider", () => ({
  useOptionalAsk: () => (askMock.enabled ? { openAsk: askMock.openAsk } : null),
}));

it("opens the summary and only explains unhealthy groups", async () => {
  askMock.enabled = true;
  const h = createHarness();
  const health = await h.client.systemHealth();
  const group = health.groups[0];
  vi.spyOn(h.client, "systemHealth").mockResolvedValue({
    ...health,
    groups: [
      { ...group, id: "workflow", state: "ok" },
      { ...group, id: "cost", state: "attention" },
      { ...group, id: "github", state: "down" },
    ],
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Summarize today" }));
  expect(askMock.openAsk).toHaveBeenLastCalledWith({
    projectId: null,
    ask: { kind: "chat", screen: "manager", text: "Summarize today" },
  });
  const buttons = await screen.findAllByRole("button", { name: /Explain this error:/ });
  expect(buttons).toHaveLength(2);
  fireEvent.click(buttons[0]);
  const name = buttons[0].getAttribute("aria-label");
  expect(askMock.openAsk).toHaveBeenLastCalledWith({
    projectId: null,
    ask: { kind: "explain", screen: "manager", text: name },
  });
  askMock.enabled = false;
});
it.each([
  ["manager_question", "What should happen next?"],
  ["manager_no_choice", "The Manager needs your decision."],
  ["manager_case_stopped", "The Manager reached its limit."],
])("explains the Manager reason %s in the owner queue", async (code, words) => {
  const h = createHarness();
  const original = h.client.portfolio;
  h.client.portfolio = async (since) => {
    const data = await original(since);
    data.waitingForOwner.items[0].reason = code;
    return data;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(new RegExp(words.replace(/[.?]/g, "\\$&")))).toBeInTheDocument();
});
it("explains a Manager question in Vietnamese in the owner queue", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const h = createHarness();
  const original = h.client.portfolio;
  h.client.portfolio = async (since) => {
    const data = await original(since);
    data.waitingForOwner.items[0].reason = "manager_question";
    return data;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Manager />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Bạn muốn xử lý tiếp thế nào\?/)).toBeVisible();
  localStorage.clear();
});
