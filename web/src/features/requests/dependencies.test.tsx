import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { WritableScope } from "@/components/async-state";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { renderRequest } from "./test-support";
import { Dependencies } from "./dependencies";

it("shows waiting requests as plain text", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "dependencies").mockResolvedValue({
    revision: 1,
    editable: false,
    neededBy: [],
    needs: [{ id: "r", key: "REQ-2", title: "<b>Title</b>", status: "merged", satisfied: true }],
  });
  renderRequest(<Dependencies projectId={h.projectId} requestId="r1" etag="e" requests={[]} />, h);
  expect(await screen.findByText(/<b>Title<\/b>/)).toBeVisible();
});

it.each([
  ["dependency_cycle", "Dependencies would form a cycle."],
  ["dependency_locked", "This request has started and cannot be edited."],
  ["dependency_closed", "A required request is closed."],
  ["dependency_limit", "At most 20 dependencies are allowed."],
  ["dependency_self", "A request cannot depend on itself."],
  ["dependency_unknown", "A required request was not found."],
])("explains refusal %s", async (code, message) => {
  const h = createHarness();
  vi.spyOn(h.client, "dependencies").mockResolvedValue({
    revision: 1,
    editable: true,
    neededBy: [],
    needs: [],
  });
  vi.spyOn(h.client, "replaceDependencies").mockResolvedValue({ kind: "blocked", reasons: [code] });
  renderRequest(<Dependencies projectId={h.projectId} requestId="r1" etag="e" requests={[]} />, h);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect((await screen.findAllByText(message)).length).toBeGreaterThan(0);
});

it("retries an unknown write with the same key", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "dependencies").mockResolvedValue({
    revision: 1,
    editable: true,
    neededBy: [],
    needs: [],
  });
  const write = vi
    .spyOn(h.client, "replaceDependencies")
    .mockRejectedValueOnce(new Error("lost"))
    .mockResolvedValueOnce({ kind: "recorded", value: { requestId: "r1", revision: 2 } });
  renderRequest(<Dependencies projectId={h.projectId} requestId="r1" etag="e" requests={[]} />, h);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.click(screen.getByRole("button", { name: "Save" }));
  await user.click(await screen.findByRole("button", { name: "Retry same command" }));
  expect(write).toHaveBeenCalledTimes(2);
  expect(write.mock.calls[1][0].idempotencyKey).toBe(write.mock.calls[0][0].idempotencyKey);
});

it("keeps a selection after a stale response and saves with the new revision", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const [source, choice] = snapshot.requests;
  vi.spyOn(h.client, "dependencies")
    .mockResolvedValueOnce({ revision: 1, editable: true, neededBy: [], needs: [] })
    .mockResolvedValue({ revision: 2, editable: true, neededBy: [], needs: [] });
  const write = vi
    .spyOn(h.client, "replaceDependencies")
    .mockResolvedValueOnce({ kind: "stale", currentRevision: 2 })
    .mockResolvedValueOnce({ kind: "recorded", value: { requestId: source.data.request_id, revision: 3 } });
  renderRequest(
    <Dependencies
      projectId={h.projectId}
      requestId={source.data.request_id}
      etag={source.etag}
      requests={snapshot.requests}
    />,
    h,
  );
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const checkbox = screen.getByRole("checkbox", { name: new RegExp(choice.data.key) });
  await user.click(checkbox);
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect((await screen.findAllByText("Dependencies changed. Review and save again.")).length).toBeGreaterThan(
    0,
  );
  expect(checkbox).toBeChecked();
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(write.mock.calls[1][0]).toMatchObject({ seenRevision: 2, needs: [choice.data.request_id] });
});

it("does not allow a write without permission", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "dependencies").mockResolvedValue({
    revision: 1,
    editable: true,
    neededBy: [],
    needs: [],
  });
  const write = vi.spyOn(h.client, "replaceDependencies");
  renderRequest(
    <WritableScope writable={false}>
      <Dependencies projectId={h.projectId} requestId="r1" etag="e" requests={[]} />
    </WritableScope>,
    h,
  );
  expect(await screen.findByRole("button", { name: "Edit" })).toBeDisabled();
  expect(write).not.toHaveBeenCalled();
});

it("does not adopt a change made elsewhere while the dialog is open", async () => {
  const h = createHarness();
  const answer = { editable: true, neededBy: [], needs: [] };
  const read = vi.spyOn(h.client, "dependencies").mockResolvedValue({ revision: 1, ...answer });
  const write = vi
    .spyOn(h.client, "replaceDependencies")
    .mockResolvedValue({ kind: "stale", currentRevision: 2 });
  const tree = (etag: string) => (
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Dependencies projectId={h.projectId} requestId="r1" etag={etag} requests={[]} />
      </StudioProvider>
    </LocaleProvider>
  );
  const view = render(tree("e1"));
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  read.mockResolvedValue({ revision: 2, ...answer });
  view.rerender(tree("e2"));
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(write.mock.calls[0][0]).toMatchObject({ etag: "e1", seenRevision: 1 });
  expect((await screen.findAllByText(/Review and save again/)).length).toBeGreaterThan(0);
});
