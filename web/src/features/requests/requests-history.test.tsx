import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { RequestDetail } from "./request-detail";
import { RequestList } from "./request-list";
import { RequestVersions } from "./request-versions";
import { designChanges } from "./revision-diff";
import { renderRequest, requestHarness } from "./test-support";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
afterEach(() => cleanup());

it("shows a PR number and head SHA without a revision in PR history", async () => {
  const harness = requestHarness();
  const snapshot = await harness.client.snapshot(harness.projectId);
  const request = snapshot.requests.find((item) => item.data.key === "REQ-075")!;
  const gate = snapshot.gates.find(
    (item) => item.requestId === request.data.request_id && item.gate === "pr",
  )!;
  await harness.client.decide({
    projectId: harness.projectId,
    idempotencyKey: "approve-pr-for-history",
    requestId: request.data.request_id,
    gateRunId: gate.gateRunId,
    gate: "pr",
    revision: gate.revision,
    etag: gate.etag,
    digest: gate.digest,
    decision: "approve",
  });
  renderRequest(<RequestDetail requestKey="REQ-075" />, harness);
  const history = (await screen.findByRole("heading", { name: "Approvals history" })).parentElement!;
  expect(history).toHaveTextContent("PR 75");
  expect(history).toHaveTextContent(request.headSha!.slice(0, 7));
  const prEntry = screen.getByRole("link", { name: "PR" }).closest("li")!;
  expect(prEntry).not.toHaveTextContent("Revision");
});

it("shows both carried-over SHAs and the rule sentence for REQ-076", async () => {
  const harness = requestHarness();
  const snapshot = await harness.client.snapshot(harness.projectId);
  const request = snapshot.requests.find((item) => item.data.key === "REQ-076")!;
  const carryover = request.carryovers[0].data;
  renderRequest(<RequestDetail requestKey="REQ-076" />, harness);
  const history = (await screen.findByRole("heading", { name: "Approvals history" })).parentElement!;
  expect(history).toHaveTextContent("This approval stays valid by rule; it is not a new approval.");
  expect(history).toHaveTextContent(carryover.from_base_sha.slice(0, 7));
  expect(history).toHaveTextContent(carryover.to_base_sha.slice(0, 7));
});

it("renders the request form in Vietnamese", async () => {
  renderRequest(<RequestList />, requestHarness(), "vi");
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Yêu cầu mới" }));
  expect(screen.getByLabelText("Tiêu đề")).toBeVisible();
  expect(screen.getByRole("button", { name: "Tạo yêu cầu" })).toBeVisible();
});

it("renders request history in Vietnamese", async () => {
  renderRequest(<RequestDetail requestKey="REQ-076" />, requestHarness(), "vi");
  const history = (await screen.findByRole("heading", { name: "Lịch sử phê duyệt" })).parentElement!;
  expect(history).toHaveTextContent(
    "Phê duyệt này vẫn có hiệu lực theo quy tắc; đây không phải phê duyệt mới.",
  );
});

it("shows a changed design revision and the sent-back comment once", async () => {
  const harness = requestHarness();
  const before = await harness.client.snapshot(harness.projectId);
  const request = before.requests.find((item) => item.data.key === "REQ-074")!;
  const gate = before.gates.find((item) => item.gateRunId === "AP-DESIGN-1")!;
  await harness.client.decide({
    projectId: harness.projectId,
    idempotencyKey: "design-review-again",
    requestId: request.data.request_id,
    gateRunId: gate.gateRunId,
    gate: "design",
    revision: gate.revision,
    etag: gate.etag,
    digest: gate.digest,
    decision: "request_changes",
    comment: "Please tighten the menu spacing.",
  });
  let after = await harness.client.snapshot(harness.projectId);
  for (
    let count = 0;
    count < 8 &&
    after.requests.find((item) => item.data.key === "REQ-074")!.designs.length <= request.designs.length;
    count++
  ) {
    const current = after.requests.find((item) => item.data.key === "REQ-074")!;
    await harness.client.simulation!.advance({
      projectId: harness.projectId,
      idempotencyKey: `advance-design-${count}`,
      requestId: current.data.request_id,
      revision: current.revision,
      etag: current.etag,
    });
    after = await harness.client.snapshot(harness.projectId);
  }
  const latest = after.requests.find((item) => item.data.key === "REQ-074")!;
  expect(latest.designs.length).toBeGreaterThan(request.designs.length);
  expect(
    designChanges(
      after.artifacts.filter((artifact) => request.designs.at(-1)!.artifactIds.includes(artifact.data.id)),
      after.artifacts.filter((artifact) => latest.designs.at(-1)!.artifactIds.includes(artifact.data.id)),
    ),
  ).toBeDefined();
  renderRequest(<RequestVersions request={latest} snapshot={after} />, harness);
  expect((await screen.findAllByText(/Changed fields:/))[0]).toBeVisible();
  expect(screen.getAllByText("Please tighten the menu spacing.")).toHaveLength(1);
});
