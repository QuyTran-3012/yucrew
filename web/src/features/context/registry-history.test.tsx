import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { RegistryHistory } from "./registry-history";
const item = {
  revision: 1,
  version: "abcdefghijklmnop",
  action: "activate",
  actorName: "Owner",
  time: "2026-12-20T00:00:00Z",
  reason: "because",
  unevaluated: null,
  shared: false,
  rollbackAvailable: true,
  libraryVersion: null,
  libraryRevoked: false,
};
it("requires a reason and passes the version for rollback; null evaluation is missing", () => {
  const onRollback = vi.fn().mockResolvedValue({ done: false });
  render(
    <RegistryHistory
      items={[item]}
      currentVersion="other"
      hasMore
      disabled={false}
      locale="en"
      onMore={vi.fn()}
      onRollback={onRollback}
      onUseInstalled={vi.fn()}
    />,
  );
  expect(screen.getByText("No data")).toBeVisible();
  expect(screen.queryByText("Evaluated")).not.toBeInTheDocument();
  expect(screen.getByRole("region")).toHaveAttribute("tabindex", "0");
  fireEvent.click(screen.getByRole("button", { name: "Roll back" }));
  const dialog = screen.getByRole("dialog");
  const button = within(dialog).getByRole("button", { name: "Roll back" });
  expect(button).toBeDisabled();
  fireEvent.change(within(dialog).getByLabelText("Reason"), { target: { value: "restore" } });
  fireEvent.click(button);
  expect(onRollback).toHaveBeenCalledWith({ version: item.version, reason: "restore" });
});
it("asks for installed confirmations only when required", async () => {
  const onUseInstalled = vi
    .fn()
    .mockResolvedValueOnce({ done: false, ask: "edits" })
    .mockResolvedValueOnce({ done: false, ask: "evaluation" })
    .mockResolvedValue({ done: true });
  render(
    <RegistryHistory
      items={[]}
      currentVersion={null}
      hasMore={false}
      disabled={false}
      locale="en"
      onMore={vi.fn()}
      onRollback={vi.fn()}
      onUseInstalled={onUseInstalled}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Use the installed version" }));
  const dialog = screen.getByRole("dialog");
  const button = within(dialog).getByRole("button", { name: "Use the installed version" });
  fireEvent.change(within(dialog).getByLabelText("Reason"), { target: { value: "restore" } });
  expect(within(dialog).queryByRole("checkbox")).not.toBeInTheDocument();
  fireEvent.click(button);
  fireEvent.click(await within(dialog).findByLabelText("Approved edits stop being used."));
  fireEvent.click(button);
  fireEvent.click(await within(dialog).findByLabelText("I approve without an evaluation."));
  fireEvent.click(button);
  expect(onUseInstalled).toHaveBeenLastCalledWith({
    reason: "restore",
    discardEdits: true,
    confirmUnevaluated: true,
  });
});
it("shows current and unavailable versions and loads more", () => {
  const onMore = vi.fn();
  render(
    <RegistryHistory
      items={[
        item,
        { ...item, revision: 2, version: "another-version", rollbackAvailable: false, unevaluated: true },
      ]}
      currentVersion={item.version}
      hasMore
      disabled={false}
      locale="en"
      onMore={onMore}
      onRollback={vi.fn()}
      onUseInstalled={vi.fn()}
    />,
  );
  expect(screen.getByText("In use")).toBeVisible();
  expect(screen.getByText("Not available: its content is missing")).toBeVisible();
  expect(screen.getByText("Not evaluated")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Roll back" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  expect(onMore).toHaveBeenCalledOnce();
});
it("translates history actions into words", () => {
  render(
    <RegistryHistory
      items={[item]}
      currentVersion={item.version}
      hasMore={false}
      disabled={false}
      locale="en"
      onMore={vi.fn()}
      onRollback={vi.fn()}
      onUseInstalled={vi.fn()}
    />,
  );
  expect(screen.getByText("Approved")).toBeVisible();
});
it("hiển thị hành động quay lại bằng tiếng Việt", () => {
  render(
    <RegistryHistory
      items={[{ ...item, action: "rollback" }]}
      currentVersion={item.version}
      hasMore={false}
      disabled={false}
      locale="vi"
      onMore={vi.fn()}
      onRollback={vi.fn()}
      onUseInstalled={vi.fn()}
    />,
  );
  expect(screen.getByText("Đã quay lại")).toBeVisible();
});
