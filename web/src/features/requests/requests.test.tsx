import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createFixtureClient } from "@/lib/fixture/fixture-client";
import { RequestList } from "./request-list";

// Hộp "New request" đọc `?new=1` trên địa chỉ, nên không để địa chỉ của ca trước lọt sang ca sau.
afterEach(() => window.history.replaceState(null, "", "/"));

it("focuses the first invalid field when creating a request", async () => {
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
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  fireEvent.click(screen.getByRole("button", { name: "Create request" }));
  expect(screen.getByLabelText("Title")).toHaveFocus();
  expect(screen.getByText("Enter a title.")).toBeInTheDocument();
});

it("clears the approved baseline when UI is unticked", async () => {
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
  const create = vi.spyOn(client, "createRequest");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Example" } });
  fireEvent.click(screen.getByRole("radio", { name: /Small change/ }));
  fireEvent.click(screen.getByLabelText("Touches UI"));
  fireEvent.click(screen.getByLabelText("Approved design exists"));
  fireEvent.click(screen.getByLabelText("Touches UI"));
  fireEvent.click(screen.getByRole("button", { name: "Create request" }));
  expect(create).toHaveBeenCalledWith(
    expect.objectContaining({ touchesUi: false, hasApprovedBaseline: false }),
  );
});

it("asks for confirmation before cancelling a request", async () => {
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
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Cancel request" }));
  expect(screen.getByRole("dialog")).toHaveTextContent("REQ-071");
  expect(screen.getByRole("dialog")).toHaveTextContent("cannot be resumed");
  fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  expect(await screen.findByText("Recorded.")).toBeInTheDocument();
});

it("returns focus to the new request button when a deep-linked form closes", async () => {
  window.history.replaceState(null, "", "/requests?new=1");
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
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "New request" })).toHaveFocus());
  expect(window.location.search).not.toContain("new=");
});

it("shows the current acceptance text and expected result with the plan", async () => {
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
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/HTML remains text/)).toBeInTheDocument();
  expect(screen.getAllByText(/Imported titles render as literal text/).length).toBeGreaterThan(1);
});

it("shows workflow gates from the registry", async () => {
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
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  expect(screen.getByRole("radio", { name: /Small change/ }).closest("label")).toHaveTextContent("Gate plan");
  // Workflow sinh từ template chỉ mở được khi tạo project.
  expect(screen.queryByRole("radio", { name: /Scaffold/ })).toBeNull();
  expect(screen.getAllByRole("radio")).toHaveLength(5);
});

it("locks both creation actions while a command is pending", async () => {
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
  vi.spyOn(client, "createRequest").mockResolvedValue({ kind: "pending", statusUrl: "/commands/1" });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Example" } });
  fireEvent.click(screen.getByRole("radio", { name: /Small change/ }));
  fireEvent.click(screen.getByRole("button", { name: "Create request" }));
  expect(await screen.findByText("Pending.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Create request" })).toBeDisabled();
});

it("retries an unknown creation with the same intent and key", async () => {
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
  const original = client.createRequest.bind(client);
  const create = vi.spyOn(client, "createRequest").mockImplementationOnce(async (input) => {
    await original(input);
    throw new Error("lost");
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Example" } });
  fireEvent.click(screen.getByRole("radio", { name: /Small change/ }));
  fireEvent.click(screen.getByRole("button", { name: "Create request" }));
  await screen.findByText("Result unknown, check again.");
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Changed" } });
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  expect(create.mock.calls[1][0]).toEqual(create.mock.calls[0][0]);
});

it("explains that the simulation is blocked by the pending approval", async () => {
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
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("button", { name: "Simulate next step" })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
  expect(screen.getByText(/Waiting for approval/i)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "View pending approval" })).toBeInTheDocument();
});

it("shows the revision and decision in approval history", async () => {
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
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const history = (await screen.findByRole("heading", { name: "Approvals history" })).parentElement;
  expect(history).toHaveTextContent("Revision");
  expect(history?.querySelector("a")).toHaveAttribute("href", expect.stringContaining("/approvals/"));
});

it("describes changes between plan revisions", async () => {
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
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const section = (await screen.findByRole("heading", { name: "Versions" })).parentElement;
  expect(section).toHaveTextContent("Added");
  expect(section).toHaveTextContent("TASK-");
});

