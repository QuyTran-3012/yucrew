import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { RequestDetail } from "./request-detail";
import { RequestList } from "./request-list";
import { renderRequest, requestHarness } from "./test-support";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

it("creates only once on a double click and cancels only once", async () => {
  const harness = requestHarness();
  const create = vi.spyOn(harness.client, "createRequest");
  renderRequest(<RequestList />, harness);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "New request" }));
  await user.type(screen.getByLabelText("Title"), "A new request");
  await user.click(screen.getByRole("radio", { name: /Small change/ }));
  await user.dblClick(screen.getByRole("button", { name: "Create request" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));

  const detail = requestHarness();
  const control = vi.spyOn(detail.client, "control").mockResolvedValue({
    kind: "recorded",
    value: { requestId: "request", revision: 2 },
  });
  renderRequest(<RequestDetail requestKey="REQ-071" />, detail);
  await user.click(await screen.findByRole("button", { name: "Cancel request" }));
  await user.dblClick(screen.getByRole("button", { name: "Confirm cancellation" }));
  await waitFor(() => expect(control).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(document.body).not.toHaveFocus();
});

it("keeps form values after an error and an accidental close, then clears after success", async () => {
  const harness = requestHarness();
  const create = vi.spyOn(harness.client, "createRequest").mockRejectedValueOnce(new Error("lost"));
  renderRequest(<RequestList />, harness);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "New request" }));
  await user.type(screen.getByLabelText("Title"), "Remember this");
  await user.type(screen.getByLabelText("Description"), "Keep this description");
  await user.click(screen.getByRole("radio", { name: /Small change/ }));
  await user.click(screen.getByRole("button", { name: "Create request" }));
  expect(await screen.findByText("Result unknown, check again.")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Close" }));
  await user.click(screen.getByRole("button", { name: "New request" }));
  expect(screen.getByLabelText("Title")).toHaveValue("Remember this");
  expect(screen.getByLabelText("Description")).toHaveValue("Keep this description");

  create.mockResolvedValue({ kind: "recorded", value: { key: "REQ-999" } });
  await user.click(screen.getByRole("button", { name: "Create request" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  await user.click(screen.getByRole("button", { name: "New request" }));
  expect(screen.getByLabelText("Title")).toHaveValue("");
});

it("reapplies URL filters after remount and clears them", async () => {
  const harness = requestHarness();
  const snapshot = await harness.client.snapshot(harness.projectId);
  const status = snapshot.requests[0].data.status;
  const workflow = snapshot.requests[0].workflow;
  window.history.replaceState(null, "", `/requests?status=${status}&workflow=${workflow}&q=REQ-071`);
  const first = renderRequest(<RequestList />, harness);
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Results: 1"));
  first.unmount();
  renderRequest(<RequestList />, harness);
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Results: 1"));
  await userEvent.setup().click(screen.getByRole("button", { name: "Clear filters" }));
  expect(window.location.search).toBe("");
  expect(await screen.findByRole("status")).toHaveTextContent(`Results: ${snapshot.requests.length}`);
});

it("shows a not-found request with a way back", async () => {
  renderRequest(<RequestDetail requestKey="REQ-UNKNOWN" />);
  expect(await screen.findByRole("heading", { name: "Request not found" })).toBeVisible();
  expect(screen.getByRole("link", { name: "Back to requests" })).toHaveAttribute("href", "/requests");
});

it.each(["REQ-078", "REQ-071"])("does not show controls that do not apply to %s", async (key) => {
  const harness = requestHarness();
  const original = harness.client.snapshot.bind(harness.client);
  vi.spyOn(harness.client, "snapshot").mockImplementation(async (projectId) => {
    const snapshot = await original(projectId);
    const request = snapshot.requests.find((item) => item.data.key === key);
    if (request) request.data.status = key === "REQ-078" ? "merged" : "cancelled";
    return snapshot;
  });
  renderRequest(<RequestDetail requestKey={key} />, harness);
  await screen.findByRole("heading", { name: new RegExp(key) });
  for (const name of ["Pause", "Resume", "Cancel request", "Simulate next step", "Retry"])
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
});

it("does not turn a PR-open request without a gate into an approval wait", async () => {
  const harness = requestHarness();
  const original = harness.client.snapshot.bind(harness.client);
  vi.spyOn(harness.client, "snapshot").mockImplementation(async (projectId) => {
    const snapshot = await original(projectId);
    const request = snapshot.requests.find((item) => item.data.key === "REQ-075");
    if (request) request.data.status = "pr_open";
    snapshot.gates = snapshot.gates.filter((gate) => gate.requestId !== request?.data.request_id);
    return snapshot;
  });
  renderRequest(<RequestDetail requestKey="REQ-075" />, harness);
  await screen.findByRole("heading", { name: /REQ-075/ });
  expect(screen.queryByText("Waiting for approval")).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "View pending approval" })).not.toBeInTheDocument();
});
