import { render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createFixtureClient } from "@/lib/fixture/fixture-client";
import { Overview } from "./overview";

afterEach(() => localStorage.clear());

it("shows a status for the current pipeline step", async () => {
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
  await screen.findByRole("heading", { name: "Pipeline" });
  expect(document.querySelector('[aria-current="step"]')).toHaveTextContent(
    /running|queued|succeeded|waiting|failed|blocked/i,
  );
  expect(screen.getByRole("heading", { name: "Pipeline" }).closest("section")).toContainElement(
    screen.getByRole("region", { name: "Command log" }),
  );
  expect(screen.getByRole("region", { name: "Pipeline" }).querySelectorAll("li").length).toBeLessThanOrEqual(
    6,
  );
  expect(screen.getByText(/Step \d+ of \d+/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "New request" })).toHaveAttribute("href", "/requests?new=1");
});

it("shows the selected request in the pipeline", async () => {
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
  const selector = await screen.findByRole("combobox", { name: "Select request" });
  const options = selector.querySelectorAll("option");
  expect(options.length).toBeGreaterThan(1);
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.change(selector, { target: { value: options[1].value } });
  expect(selector).toHaveValue(options[1].value);
  expect(screen.getByRole("region", { name: "Pipeline" })).toBeInTheDocument();
});

it.each(["REQ-071", "REQ-072", "REQ-074", "REQ-077", "REQ-078"])(
  "renders registry order for %s",
  async (key) => {
    const { createHarness } = await import("@/lib/fixture/test-harness");
    const { stageLabel } = await import("@/lib/registry");
    const fixture = createHarness();
    const snapshot = await fixture.client.snapshot(fixture.projectId);
    const target = snapshot.requests.find((r) => r.data.key === key);
    expect(target).toBeDefined();
    if (!target) return;
    const modified = {
      ...snapshot,
      requests: [{ ...target, data: { ...target.data, status: "running" as const } }],
    };
    const client = { ...fixture.client, snapshot: async () => modified, subscribe: () => () => {} };
    const view = render(
      <LocaleProvider>
        <StudioProvider client={client}>
          <Overview />
        </StudioProvider>
      </LocaleProvider>,
    );
    const region = await screen.findByRole("region", { name: "Pipeline" });
    let position = -1;
    const eligible = target.steps.filter((step) => !step.skipped);
    const current = target.steps.slice(0, target.cursor).filter((step) => !step.skipped).length;
    const start = Math.max(0, Math.min(current - 2, eligible.length - 6));
    for (const step of eligible.slice(start, start + 6)) {
      const next = (region.textContent ?? "").indexOf(stageLabel(step.stageId, "en"), position + 1);
      expect(next).toBeGreaterThan(position);
      position = next;
    }
    expect(screen.getByText(/Step \d+ of \d+/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "View full trace" })).toHaveAttribute("href", `/runs/${key}`);
    view.unmount();
  },
);

it("groups task steps and distinguishes task and request verification", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const fixture = createHarness();
  const snapshot = await fixture.client.snapshot(fixture.projectId);
  const target = snapshot.requests.find((r) => r.data.key === "REQ-071");
  expect(target).toBeDefined();
  if (!target) return;
  const requestVerify = target.steps.findIndex((s) => s.stageId === "verify" && s.scope === "request");
  const modified = {
    ...snapshot,
    requests: [{ ...target, cursor: requestVerify, data: { ...target.data, status: "running" as const } }],
  };
  const client = { ...fixture.client, snapshot: async () => modified, subscribe: () => () => {} };
  const view = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("region", { name: "Pipeline" });
  expect(screen.getAllByRole("listitem", { name: /Verify · TASK-/ }).length).toBeGreaterThan(0);
  expect(screen.getByRole("listitem", { name: "Verify · Request" })).toHaveTextContent("Queued · Request");
  view.unmount();
});

it("leaves skipped steps to the full trace and shows partial usage in Vietnamese", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const fixture = createHarness();
  const snapshot = await fixture.client.snapshot(fixture.projectId);
  const target = snapshot.requests.find((r) => r.data.key === "REQ-071");
  expect(target).toBeDefined();
  if (!target) return;
  const partial = snapshot.attempts
    .flatMap((attempt) => attempt.usage ?? [])
    .find((usage) => usage.total_status === "partial");
  expect(partial).toBeDefined();
  if (!partial) return;
  const modified = {
    ...snapshot,
    attempts: snapshot.attempts.map((attempt) => ({ ...attempt, usage: [partial] })),
    requests: [{ ...target, data: { ...target.data, status: "running" as const } }],
  };
  const client = { ...fixture.client, snapshot: async () => modified, subscribe: () => () => {} };
  const view = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("region", { name: "Tiến trình" });
  const { stageLabel } = await import("@/lib/registry");
  const skipped = target.steps.filter((step) => step.skipped);
  expect(skipped.length).toBeGreaterThan(0);
  for (const step of skipped)
    expect(
      screen.queryByRole("listitem", { name: new RegExp(`^${stageLabel(step.stageId, "vi")} · Yêu cầu$`) }),
    ).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Xem toàn bộ nhật ký" })).toHaveAttribute("href", "/runs/REQ-071");
  expect(screen.getAllByText(/Ít nhất/).length).toBeGreaterThan(0);
  view.unmount();
  localStorage.clear();
});

