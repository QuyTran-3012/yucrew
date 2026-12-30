import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Cost } from "./cost";

const context = vi.hoisted(() => ({ value: {} as Record<string, unknown> }));
vi.mock("@/lib/studio-provider", async (load) => ({
  ...(await load<typeof import("@/lib/studio-provider")>()),
  useStudio: () => context.value,
}));

async function setup(nextCursor: string | null = null) {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  vi.spyOn(h.client, "askCalls").mockResolvedValue({ items: [], nextCursor: null });
  const request = snapshot.requests[0];
  const row = {
    id: "reservation",
    attemptId: null,
    requestId: request.data.request_id,
    stageId: null,
    held: 123,
    reserved: 123,
    spent: 0,
    pendingSince: "2026-12-23T08:00:00Z",
  };
  const list = vi.spyOn(h.client, "reservations").mockResolvedValue({ items: [row], nextCursor });
  const send = vi.spyOn(h.client, "resolveReservation").mockResolvedValue({ kind: "recorded", value: {} });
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
  await screen.findByRole("heading", { name: "Waiting for reconciliation" });
  return { h, row, list, send, view };
}

it("records the entered amount and removes the row", async () => {
  const { send } = await setup();
  fireEvent.click(screen.getByRole("button", { name: "Enter actual tokens" }));
  fireEvent.change(screen.getByLabelText("Actual tokens"), { target: { value: "42" } });
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
  await waitFor(() => expect(send).toHaveBeenCalledWith(expect.objectContaining({ actualTokens: 42 })));
  await waitFor(() =>
    expect(screen.queryByRole("heading", { name: "Waiting for reconciliation" })).not.toBeInTheDocument(),
  );
});

it("confirms that the whole held amount counts as used", async () => {
  const { send } = await setup();
  fireEvent.click(screen.getByRole("button", { name: "Accept held amount" }));
  expect(screen.getByRole("dialog")).toHaveTextContent("The held tokens will count as used");
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(send).toHaveBeenCalledWith(expect.objectContaining({ actualTokens: null })));
});

