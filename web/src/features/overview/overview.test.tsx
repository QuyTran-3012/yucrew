import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createFixtureClient } from "@/lib/fixture/fixture-client";
import { Overview } from "./overview";

it("shows the approval queue and the pipeline from the current snapshot", async () => {
  const values = new Map<string, string>();
  const client = createFixtureClient({
    storage: {
      getItem: (key) => values.get(key) ?? null,
      setItem: (key, value) => {
        values.set(key, value);
      },
    },
    locks: { request: async (_name, callback) => callback() },
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => true,
    onStorage: () => () => {},
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: "Approval queue" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Pipeline" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "New request" })).toHaveAttribute("href", "/requests?new=1");
});

it("shows queue revisions, issue evidence and fleet details", async () => {
  const values = new Map<string, string>();
  const client = createFixtureClient({
    storage: {
      getItem: (key) => values.get(key) ?? null,
      setItem: (key, value) => {
        values.set(key, value);
      },
    },
    locks: { request: async (_name, callback) => callback() },
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => true,
    onStorage: () => () => {},
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("link", { name: /REQ-071.*v\d/ })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Security block.*REQ-073/ })).toHaveAttribute(
    "href",
    expect.stringContaining("/approvals/"),
  );
  expect(screen.getByText(/REQ-075 · History/)).toBeInTheDocument();
  expect(screen.getByText("High")).toBeInTheDocument();
  expect(await screen.findByRole("columnheader", { name: "Tokens, 24 hours" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Agent fleet" })).toHaveAttribute("href", "/fleet");
  expect(screen.getByRole("link", { name: /PR · REQ-073/ })).toBeInTheDocument();
  expect(screen.getByText("Does not run stages")).toBeInTheDocument();
  const queue = screen.getByRole("heading", { name: "Approval queue" }).closest("section");
  const keys = [...(queue?.querySelectorAll("a") ?? [])]
    .map((link) => link.textContent?.match(/REQ-\d{3}/)?.[0])
    .filter((key): key is string => key !== undefined);
  expect(keys).toEqual(["REQ-071", "REQ-073", "REQ-074", "REQ-075", "REQ-078"]);
});

it("updates the waiting count and queue after approval", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { waitFor, within } = await import("@testing-library/react");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-071");
  const gate = snapshot.gates.find((g) => g.requestId === request?.data.request_id && g.state === "pending");
  if (!gate) throw new Error("missing fixture gate");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  const heading = await screen.findByRole("heading", { name: "Waiting on you" });
  const section = heading.closest("section");
  if (!section) throw new Error("missing section");
  expect(within(section).getByRole("link")).toHaveTextContent(
    String(snapshot.gates.filter((g) => g.state === "pending" && !g.closedAt).length),
  );
  expect(
    await h.client.decide({
      projectId: h.projectId,
      requestId: gate.requestId,
      gateRunId: gate.gateRunId,
      gate: gate.gate,
      revision: gate.revision,
      etag: gate.etag,
      digest: gate.digest,
      decision: "approve",
      idempotencyKey: "test-approval",
    }),
  ).toMatchObject({ kind: "recorded" });
  await waitFor(() => expect(within(section).getByRole("link")).toHaveTextContent("4"));
  expect(screen.queryByRole("link", { name: /REQ-071.*v\d/ })).not.toBeInTheDocument();
  expect(screen.getByText(/4 waiting approvals/)).toBeInTheDocument();
});

it("shows one action in an empty project", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const h = createHarness({ scenario: "empty" });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("There are no requests in this project yet.")).toBeInTheDocument();
  expect(screen.getAllByRole("link", { name: "New request" })).toHaveLength(1);
});

it("translates manager decisions into Vietnamese", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  localStorage.setItem("aegisflow.locale", "vi");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Phát hiện mức cao chưa kiểm tra phạm vi workspace/)).toBeInTheDocument();
  expect(screen.getAllByText(/Còn \d+ lần thử lại/).length).toBeGreaterThan(0);
  localStorage.removeItem("aegisflow.locale");
});

it("presents first-pass success as a percentage with its count separately", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { within } = await import("@testing-library/react");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  const heading = await screen.findByRole("heading", { name: "First-pass success" });
  const section = heading.closest("section");
  if (!section) throw new Error("missing KPI");
  expect(within(section).getByText(/^67%$/)).toBeInTheDocument();
  expect(within(section).getByText("2 of 3")).toBeInTheDocument();
});

it("shows fleet pass rates with their counts", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { within } = await import("@testing-library/react");
  const h = createHarness();
  const fleet = await h.client.fleet(h.projectId);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  const table = await screen.findByRole("region", { name: "Agent fleet" });
  expect(within(table).getAllByText("No data").length).toBeGreaterThan(0);
  expect(fleet.rows.some((row) => row.current.rate === null)).toBe(true);
});

it("counts quota waits separately and filters routing decisions before choosing five", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const h = createHarness();
  const original = h.client.snapshot;
  h.client.snapshot = async (projectId) => {
    const snapshot = await original(projectId);
    const existing = snapshot.managerDecisions[0];
    snapshot.managerDecisions = [
      { ...existing, code: "older_visible", at: "2020-01-01T00:00:00Z" },
      ...Array.from({ length: 5 }, (_, i) => ({
        ...existing,
        code: "route_chosen",
        at: `2020-01-0${i + 2}T00:00:00Z`,
      })),
    ];
    return snapshot;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Waiting for quota: 1/)).toBeInTheDocument();
  expect(screen.getByText("older_visible")).toBeInTheDocument();
  expect(screen.queryByText("route_chosen")).not.toBeInTheDocument();
  const queue = screen.getByRole("heading", { name: "Approval queue" }).closest("section");
  expect(queue).not.toHaveTextContent("REQ-079");
});

it("does not show a quota line when no requests wait", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const h = createHarness();
  const original = h.client.snapshot;
  h.client.snapshot = async (id) => {
    const snapshot = await original(id);
    snapshot.requests.forEach((request) => {
      request.quotaWait = null;
    });
    return snapshot;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "Approval queue" });
  expect(screen.queryByText(/Waiting for quota:/)).not.toBeInTheDocument();
});

it("shows the newest manager decisions even when input is unordered", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const h = createHarness();
  const original = h.client.snapshot;
  h.client.snapshot = async (projectId) => {
    const snapshot = await original(projectId);
    const existing = snapshot.managerDecisions[0];
    snapshot.managerDecisions = Array.from({ length: 6 }, (_, i) => ({
      ...existing,
      code: `decision_${i}`,
      at: `2020-01-0${6 - i}T00:00:00Z`,
    }));
    return snapshot;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("decision_0")).toBeInTheDocument();
  expect(screen.queryByText("decision_5")).not.toBeInTheDocument();
});

it("shows an unavailable agent version on Overview", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const h = createHarness({ agentVersionState: "snapshot_incompatible" });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByText(
      "The active agent version cannot run with this version of YuCrew. New requests will be blocked.",
    ),
  ).toBeVisible();
});

it("does not show the version notice when the version is usable", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "Approval queue" });
  expect(screen.queryByText(/active agent version cannot run/)).not.toBeInTheDocument();
});