it("shows a running command without a result", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const fixture = createHarness();
  const snapshot = await fixture.client.snapshot(fixture.projectId);
  const target = snapshot.requests.find((r) => r.data.key === "REQ-071");
  expect(target).toBeDefined();
  if (!target) return;
  const run = snapshot.stageRuns.find((r) => r.data.request_id === target.data.request_id);
  const attempt = snapshot.attempts.find((a) => a.data.stage_run_id === run?.data.stage_run_id);
  expect(attempt).toBeDefined();
  if (!attempt) return;
  const modified = {
    ...snapshot,
    requests: [{ ...target, data: { ...target.data, status: "running" as const } }],
    attempts: snapshot.attempts.map((a) =>
      a === attempt
        ? {
            ...a,
            endedAt: null,
            commands: [{ command: "check project", result: null, exitCode: null, durationSeconds: null }],
          }
        : a,
    ),
  };
  const client = { ...fixture.client, snapshot: async () => modified, subscribe: () => () => {} };
  const view = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("check project");
  expect(screen.getByText("Still running")).toBeInTheDocument();
  view.unmount();
});

it("animates only a running step and says when nothing has run yet", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const fixture = createHarness();
  const snapshot = await fixture.client.snapshot(fixture.projectId);
  const target = snapshot.requests.find((r) => r.data.key === "REQ-071")!;
  const show = (status: "running" | "blocked") => {
    const modified = {
      ...snapshot,
      requests: [{ ...target, data: { ...target.data, status: "running" as const } }],
      stageRuns: snapshot.stageRuns.map((run) =>
        run.data.request_id === target.data.request_id ? { ...run, data: { ...run.data, status } } : run,
      ),
      attempts: [],
    };
    return render(
      <LocaleProvider>
        <StudioProvider
          client={{ ...fixture.client, snapshot: async () => modified, subscribe: () => () => {} } as never}
        >
          <Overview />
        </StudioProvider>
      </LocaleProvider>,
    );
  };
  const running = show("running");
  await screen.findByText("This step has not run a command yet");
  expect(document.querySelector("[data-running]")).toBeInTheDocument();
  running.unmount();
  const blocked = show("blocked");
  await screen.findByRole("heading", { name: "Pipeline" });
  expect(document.querySelector("[data-running]")).not.toBeInTheDocument();
  blocked.unmount();
});

it("limits the command log to the newest entries", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { within } = await import("@testing-library/react");
  const fixture = createHarness();
  const snapshot = await fixture.client.snapshot(fixture.projectId);
  const target = snapshot.requests.find((r) => r.data.key === "REQ-071");
  expect(target).toBeDefined();
  if (!target) return;
  const run = snapshot.stageRuns.find((r) => r.data.request_id === target.data.request_id);
  const attempt = snapshot.attempts.find((a) => a.data.stage_run_id === run?.data.stage_run_id);
  expect(attempt).toBeDefined();
  if (!attempt) return;
  const commands = Array.from({ length: 10 }, (_, index) => ({
    command: `command ${index}`,
    result: "ok",
    exitCode: 0,
    durationSeconds: 1,
  }));
  const modified = {
    ...snapshot,
    requests: [{ ...target, data: { ...target.data, status: "running" as const } }],
    attempts: [{ ...attempt, commands }],
  };
  const client = { ...fixture.client, snapshot: async () => modified, subscribe: () => () => {} };
  const view = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Overview />
      </StudioProvider>
    </LocaleProvider>,
  );
  const region = await screen.findByRole("region", { name: "Command log" });
  const table = within(region).getByRole("table");
  const rows = within(table).getAllByRole("row");
  const headers = within(table)
    .getAllByRole("columnheader")
    .slice(1)
    .map((h) => h.textContent);
  for (const row of rows.slice(1))
    expect(
      Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
    ).toEqual(headers);
  expect(rows).toHaveLength(7);
  expect(rows[1]).toHaveTextContent("command 9");
  expect(rows[3]).toHaveTextContent("command 7");
  expect(rows[1]).toHaveTextContent("Exit code 0");
  view.unmount();
});