it("retries an uncertain result using the same key", async () => {
  const { send } = await setup();
  send.mockRejectedValueOnce(new Error("network"));
  fireEvent.click(screen.getByRole("button", { name: "Accept held amount" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("result is unknown");
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(send).toHaveBeenCalledTimes(2));
  expect(send.mock.calls[0][0].idempotencyKey).toBe(send.mock.calls[1][0].idempotencyKey);
});

it("loads the next cursor and hides data after switching projects", async () => {
  const { h, row, list, view } = await setup("next");
  list
    .mockResolvedValueOnce({ items: [{ ...row, id: "second", held: 456 }], nextCursor: null })
    .mockResolvedValue({ items: [], nextCursor: null });
  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  expect(await screen.findByText(/456/)).toBeInTheDocument();
  expect(list).toHaveBeenCalledWith(h.projectId, "pending", "next");
  context.value = { ...context.value, projectId: "other" };
  view.rerender(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  expect(screen.queryByText(/456/)).not.toBeInTheDocument();
  await waitFor(() =>
    expect(screen.queryByRole("heading", { name: "Waiting for reconciliation" })).not.toBeInTheDocument(),
  );
});

it("disables actions while offline or stale", async () => {
  const { view } = await setup();
  for (const status of ["offline", "stale"]) {
    context.value = { ...context.value, status };
    view.rerender(
      <LocaleProvider>
        <Cost />
      </LocaleProvider>,
    );
    expect(screen.getByRole("button", { name: "Enter actual tokens" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Accept held amount" })).toBeDisabled();
  }
});

it("hides the section when the pending list is empty", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const list = vi.spyOn(h.client, "reservations").mockResolvedValue({ items: [], nextCursor: null });
  vi.spyOn(h.client, "askCalls").mockResolvedValue({ items: [], nextCursor: null });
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
  await waitFor(() => expect(list).toHaveBeenCalled());
  expect(screen.getByRole("tab", { name: "Reconciliation" })).toBeInTheDocument();
  expect(await screen.findByText("Nothing is waiting for reconciliation.")).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Waiting for reconciliation" })).not.toBeInTheDocument();
});

it("returns focus to the trigger after closing the dialog", async () => {
  await setup();
  const trigger = screen.getByRole("button", { name: "Enter actual tokens" });
  fireEvent.click(trigger);
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  await waitFor(() => expect(trigger).toHaveFocus());
});

it("shows owner Ask Manager calls for the selected project and resolves zero", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const calls = [
    {
      id: "call",
      model: "sample-model",
      projectIds: [h.projectId, "other"],
      held: 100,
      reserved: 100,
      spent: 0,
      kind: null,
      createdAt: "2026-12-23T08:00:00Z",
      sentAt: "2026-12-23T08:00:00Z",
      pendingSince: null,
    },
  ];
  vi.spyOn(h.client, "viewerKind").mockResolvedValue("owner");
  vi.spyOn(h.client, "askCalls").mockResolvedValue({ items: calls, nextCursor: null });
  const resolve = vi.spyOn(h.client, "resolveAskCall").mockResolvedValue({ kind: "recorded", value: {} });
  context.value = {
    client: h.client,
    projectId: h.projectId,
    projects: [
      { projectId: h.projectId, name: "Alpha" },
      { projectId: "other", name: "Beta" },
    ],
    snapshot,
    status: "ready",
    refresh: vi.fn(),
  };
  render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  expect(await screen.findByText("sample-model")).toBeInTheDocument();
  expect(screen.getByText(/Alpha.*Beta/)).toBeInTheDocument();
  const section = screen.getByRole("heading", { name: "Ask Manager" }).closest("section")!;
  fireEvent.click(within(section).getByRole("button", { name: "Enter actual tokens" }));
  fireEvent.change(screen.getByLabelText("Actual tokens"), { target: { value: "0" } });
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(resolve).toHaveBeenCalledWith(expect.objectContaining({ callId: "call", actualTokens: 0 })),
  );
  await waitFor(() => expect(screen.queryByText("sample-model")).not.toBeInTheDocument());
});

it("hides Ask Manager for a manager", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "viewerKind").mockResolvedValue("manager");
  const calls = vi.spyOn(h.client, "askCalls");
  context.value = {
    client: h.client,
    projectId: h.projectId,
    snapshot: await h.client.snapshot(h.projectId),
    status: "ready",
    refresh: vi.fn(),
  };
  render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  await waitFor(() => expect(h.client.viewerKind).toHaveBeenCalled());
  expect(calls).not.toHaveBeenCalled();
  expect(screen.queryByRole("heading", { name: "Ask Manager" })).not.toBeInTheDocument();
});

it("retries a failed Ask Manager list independently", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "viewerKind").mockResolvedValue("owner");
  const calls = vi
    .spyOn(h.client, "askCalls")
    .mockRejectedValueOnce(new Error("failed"))
    .mockResolvedValue({ items: [], nextCursor: null });
  context.value = {
    client: h.client,
    projectId: h.projectId,
    snapshot: await h.client.snapshot(h.projectId),
    status: "ready",
    refresh: vi.fn(),
  };
  render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  const heading = await screen.findByRole("heading", { name: "Ask Manager" });
  fireEvent.click(within(heading.closest("section")!).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(calls).toHaveBeenCalledTimes(2));
});

it("loads further Ask Manager pages and filters unrelated projects", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "viewerKind").mockResolvedValue("owner");
  const row = {
    id: "call",
    model: "hidden-model",
    projectIds: ["other"],
    held: 100,
    reserved: 100,
    spent: 0,
    kind: null,
    createdAt: "2026-12-23T08:00:00Z",
    sentAt: null,
    pendingSince: null,
  };
  const calls = vi
    .spyOn(h.client, "askCalls")
    .mockResolvedValueOnce({ items: [row], nextCursor: "next" })
    .mockResolvedValue({
      items: [{ ...row, id: "second", model: "visible-model", projectIds: [h.projectId] }],
      nextCursor: null,
    });
  context.value = {
    client: h.client,
    projectId: h.projectId,
    projects: [{ projectId: h.projectId, name: "Alpha" }],
    snapshot: await h.client.snapshot(h.projectId),
    status: "ready",
    refresh: vi.fn(),
  };
  render(
    <LocaleProvider>
      <Cost />
    </LocaleProvider>,
  );
  const heading = await screen.findByRole("heading", { name: "Ask Manager" });
  expect(screen.queryByText("hidden-model")).not.toBeInTheDocument();
  fireEvent.click(within(heading.closest("section")!).getByRole("button", { name: "Load more" }));
  expect(await screen.findByText("visible-model")).toBeInTheDocument();
  expect(calls).toHaveBeenCalledWith({ status: "pending", cursor: "next" });
});

it("shows the waiting count on the reconciliation tab and clears it when resolved", async () => {
  window.history.replaceState(null, "", "/cost");
  const { send } = await setup();
  const tab = await screen.findByRole("tab", { name: /Reconciliation 1 waiting for reconciliation/ });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(screen.getByRole("button", { name: "Accept held amount" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(send).toHaveBeenCalled());
  await waitFor(() => expect(screen.getByRole("tab", { name: "Reconciliation" })).toBeInTheDocument());
});
