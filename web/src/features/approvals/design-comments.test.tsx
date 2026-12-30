import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { DesignComments } from "./design-comments";

it("adds a comment once with its target and reviewed digest", async () => {
  const h = createHarness();
  const read = vi.spyOn(h.client, "designThreads").mockResolvedValue([]);
  const snapshot = vi.spyOn(h.client, "snapshot");
  const open = vi.spyOn(h.client, "openDesignThread").mockResolvedValue({ kind: "recorded", value: {} });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DesignComments
          projectId={h.projectId}
          requestId="request"
          digest="digest"
          writable
          objects={[{ kind: "token", id: "color", name: "color" }]}
        />
      </StudioProvider>
    </LocaleProvider>,
  );
  const user = userEvent.setup();
  await user.selectOptions(screen.getByLabelText("Kind"), "token");
  await user.type(screen.getByLabelText("Comment text"), "Please revise");
  await user.dblClick(screen.getByRole("button", { name: "Add comment" }));
  expect(open).toHaveBeenCalledTimes(1);
  await vi.waitFor(() => expect(read.mock.calls.length).toBeGreaterThanOrEqual(2));
  expect(snapshot.mock.calls.length).toBeGreaterThanOrEqual(2);
  expect(screen.getByLabelText("Comment text")).toHaveValue("");
  expect(open).toHaveBeenCalledWith(
    expect.objectContaining({
      targetKind: "token",
      targetId: "color",
      body: "Please revise",
      digest: "digest",
    }),
  );
});

it.each([
  { kind: "stale" as const, currentRevision: 2 },
  { kind: "blocked" as const, reasons: ["design_threads_open" as const] },
])("keeps text after $kind", async (result) => {
  const h = createHarness();
  vi.spyOn(h.client, "designThreads").mockResolvedValue([]);
  vi.spyOn(h.client, "openDesignThread").mockResolvedValue(result);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DesignComments
          projectId={h.projectId}
          requestId="request"
          digest="digest"
          writable
          objects={[{ kind: "token", id: "color", name: "color" }]}
        />
      </StudioProvider>
    </LocaleProvider>,
  );
  const user = userEvent.setup();
  await user.selectOptions(screen.getByLabelText("Kind"), "token");
  await user.type(screen.getByLabelText("Comment text"), "Keep this");
  await user.click(screen.getByRole("button", { name: "Add comment" }));
  await screen.findByRole("status");
  expect(screen.getByLabelText("Comment text")).toHaveValue("Keep this");
});

it("shows all places, closes with a reason and revision, and folds closed comments", async () => {
  const h = createHarness();
  const base = {
    body: "A comment",
    closeReason: null,
    closedAt: null,
    createdAt: "2026-12-24T00:00:00Z",
    openedDigest: "digest",
    revision: 3,
    etag: '"one:3"',
    status: "open" as const,
    targetId: "old",
    targetKind: "token" as const,
  };
  vi.spyOn(h.client, "designThreads").mockResolvedValue([
    { ...base, id: "one", place: { threadId: "one", state: "same", candidates: [] } },
    { ...base, id: "two", place: { threadId: "two", state: "renamed", targetId: "new", candidates: [] } },
    { ...base, id: "three", place: { threadId: "three", state: "check", candidates: ["candidate"] } },
    {
      ...base,
      id: "four",
      status: "closed",
      closeReason: "Resolved",
      place: { threadId: "four", state: "same", candidates: [] },
    },
  ]);
  const close = vi.spyOn(h.client, "closeDesignThread").mockResolvedValue({ kind: "recorded", value: {} });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DesignComments projectId={h.projectId} requestId="request" digest="digest" writable objects={[]} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect((await screen.findAllByText("Still in this version"))[0]).toBeVisible();
  expect(screen.getByText("old → new")).toBeVisible();
  expect(screen.getByText("Check by hand: candidate")).toBeVisible();
  expect(screen.getByText(/Resolved/)).not.toBeVisible();
  const user = userEvent.setup();
  await user.click(screen.getAllByRole("button", { name: "Close" })[0]);
  expect(screen.getByRole("button", { name: "Confirm close" })).toBeDisabled();
  await user.type(screen.getByLabelText("Reason"), "Fixed");
  await user.click(screen.getByRole("button", { name: "Confirm close" }));
  await vi.waitFor(() =>
    expect(close).toHaveBeenCalledWith(
      expect.objectContaining({
        threadId: "one",
        revision: 3,
        reason: "Fixed",
        etag: '"one:3"',
      }),
    ),
  );
});

it("only lists comments when not writable and retries failed reads", async () => {
  const h = createHarness();
  const read = vi.spyOn(h.client, "designThreads").mockRejectedValueOnce(new Error()).mockResolvedValue([]);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DesignComments
          projectId={h.projectId}
          requestId="request"
          digest="digest"
          writable={false}
          objects={[]}
        />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Comments could not be read");
  expect(screen.queryByRole("button", { name: "Add comment" })).toBeNull();
  await userEvent.setup().click(screen.getByRole("button", { name: "Try again" }));
  await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  expect(screen.queryByRole("alert")).toBeNull();
});

it("preserves text when the reviewed snapshot changes", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "designThreads").mockResolvedValue([]);
  const panel = (digest: string) => (
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DesignComments
          projectId={h.projectId}
          requestId="request"
          digest={digest}
          writable
          objects={[{ kind: "token", id: "color", name: "color" }]}
        />
      </StudioProvider>
    </LocaleProvider>
  );
  const { rerender } = render(panel("first"));
  await userEvent.setup().type(screen.getByLabelText("Comment text"), "Draft");
  rerender(panel("second"));
  expect(screen.getByLabelText("Comment text")).toHaveValue("Draft");
});

it("keeps text when a command result is unknown", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "designThreads").mockResolvedValue([]);
  vi.spyOn(h.client, "openDesignThread").mockRejectedValue(new Error());
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <DesignComments
          projectId={h.projectId}
          requestId="request"
          digest="digest"
          writable
          objects={[{ kind: "token", id: "color", name: "color" }]}
        />
      </StudioProvider>
    </LocaleProvider>,
  );
  const user = userEvent.setup();
  await user.selectOptions(screen.getByLabelText("Kind"), "token");
  await user.type(screen.getByLabelText("Comment text"), "Keep unknown");
  await user.click(screen.getByRole("button", { name: "Add comment" }));
  await screen.findByRole("button", { name: /try again|retry/i });
  expect(screen.getByLabelText("Comment text")).toHaveValue("Keep unknown");
});
