import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { PauseAllPreview } from "@/lib/studio-client";
import { createHarness } from "@/lib/fixture/test-harness";
import { RequestList } from "@/features/requests/request-list";
import { renderRequest } from "@/features/requests/test-support";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

const preview = (digest: string): PauseAllPreview => ({
  digest,
  requests: [
    {
      id: "r1",
      key: "REQ-071",
      title: "A long request title",
      status: "running",
      revision: 3,
      running: true,
    },
  ],
  inProgress: [
    {
      id: "r2",
      key: "REQ-072",
      title: "Finishing merge",
      status: "pr_open",
      revision: 2,
      running: false,
      reason: "merge_in_progress",
    },
  ],
});

it("confirms the displayed digest and refreshes the request list after success", async () => {
  const h = createHarness();
  const pausePreview = vi.spyOn(h.client, "pausePreview").mockResolvedValue(preview("digest-shown"));
  const pauseAll = vi.spyOn(h.client, "pauseAll").mockResolvedValue({
    kind: "recorded",
    value: {
      results: [
        { id: "r1", key: "REQ-071", result: "pausing" },
        { id: "r2", key: "REQ-072", result: "merge_in_progress" },
      ],
    },
  });
  renderRequest(<RequestList />, h);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Pause all" }));
  expect(await screen.findByText(/A long request title/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Confirm pause" }));
  await waitFor(() =>
    expect(pauseAll).toHaveBeenCalledWith(expect.objectContaining({ digest: "digest-shown" })),
  );
  expect(await screen.findByRole("status")).toHaveTextContent("Will stop after the current step");
  expect(pausePreview).toHaveBeenCalledTimes(1);
});

it("re-previews a stale digest and requires a second explicit confirmation", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "pausePreview")
    .mockResolvedValueOnce(preview("old"))
    .mockResolvedValueOnce({ ...preview("new"), inProgress: [] });
  const pauseAll = vi.spyOn(h.client, "pauseAll").mockResolvedValue({ kind: "stale", currentRevision: 4 });
  renderRequest(<RequestList />, h);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Pause all" }));
  await user.click(await screen.findByRole("button", { name: "Confirm pause" }));
  expect(await screen.findByText("The request list changed. Review it and confirm again.")).toBeVisible();
  expect(pauseAll).toHaveBeenCalledTimes(1);
  expect(pauseAll).toHaveBeenCalledWith(expect.objectContaining({ digest: "old" }));
  expect(screen.getByRole("button", { name: "Confirm pause" })).toBeEnabled();
});

it("retries an unknown result with the same idempotency key and digest", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "pausePreview").mockResolvedValue(preview("stable"));
  const pauseAll = vi
    .spyOn(h.client, "pauseAll")
    .mockRejectedValueOnce(new Error("response_lost"))
    .mockResolvedValueOnce({
      kind: "recorded",
      value: {
        results: [
          { id: "r1", key: "REQ-071", result: "paused" },
          { id: "r2", key: "REQ-072", result: "merge_in_progress" },
        ],
      },
    });
  renderRequest(<RequestList />, h);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Pause all" }));
  await user.click(screen.getByRole("button", { name: "Confirm pause" }));
  await user.click(await screen.findByRole("button", { name: "Retry same pause" }));
  await waitFor(() => expect(pauseAll).toHaveBeenCalledTimes(2));
  expect(pauseAll.mock.calls[0][0]).toMatchObject({ digest: "stable" });
  expect(pauseAll.mock.calls[1][0]).toMatchObject({
    digest: "stable",
    idempotencyKey: pauseAll.mock.calls[0][0].idempotencyKey,
  });
});

it("shows an empty preview without confirmation and retries preview loading errors", async () => {
  const h = createHarness();
  const pausePreview = vi
    .spyOn(h.client, "pausePreview")
    .mockRejectedValueOnce(new Error("response_lost"))
    .mockResolvedValue({ digest: "empty", requests: [], inProgress: [] });
  renderRequest(<RequestList />, h);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Pause all" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the pause preview.");
  await user.click(screen.getByRole("button", { name: "Retry preview" }));
  expect(await screen.findByText("Nothing is running or waiting to be paused.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Confirm pause" })).not.toBeInTheDocument();
  expect(pausePreview).toHaveBeenCalledTimes(2);
});

it("offers nothing to confirm when every open request is finishing on its own", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "pausePreview").mockResolvedValue({ ...preview("d"), requests: [] });
  renderRequest(<RequestList />, h);
  await userEvent.click(await screen.findByRole("button", { name: "Pause all" }));
  expect(await screen.findByText(/Finishing merge ·/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Confirm pause" })).not.toBeInTheDocument();
});

it("says that nothing changed when the command is refused", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "pausePreview").mockResolvedValue(preview("d"));
  vi.spyOn(h.client, "pauseAll").mockResolvedValue({ kind: "blocked", reasons: ["not_applicable"] });
  renderRequest(<RequestList />, h);
  await userEvent.click(await screen.findByRole("button", { name: "Pause all" }));
  await userEvent.click(await screen.findByRole("button", { name: "Confirm pause" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Nothing changed");
  expect(screen.queryByRole("button", { name: "Retry same pause" })).not.toBeInTheDocument();
});

it("disables Pause all in an offline read-only session", async () => {
  const h = createHarness();
  renderRequest(<RequestList />, h);
  await screen.findByRole("button", { name: "Pause all" });
  h.setOffline(true);
  window.dispatchEvent(new Event("offline"));
  await waitFor(() => expect(screen.getByRole("button", { name: "Pause all" })).toBeDisabled());
});