it.each([
  ["Small change", "plan"],
  ["Feature", "intake"],
  ["UI feature", "intake"],
  ["Bugfix", "intake"],
  ["Refactor", "intake"],
])("creates %s with one plan gate and the correct trace", async (workflowName, expectedStage) => {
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
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "New workflow example" } });
  fireEvent.click(screen.getByRole("radio", { name: new RegExp(`^${workflowName}Possible`) }));
  if (workflowName === "UI feature") expect(screen.getByLabelText("Touches UI")).toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "Create request" }));
  await waitFor(async () => {
    const snapshot = await client.snapshot("fixture-workspace");
    const request = snapshot.requests.find((r) => r.title === "New workflow example");
    expect(request).toBeDefined();
    const gates = snapshot.gates.filter(
      (g) => g.requestId === request?.data.request_id && g.state === "pending",
    );
    expect(gates).toHaveLength(1);
    expect(gates[0].gate).toBe("plan");
    const stages = snapshot.stageRuns
      .filter((run) => run.data.request_id === request?.data.request_id)
      .map((run) => run.data.stage_id);
    expect(stages.slice(0, 2)).toEqual(["context_pack", expectedStage]);
  });
});

it("saves a draft without a gate and opens one plan gate on submission", async () => {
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
  const { unmount } = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Draft example" } });
  fireEvent.click(screen.getByRole("radio", { name: /Small change/ }));
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(async () =>
    expect(
      (await client.snapshot("fixture-workspace")).requests.some((r) => r.title === "Draft example"),
    ).toBe(true),
  );
  let snapshot = await client.snapshot("fixture-workspace");
  const request = snapshot.requests.find((r) => r.title === "Draft example");
  expect(request?.draft).toBe(true);
  expect(snapshot.gates.filter((g) => g.requestId === request?.data.request_id)).toHaveLength(0);
  unmount();
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey={request?.data.key ?? ""} />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Submit draft" }));
  await waitFor(async () => {
    snapshot = await client.snapshot("fixture-workspace");
    expect(
      snapshot.gates.filter(
        (g) => g.requestId === request?.data.request_id && g.state === "pending" && g.gate === "plan",
      ),
    ).toHaveLength(1);
  });
});

it("locks detail writes until a pending command is checked", async () => {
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
  vi.spyOn(client, "control").mockResolvedValue({ kind: "pending", statusUrl: "/commands/1" });
  const status = vi
    .spyOn(client, "getCommandStatus")
    .mockResolvedValue({ kind: "blocked", reasons: ["waiting_on_gate"] });
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
  await screen.findByText("Pending.");
  expect(screen.getByRole("button", { name: "Pause" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Check status" }));
  await waitFor(() => expect(status).toHaveBeenCalledWith("/commands/1"));
  expect(await screen.findByText(/Blocked: Waiting for approval/)).toBeInTheDocument();
});

it("retries an eligible failed task", async () => {
  const { load, save } = await import("@/lib/fixture/storage");
  const values = new Map<string, string>();
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value);
    },
  };
  const state = load(storage).data;
  const project = state.projects.find((p) => p.projectId === "fixture-workspace");
  const request = project?.requests.find((r) => r.data.key === "REQ-072");
  const task = project?.tasks.find((item) => item.data.request_id === request?.data.request_id);
  if (!task) throw new Error("missing task");
  task.data.status = "failed";
  task.reconciled = true;
  task.pendingTokens = null;
  task.reservedTokens = null;
  task.retryCounts = { temporary: 0, fix: 0, scope: 0 };
  save(storage, state);
  const client = createFixtureClient({
    storage,
    locks: { request: async (_name, callback) => callback() },
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => true,
    onStorage: () => () => {},
  });
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  await waitFor(async () =>
    expect(
      (await client.snapshot("fixture-workspace")).tasks.find(
        (item) => item.data.task_id === task.data.task_id,
      )?.retryCount,
    ).toBe(task.retryCount + 1),
  );
});

it("explains when retry needs reconciliation", async () => {
  const { load, save } = await import("@/lib/fixture/storage");
  const values = new Map<string, string>();
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value);
    },
  };
  const state = load(storage).data;
  const project = state.projects.find((p) => p.projectId === "fixture-workspace");
  const request = project?.requests.find((r) => r.data.key === "REQ-072");
  const task = project?.tasks.find((item) => item.data.request_id === request?.data.request_id);
  if (!task) throw new Error("missing task");
  task.data.status = "failed";
  task.reconciled = false;
  save(storage, state);
  const client = createFixtureClient({
    storage,
    locks: { request: async (_name, callback) => callback() },
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => true,
    onStorage: () => () => {},
  });
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/reconcil/i)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
});

