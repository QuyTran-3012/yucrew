import { fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { RegistryHistoryPanel } from "./registry-history-panel";

it("loads history and sends the first page revision and etag on rollback", async () => {
  const h = createHarness();
  const first = await h.client.agentHistory();
  const item = first.value.items[0];
  h.client.agentHistory = vi
    .fn()
    .mockResolvedValueOnce({
      ...first,
      value: {
        items: [
          { ...item, version: "older-version-123", revision: 3 },
          { ...item, revision: 4 },
        ],
        nextCursor: null,
      },
      etag: '"first"',
    })
    .mockResolvedValue({
      ...first,
      value: { items: [{ ...item, version: "new-version-123", revision: 5 }], nextCursor: null },
    });
  h.client.rollbackAgents = vi.fn().mockResolvedValue({ kind: "recorded", value: { revision: 5 } });
  const changed = vi.fn().mockResolvedValue({ versionNumber: 3 });
  render(
    <StudioProvider client={h.client}>
      <RegistryHistoryPanel locale="en" onChanged={changed} />
    </StudioProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Roll back" }));
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "restore" } });
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Roll back" }));
  await waitFor(() => expect(changed).toHaveBeenCalledOnce());
  expect(h.client.rollbackAgents).toHaveBeenCalledWith(
    expect.objectContaining({ pointerRevision: 4, etag: '"first"', version: "older-version-123" }),
  );
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.getByText("new-version-")).toBeVisible();
  expect(screen.getByRole("status")).toHaveTextContent("Version 3 is in use for new requests.");
  await waitFor(() => expect(screen.getByRole("status")).toHaveFocus());
});

it("retries reading and loads the next page", async () => {
  const h = createHarness();
  const first = await h.client.agentHistory();
  const item = first.value.items[0];
  h.client.agentHistory = vi
    .fn()
    .mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce({ ...first, value: { items: [item], nextCursor: "next" } })
    .mockResolvedValueOnce({
      ...first,
      value: { items: [{ ...item, revision: 2, version: "next-version" }], nextCursor: null },
    });
  render(
    <StudioProvider client={h.client}>
      <RegistryHistoryPanel locale="en" onChanged={() => {}} />
    </StudioProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the history.");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  fireEvent.click(await screen.findByRole("button", { name: "Load more" }));
  expect(await screen.findByText("next-version")).toBeVisible();
  expect(h.client.agentHistory).toHaveBeenLastCalledWith("next");
});

it("keeps reason while asking for edits and evaluation", async () => {
  const h = createHarness();
  h.client.useInstalled = vi
    .fn()
    .mockResolvedValueOnce({ kind: "refused", code: "edited_version_active" })
    .mockResolvedValueOnce({ kind: "refused", code: "evaluation_missing" })
    .mockResolvedValueOnce({ kind: "recorded", value: { revision: 1 } });
  render(
    <StudioProvider client={h.client}>
      <RegistryHistoryPanel locale="en" onChanged={() => {}} />
    </StudioProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Use the installed version" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Reason"), { target: { value: "restore" } });
  const send = within(dialog).getByRole("button", { name: "Use the installed version" });
  fireEvent.click(send);
  expect(await within(dialog).findByRole("alert")).toHaveTextContent("Review the active edits");
  expect(h.client.useInstalled).toHaveBeenNthCalledWith(
    1,
    expect.objectContaining({ discardEdits: false, confirmUnevaluated: false }),
  );
  fireEvent.click(within(dialog).getByLabelText("Approved edits stop being used."));
  fireEvent.click(send);
  fireEvent.click(await within(dialog).findByLabelText("I approve without an evaluation."));
  expect(within(dialog).getByLabelText("Reason")).toHaveValue("restore");
  fireEvent.click(send);
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(h.client.useInstalled).toHaveBeenNthCalledWith(
    3,
    expect.objectContaining({ discardEdits: true, confirmUnevaluated: true, reason: "restore" }),
  );
});

it.each([
  ["stale", "The version in use changed."],
  ["refused", "Restore the missing snapshot"],
])("keeps the dialog open on %s", async (kind, message) => {
  const h = createHarness();
  h.client.useInstalled = vi
    .fn()
    .mockResolvedValue(kind === "stale" ? { kind, currentRevision: 2 } : { kind, code: "snapshot_missing" });
  render(
    <StudioProvider client={h.client}>
      <RegistryHistoryPanel locale="en" onChanged={() => {}} />
    </StudioProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Use the installed version" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Reason"), { target: { value: "restore" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Use the installed version" }));
  expect(await within(dialog).findByRole("alert")).toHaveTextContent(message);
  expect(within(dialog).getByLabelText("Reason")).toHaveValue("restore");
});

it("resends the lost command with the same key in Vietnamese", async () => {
  const h = createHarness();
  h.client.useInstalled = vi
    .fn()
    .mockResolvedValueOnce({ kind: "result_unknown" })
    .mockResolvedValueOnce({ kind: "recorded", value: { revision: 1 } });
  render(
    <StudioProvider client={h.client}>
      <RegistryHistoryPanel locale="vi" onChanged={async () => ({ versionNumber: 1 })} />
    </StudioProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Dùng phiên bản đã cài" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Lý do"), { target: { value: "khôi phục" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Dùng phiên bản đã cài" }));
  expect(await within(dialog).findByRole("alert")).toHaveTextContent("Mất phản hồi.");
  expect(within(dialog).getByLabelText("Lý do")).toBeDisabled();
  fireEvent.click(within(dialog).getByRole("button", { name: "Gửi lại" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  const calls = vi.mocked(h.client.useInstalled).mock.calls;
  expect(calls[0][0].key).toBe(calls[1][0].key);
  expect(await screen.findByRole("status")).toHaveTextContent("Phiên bản 1 được dùng cho request mới.");
});
