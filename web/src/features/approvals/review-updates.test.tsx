import { act, render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, expect, it, vi } from "vitest";
import { StudioProvider, useStudio } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import type { DeliveryView } from "@/lib/studio-client";
import { ApprovalDetail } from "./approval-detail";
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
function Refresh() {
  const { refresh, lastSyncedAt } = useStudio();
  return (
    <>
      <output data-testid="sync-time">{lastSyncedAt}</output>
      <button onClick={() => void refresh()}>Refresh test data</button>
    </>
  );
}
function mount(id = "AP-PLAN-1", h = createHarness()) {
  localStorage.setItem("aegisflow.locale", "en");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Refresh />
        <ApprovalDetail id={id} />
      </StudioProvider>
    </LocaleProvider>,
  );
  return h;
}
it("preserves a typed comment and locks writing after a failed refresh", async () => {
  const user = userEvent.setup();
  const h = mount();
  await user.type(await screen.findByLabelText("Comment"), "Keep this review");
  vi.spyOn(h.client, "snapshot").mockRejectedValueOnce(new Error("unreachable"));
  await user.click(screen.getByRole("button", { name: "Refresh test data" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeDisabled());
  expect(screen.getByLabelText("Comment")).toHaveValue("Keep this review");
});
it.each([
  ["AP-PLAN-1", "Approve plan v2"],
  ["AP-DESIGN-1", "Approve design v2"],
  ["AP-PR-1", "Approve PR #75"],
])("names %s using its target, submits the gate revision", async (id, name) => {
  const user = userEvent.setup();
  const h = createHarness();
  const original = h.client.snapshot.bind(h.client);
  vi.spyOn(h.client, "snapshot").mockImplementation(async (project) => {
    const s = await original(project);
    const gate = s.gates.find((g) => g.gateRunId === id)!;
    gate.revision = 99;
    s.gates = s.gates.map((row) => (row.gateRunId === id ? { ...row, targetRevision: 2 } : row));
    return s;
  });
  const decide = vi.spyOn(h.client, "decide").mockResolvedValue({ kind: "conflict", code: "version" });
  mount(id, h);
  await user.click(await screen.findByRole("button", { name }));
  expect(decide.mock.calls[0][0].revision).toBe(99);
});
it("double-clicks Close PR only once", async () => {
  const user = userEvent.setup();
  const h = mount("AP-PR-1");
  const close = vi.spyOn(h.client, "closePr");
  await user.click(await screen.findByRole("button", { name: "Close PR" }));
  const dialog = screen.getByRole("dialog");
  await user.type(within(dialog).getByLabelText("Reason for closing"), "No longer needed");
  await user.dblClick(within(dialog).getByRole("button", { name: "Close PR" }));
  expect(await within(dialog).findByText("PR closure recorded")).toBeVisible();
  expect(close).toHaveBeenCalledTimes(1);
});
it("locks an open close dialog after another tab decides, preserving its reason", async () => {
  const user = userEvent.setup();
  const h = mount("AP-PR-1");
  const close = vi.spyOn(h.client, "closePr");
  await user.click(await screen.findByRole("button", { name: "Close PR" }));
  const dialog = screen.getByRole("dialog");
  await user.type(within(dialog).getByLabelText("Reason for closing"), "Keep my reason");
  const second = h.secondTab();
  const s = await second.snapshot(h.projectId);
  const g = s.gates.find((g) => g.gateRunId === "AP-PR-1")!;
  await act(() =>
    second.decide({
      projectId: h.projectId,
      requestId: g.requestId,
      gateRunId: g.gateRunId,
      gate: g.gate,
      revision: g.revision,
      etag: g.etag,
      digest: g.digest,
      decision: "approve",
      idempotencyKey: "other-tab",
    }),
  );
  expect(within(dialog).getByRole("button", { name: "Close PR" })).toBeDisabled();
  expect(within(dialog).getByLabelText("Reason for closing")).toHaveValue("Keep my reason");
  expect(close).not.toHaveBeenCalled();
});
it("shows an in-flight GitHub close and disables every decision", async () => {
  const h = createHarness();
  const original = h.client.getDelivery.bind(h.client);
  vi.spyOn(h.client, "getDelivery").mockImplementation(
    async (project, requestId) =>
      ({
        ...(await original(project, requestId)),
        close: { state: "intended", code: null, settledAt: null },
      }) satisfies DeliveryView,
  );
  mount("AP-PR-1", h);
  expect(await screen.findByText(/YuCrew is closing this pull request on GitHub/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Close PR" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Request changes" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Approve PR #75" })).toBeDisabled();
});
it("shows a plain refusal reason and allows closing again", async () => {
  const h = createHarness();
  const original = h.client.getDelivery.bind(h.client);
  vi.spyOn(h.client, "getDelivery").mockImplementation(
    async (project, requestId) =>
      ({
        ...(await original(project, requestId)),
        close: { state: "failed", code: "forbidden", settledAt: "2026-12-24T03:00:00Z" },
      }) satisfies DeliveryView,
  );
  mount("AP-PR-1", h);
  expect(await screen.findByText(/The pull request was not closed/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Close PR" })).toBeEnabled();
});
it.each(["decided", "closed"] as const)("loads a %s gate without decision controls", async (state) => {
  const h = createHarness();
  if (state === "closed") {
    const s = await h.client.snapshot(h.projectId);
    const g = s.gates.find((g) => g.gateRunId === "AP-PR-1")!;
    await h.client.closePr(
      {
        projectId: h.projectId,
        requestId: g.requestId,
        gateRunId: g.gateRunId,
        gate: "pr",
        revision: g.revision,
        etag: g.etag,
        digest: g.digest,
        idempotencyKey: "close-before-load",
      },
      "No longer needed",
    );
    mount(g.gateRunId, h);
  } else {
    const s = await h.client.snapshot(h.projectId);
    mount(s.gates.find((g) => g.state === "decided")!.gateRunId, h);
  }
  await screen.findByRole("heading", { level: 1 });
  expect(screen.queryByRole("button", { name: /^Approve / })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Request changes" })).not.toBeInTheDocument();
});
it("keeps old data with its time and disables writes when the API is down", async () => {
  const h = createHarness();
  let stale: (() => void) | undefined;
  vi.spyOn(h.client, "subscribe").mockImplementation((_p, _seq, _change, callback) => {
    stale = callback;
    return () => {};
  });
  mount("AP-PLAN-1", h);
  const approve = await screen.findByRole("button", { name: "Approve plan v2" });
  expect(approve).toBeEnabled();
  const time = screen.getByTestId("sync-time").textContent;
  expect(time).toBeTruthy();
  vi.spyOn(h.client, "snapshot").mockRejectedValueOnce(new Error("unreachable"));
  act(() => stale?.());
  await waitFor(() => expect(approve).toBeDisabled());
  expect(screen.getByLabelText("Comment")).toBeVisible();
  expect(screen.getByTestId("sync-time")).toHaveTextContent(time!);
});
it("requires the reviewer to acknowledge the new revision after 412", async () => {
  const user = userEvent.setup();
  const h = createHarness();
  const decide = vi.spyOn(h.client, "decide").mockResolvedValueOnce({ kind: "stale", currentRevision: 3 });
  mount("AP-PLAN-1", h);
  await user.click(await screen.findByRole("button", { name: "Approve plan v2" }));
  expect(await screen.findByRole("button", { name: "Approve plan v2" })).toBeDisabled();
  expect(decide).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "Review latest version" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeEnabled());
});
it("shows what changed between the reviewed and current plan before enabling approve", async () => {
  const user = userEvent.setup();
  const h = createHarness();
  const original = await h.client.snapshot(h.projectId);
  const next = structuredClone(original);
  const gate = next.gates.find((g) => g.gateRunId === "AP-PLAN-1")!;
  const plan = next.requests
    .find((r) => r.data.request_id === gate.requestId)!
    .plans.find((p) => p.data.digest === gate.digest)!;
  const oldGoal = plan.data.tasks[0].goal;
  const removedFile = plan.data.tasks[0].allowed_files[0];
  plan.data.tasks[0].allowed_files.splice(0, 1);
  plan.data.tasks[0].criteria.push("New criterion");
  plan.data.tasks[0].goal = "Updated goal";
  gate.etag = '"new-revision"';
  gate.revision += 1;
  next.streamSeq += 1;
  let change: ((value: typeof next) => void) | undefined;
  vi.spyOn(h.client, "subscribe").mockImplementation((_p, _s, onChange) => {
    change = onChange;
    return () => {};
  });
  const get = vi.spyOn(h.client, "snapshot").mockResolvedValue(original);
  mount("AP-PLAN-1", h);
  await screen.findByRole("button", { name: "Approve plan v2" });
  get.mockResolvedValue(next);
  act(() => change?.(next));
  const changes = await screen.findByRole("region", { name: "What changed" });
  expect(changes).toHaveTextContent("Updated goal");
  expect(changes).toHaveTextContent(oldGoal);
  expect(changes).toHaveTextContent(removedFile);
  expect(changes).toHaveTextContent("New criterion");
  expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Review latest version" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeEnabled());
});
it("hides the simulated badge for a non-simulated API snapshot", async () => {
  const h = createHarness();
  h.client.simulation = undefined;
  mount("AP-PLAN-1", h);
  await screen.findByRole("button", { name: "Approve plan v2" });
  expect(screen.queryByText("Simulated")).not.toBeInTheDocument();
});