it("retries an unknown detail command with the same intent", async () => {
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
  const original = client.control.bind(client);
  const control = vi.spyOn(client, "control").mockImplementationOnce(async (input) => {
    await original(input);
    throw new Error("lost");
  });
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
  await screen.findByText("Result unknown, check again.");
  fireEvent.click(screen.getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(control).toHaveBeenCalledTimes(2));
  expect(control.mock.calls[1][0]).toEqual(control.mock.calls[0][0]);
});

it("explains creation and shows only applicable workflow gates", async () => {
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
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  expect(screen.getByRole("dialog")).toHaveTextContent(
    "Creating opens a plan for your approval; a draft opens nothing.",
  );
  const card = screen.getByRole("radio", { name: /Small change/ }).closest("label");
  expect(card).toHaveTextContent("no intake step");
  expect(card).not.toHaveTextContent("Gate design");
  fireEvent.click(screen.getByLabelText("Touches UI"));
  expect(card).toHaveTextContent("Gate design");
  fireEvent.click(screen.getByLabelText("Approved design exists"));
  expect(card).not.toHaveTextContent("Gate design");
});

it("uses human labels and omits empty change categories", async () => {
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
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const history = (await screen.findByRole("heading", { name: "Approvals history" })).parentElement;
  expect(history).not.toHaveTextContent("owner");
  expect(history).toHaveTextContent("You");
  const versions = screen.getByRole("heading", { name: "Versions" }).parentElement;
  expect(versions).not.toHaveTextContent("Removed: No data");
  expect(screen.getByRole("heading", { name: "Tasks" })).toBeInTheDocument();
});

it("retries an unknown simulation with the original command", async () => {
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
  if (!client.simulation) throw new Error("missing simulation");
  const advance = vi.spyOn(client.simulation, "advance").mockRejectedValueOnce(new Error("lost"));
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Simulate next step" }));
  await screen.findByText("Result unknown, check again.");
  fireEvent.click(screen.getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(advance).toHaveBeenCalledTimes(2));
  expect(advance.mock.calls[1][0]).toEqual(advance.mock.calls[0][0]);
});

it("presents plan details as labelled values and file paths as code", async () => {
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
  const { RequestDetail } = await import("./request-detail");
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const [label] = await screen.findAllByText("Files");
  expect(label.tagName).toBe("DT");
  expect(label.nextElementSibling?.querySelector("code")).toBeInTheDocument();
});
it("hides advance and reset controls without the simulation capability", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { RequestDetail } = await import("./request-detail");
  const h = createHarness();
  h.client.simulation = undefined;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client} source="api">
        <RequestDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("button", { name: "Cancel request" });
  expect(screen.queryByRole("button", { name: /simulate next step/i })).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "View pending approval" })).toHaveAttribute(
    "href",
    "/approvals/AP-PLAN-1",
  );
  expect(screen.queryByRole("button", { name: /reset/i })).not.toBeInTheDocument();
  expect(screen.queryByText("Simulated")).not.toBeInTheDocument();
});

it("shows quota waiting and retries a lost response with the same key", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { RequestDetail } = await import("./request-detail");
  const h = createHarness();
  const send = vi
    .spyOn(h.client, "tryNow")
    .mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce({ kind: "recorded", value: { result: "woken" } });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RequestDetail requestKey="REQ-079" />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Try now" }));
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  expect(await screen.findByText("Trying again.")).toBeInTheDocument();
  expect(send).toHaveBeenCalledTimes(2);
  expect(send.mock.calls[0][1]).toBe(send.mock.calls[1][1]);
});

it.each([
  ["probe_running", "Another request is trying this account now."],
  ["not_live", "Could not try now."],
  ["other", "Could not try now."],
  ["not_waiting", "No longer waiting for quota."],
])("explains a refused quota retry: %s", async (code, message) => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { RequestDetail } = await import("./request-detail");
  const h = createHarness();
  vi.spyOn(h.client, "tryNow").mockResolvedValue({ kind: "refused", code });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RequestDetail requestKey="REQ-079" />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Try now" }));
  expect(await screen.findByText(message)).toBeInTheDocument();
});

