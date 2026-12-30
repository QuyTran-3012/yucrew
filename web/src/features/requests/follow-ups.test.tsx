import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { WritableScope } from "@/components/async-state";
import { createHarness } from "@/lib/fixture/test-harness";
import { renderRequest } from "./test-support";
import { FollowUps } from "./follow-ups";

it("shows an existing draft and the remark as text", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "followUps").mockResolvedValue({
    items: [
      {
        key: "x",
        title: "<b>Remark</b>",
        why: "reason",
        reviewArtifactId: "a",
        created: { id: "d", key: "REQ-2", status: "queued", draft: true },
      },
    ],
  });
  renderRequest(<FollowUps projectId={h.projectId} requestId="r1" etag="e" />, h);
  expect(await screen.findByText("<b>Remark</b>")).toBeVisible();
  expect(screen.getByRole("link", { name: /REQ-2/ })).toBeVisible();
});

it("creates a draft once and shows its link", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "followUps").mockResolvedValue({
    items: [{ key: "x", title: "Remark", why: "reason", reviewArtifactId: "a", created: null }],
  });
  const create = vi
    .spyOn(h.client, "createFollowUp")
    .mockResolvedValue({ kind: "recorded", value: { id: "d", key: "REQ-3", status: "queued", draft: true } });
  renderRequest(<FollowUps projectId={h.projectId} requestId="r1" etag="e" />, h);
  await userEvent.setup().click(await screen.findByRole("button", { name: "Create draft" }));
  expect(await screen.findByRole("link", { name: "REQ-3" })).toBeVisible();
  expect(create).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: "Create draft" })).not.toBeInTheDocument();
});

it("does not create a draft without permission", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "followUps").mockResolvedValue({
    items: [{ key: "x", title: "Remark", why: "reason", reviewArtifactId: "a", created: null }],
  });
  const create = vi.spyOn(h.client, "createFollowUp");
  renderRequest(
    <WritableScope writable={false}>
      <FollowUps projectId={h.projectId} requestId="r1" etag="e" />
    </WritableScope>,
    h,
  );
  expect(await screen.findByRole("button", { name: "Create draft" })).toBeDisabled();
  expect(create).not.toHaveBeenCalled();
});