it("disables Try now offline and hides it from a manager", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { RequestDetail } = await import("./request-detail");
  const h = createHarness({ scenario: "offline" });
  const view = render(
    <LocaleProvider>
      <StudioProvider client={h.client} scenario="offline">
        <RequestDetail requestKey="REQ-079" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("button", { name: "Try now" })).toBeDisabled();
  view.unmount();
  const manager = createHarness();
  vi.spyOn(manager.client, "viewerKind").mockResolvedValue("manager");
  render(
    <LocaleProvider>
      <StudioProvider client={manager.client}>
        <RequestDetail requestKey="REQ-079" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(/Waiting for quota\. Next try/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Try now" })).not.toBeInTheDocument();
});

it("shows the paused quota message in Vietnamese", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { RequestDetail } = await import("./request-detail");
  localStorage.setItem("aegisflow.locale", "vi");
  const h = createHarness();
  const original = h.client.snapshot;
  h.client.snapshot = async (id) => {
    const snapshot = await original(id);
    const request = snapshot.requests.find((r) => r.data.key === "REQ-079")!;
    request.data.status = "paused";
    return snapshot;
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RequestDetail requestKey="REQ-079" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Quota hồi cũng không tự chạy.")).toBeInTheDocument();
  expect(screen.getByText(/không báo giờ quota hồi/)).toBeInTheDocument();
  await screen.findByRole("link", { name: "Mở Tài khoản và model" });
  expect(screen.queryByRole("button", { name: "Thử ngay" })).not.toBeInTheDocument();
  localStorage.removeItem("aegisflow.locale");
});

it("offers Try now again when the retry goes back to waiting", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { RequestDetail } = await import("./request-detail");
  const h = createHarness();
  let next = "2030-01-01T01:01:00Z";
  const original = h.client.snapshot;
  h.client.snapshot = async (id) => {
    const snapshot = await original(id);
    const request = snapshot.requests.find((r) => r.data.key === "REQ-079")!;
    request.quotaWait = { cli: "claude", since: null, nextTryAt: next, resetAt: "2030-01-01T01:00:00Z" };
    return snapshot;
  };
  const refresh: { now?: () => Promise<unknown> } = {};
  const { useStudio } = await import("@/lib/studio-provider");
  function Probe() {
    refresh.now = useStudio().refresh as () => Promise<unknown>;
    return null;
  }
  vi.spyOn(h.client, "tryNow").mockResolvedValue({ kind: "recorded", value: { result: "woken" } });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Probe />
        <RequestDetail requestKey="REQ-079" />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Try now" }));
  expect(await screen.findByText("Trying again.")).toBeInTheDocument();
  expect(screen.getByText(/resets at/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Try now" })).toBeDisabled();
  next = "2030-01-01T02:01:00Z";
  await act(async () => {
    await refresh.now?.();
  });
  await waitFor(() => expect(screen.getByRole("button", { name: "Try now" })).toBeEnabled());
  expect(screen.queryByText("Trying again.")).not.toBeInTheDocument();
});

it("lets a project without requests create its first one", async () => {
  const client = createFixtureClient({
    storage: { getItem: () => null, setItem: () => {} },
    locks: { request: async (_name, callback) => callback() },
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => true,
    onStorage: () => () => {},
    scenario: "empty",
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("No requests yet. Create the first one for this project.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "New request" }));
  expect(screen.getByRole("button", { name: "Create request" })).toBeEnabled();
});

it.each([
  ["en", "New request", "Title", /Feature/, /Always design/, "Create request"],
  ["vi", "Yêu cầu mới", "Tiêu đề", /Feature/, /Luôn thiết kế/, "Tạo yêu cầu"],
])("chooses design for a request in %s", async (locale, open, title, feature, always, createLabel) => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const h = createHarness();
  localStorage.setItem("aegisflow.locale", locale);
  const create = vi.spyOn(h.client, "createRequest");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: open }));
  fireEvent.change(screen.getByLabelText(title), { target: { value: "Orders" } });
  fireEvent.click(screen.getByRole("radio", { name: feature }));
  fireEvent.click(screen.getByRole("radio", { name: always }));
  fireEvent.click(screen.getByRole("button", { name: createLabel }));
  await waitFor(() =>
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ designChoice: "always" })),
  );
  await waitFor(async () =>
    expect(
      (await h.client.snapshot(h.projectId)).requests.find((r) => r.title === "Orders")?.flags.design_choice,
    ).toBe("always"),
  );
});

it.each([
  ["en", "New request", /Skip/, /repository has no code/],
  ["vi", "Yêu cầu mới", /Bỏ qua/, /repo chưa có mã/],
])("locks skip for an empty repository in %s", async (locale, open, skip, reason) => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  snapshot.repositoryHasCode = false;
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  localStorage.setItem("aegisflow.locale", locale);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RequestList />
      </StudioProvider>
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: open }));
  fireEvent.click(screen.getByRole("radio", { name: /^Feature/ }));
  expect(screen.getByRole("radio", { name: skip })).toBeDisabled();
  expect(screen.getByText(reason)).toBeVisible();
});
