import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { ApprovalDetail } from "./approval-detail";
import { ApprovalList } from "./approval-list";
import { validateSnapshot, validationErrors } from "@/lib/fixture/validation";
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
function renderReview(id: string, locale = "en", h = createHarness()) {
  localStorage.setItem("aegisflow.locale", locale);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ApprovalDetail id={id} />
      </StudioProvider>
    </LocaleProvider>,
  );
  return h;
}

it.each(
  (
    [
      [
        "en",
        "Base commit",
        "2 minutes ago",
        "GitHub could not be reached, so this may not be the latest commit.",
      ],
      [
        "vi",
        "Commit gốc",
        "2 phút trước",
        "Không thể kết nối GitHub, nên đây có thể chưa phải commit mới nhất.",
      ],
    ] as const
  ).flatMap((row) => [[...row, null] as const, [...row, "network_failed"] as const]),
)("shows base fetch evidence at the plan gate in %s", async (locale, label, time, warning, error) => {
  const clock = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-12-29T00:02:00Z"));
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((item) => item.gateRunId === "AP-PLAN-1")!;
  const request = snapshot.requests.find((item) => item.data.request_id === gate.requestId)!;
  Object.assign(request, { baseFetchedAt: "2026-12-29T00:00:00Z", baseRefreshError: error });
  const { knowledgeWaiting, ...stored } = snapshot;
  void knowledgeWaiting;
  expect(validateSnapshot({ ...stored, receipts: [] }), validationErrors()).toBe(true);
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  renderReview("AP-PLAN-1", locale, h);
  expect(await screen.findByRole("region", { name: label })).toHaveTextContent(request.baseSha!.slice(0, 7));
  expect(await screen.findByText(time)).toBeVisible();
  if (error) expect(screen.getByText(warning)).toBeVisible();
  else expect(screen.queryByText(warning)).not.toBeInTheDocument();
  clock.mockRestore();
});
it("shows design evidence, enlarges a local screenshot and returns focus", async () => {
  const user = userEvent.setup();
  renderReview("AP-DESIGN-1");
  await screen.findByRole("button", { name: /Approve design/ });
  for (const name of [
    "Design specification",
    "State and viewport gallery",
    "Tokens",
    "Components",
    "Design check",
  ])
    expect(screen.getByRole("heading", { name })).toBeVisible();
  expect(screen.getByText("Static HTML prototype. This design will be rebuilt in code.")).toBeVisible();
  const enlarge = screen.getAllByRole("button", { name: /Enlarge/ })[0];
  await user.click(enlarge);
  expect(screen.getByRole("dialog")).toBeVisible();
  expect(within(screen.getByRole("dialog")).getByRole("img")).toHaveAttribute(
    "src",
    expect.stringContaining("/fixture/design/"),
  );
  await user.keyboard("{Escape}");
  expect(enlarge).toHaveFocus();
});
it("selects a token comment and focuses its text", async () => {
  const user = userEvent.setup();
  const h = renderReview("AP-DESIGN-1");
  vi.spyOn(h.client, "designThreads").mockResolvedValue([]);
  await user.click(await screen.findByRole("button", { name: "Comment · space.menu" }));
  expect(screen.getByLabelText("Kind")).toHaveValue("token");
  expect(screen.getByLabelText("Object")).toHaveValue("space.menu");
  expect(screen.getByLabelText("Comment text")).toHaveFocus();
});
it("shows design comments as read only after a decision", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "designThreads").mockResolvedValue([]);
  renderReview("AP-DESIGN-1", "en", h);
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("Comment"), "Please revise");
  await user.click(screen.getByRole("button", { name: "Request changes" }));
  await screen.findByText("Decision recorded");
  expect(screen.getByRole("heading", { name: "Comments on this design" })).toBeVisible();
  expect(screen.queryByLabelText("Comment text")).toBeNull();
});
it("analyses dropped tasks without changing the plan and offers a comment", async () => {
  const user = userEvent.setup();
  const h = renderReview("AP-PLAN-1");
  const before = await h.client.snapshot(h.projectId);
  await user.selectOptions(
    await screen.findByRole("combobox", { name: "What if this task is dropped?" }),
    "TASK-412",
  );
  const table = within(screen.getByRole("region", { name: "Acceptance criteria" })).getByRole("table");
  const headers = within(table)
    .getAllByRole("columnheader")
    .slice(1)
    .map((h) => h.textContent);
  for (const row of within(table).getAllByRole("row").slice(1))
    expect(
      Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
    ).toEqual(headers);
  expect(screen.getByRole("heading", { name: "Criteria losing coverage" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Add impact to comment" }));
  expect(screen.getByLabelText("Comment")).toHaveValue(
    "What if this task is dropped?: TASK-412\nAffected tasks: TASK-412 · Wrap long note titles safely, TASK-413 · Keep keyboard selection visible\nCriteria losing coverage: AC-2 · Arrow keys keep the selected note visible, AC-4 · The note editor remains readable",
  );
  expect(await h.client.snapshot(h.projectId)).toEqual(before);
});
it("shows the PR evidence, literal unsafe filenames and diff, and waits for GitHub after approval", async () => {
  const user = userEvent.setup();
  const h = createHarness();
  const originalDelivery = h.client.getDelivery.bind(h.client);
  vi.spyOn(h.client, "getDelivery").mockImplementation(async (project, requestId) => ({
    ...(await originalDelivery(project, requestId)),
    merge: { state: "waiting", sha: null, source: null, verification: null, checkedAt: null },
    mergeReasons: ["base_moved"],
    carriedApprovals: [
      { gate: "plan", fromBaseSha: "a".repeat(40), toBaseSha: "b".repeat(40), changedFiles: 3 },
    ],
  }));
  const original = h.client.snapshot.bind(h.client);
  const payload = "<img src=x onerror=alert(1)>";
  vi.spyOn(h.client, "snapshot").mockImplementation(async (project) => {
    const s = await original(project);
    const gate = s.gates.find((g) => g.gateRunId === "AP-PR-1")!;
    const diff = s.diffs.findLast(
      (d) =>
        d.requestId === gate.requestId &&
        d.headSha === s.requests.find((r) => r.data.request_id === gate.requestId)?.headSha,
    )!;
    diff.files.push(payload);
    diff.text = `diff --git a/literal.ts b/literal.ts\n--- a/literal.ts\n+++ b/literal.ts\n@@ -1 +1 @@\n+${payload}\n-removed literal line`;
    return s;
  });
  renderReview("AP-PR-1", "en", h);
  await screen.findByRole("button", { name: /Approve PR/ });
  expect(await screen.findByText("Approved and waiting for GitHub to merge.")).toBeVisible();
  expect(screen.getByText("The target branch moved; checks are running again.")).toBeVisible();
  expect(screen.getByText(/approval still counts/)).toBeVisible();
  for (const name of [
    "Files",
    "Diff",
    "Test suites",
    "Acceptance criteria",
    "Browser QA",
    "Security",
    "Review",
    "Merge protection",
  ])
    expect(screen.getByRole("heading", { name })).toBeVisible();
  for (const name of ["Test suites", "Acceptance criteria"]) {
    const table = within(screen.getByRole("region", { name })).getByRole("table");
    const headers = within(table)
      .getAllByRole("columnheader")
      .slice(1)
      .map((h) => h.textContent);
    for (const row of within(table).getAllByRole("row").slice(1))
      expect(
        Array.from(row.querySelectorAll("td[data-label]"), (cell) => cell.getAttribute("data-label")),
      ).toEqual(headers);
  }
  expect(screen.getByText(payload)).toBeVisible();
  expect(screen.getByText(`+${payload}`)).toBeVisible();
  expect(document.querySelector("img[src=x]")).toBeNull();
  expect(
    within(screen.getByRole("row", { name: /Unit tests 8 8 0 0/ })).getAllByRole("cell", { name: "8" }),
  ).toHaveLength(2);
  await user.click(screen.getByRole("button", { name: /Approve PR/ }));
  expect(await screen.findByText("Approved, waiting for GitHub")).toBeVisible();
});
it("requires a reason to close the PR in Vietnamese", async () => {
  const user = userEvent.setup();
  renderReview("AP-PR-1", "vi");
  await user.click(await screen.findByRole("button", { name: "Đóng đề xuất hợp nhất" }));
  const dialog = screen.getByRole("dialog");
  await user.click(within(dialog).getByRole("button", { name: "Đóng đề xuất hợp nhất" }));
  expect(within(dialog).getByLabelText("Lý do đóng")).toHaveFocus();
  await user.type(within(dialog).getByLabelText("Lý do đóng"), "Phạm vi không còn cần thiết");
  await user.click(within(dialog).getByRole("button", { name: "Đóng đề xuất hợp nhất" }));
  expect(await within(dialog).findByText("Đã ghi nhận việc đóng đề xuất")).toBeVisible();
});
it("shows both original and current base SHAs for a carried plan without claiming a new approval", async () => {
  const h = createHarness();
  const s = await h.client.snapshot(h.projectId);
  const r = s.requests.find((r) => r.data.key === "REQ-076")!;
  const gate = s.gates.find((g) => g.requestId === r.data.request_id && g.gate === "plan")!;
  renderReview(gate.gateRunId, "en", h);
  expect(
    await screen.findByText(
      "The plan was approved on the earlier base and remains valid under the carryover rule. This is not a new approval.",
    ),
  ).toBeVisible();
  for (const sha of [r.carryovers[0].data.from_base_sha, r.carryovers[0].data.to_base_sha])
    expect(screen.getAllByText(sha.slice(0, 7)).length).toBeGreaterThan(0);
});
it("filters gates through the URL while retaining a separate issues section", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ApprovalList filter="design" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "Waiting for a decision" });
  expect(screen.getByRole("link", { name: "PR" })).toHaveAttribute("href", "/approvals?gate=pr");
  expect(screen.queryByRole("link", { name: /REQ-071/ })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Issues" })).toBeVisible();
});
it.each([
  ["en", "quota", "Out of quota"],
  ["vi", "quota", "Hết quota"],
  ["en", "future_code", "future_code"],
])("shows route reason in %s for %s", async (locale, reason, message) => {
  const h = createHarness();
  const original = h.client.snapshot.bind(h.client);
  vi.spyOn(h.client, "snapshot").mockImplementation(async (project) => {
    const s = await original(project);
    const gate = s.gates.find((g) => g.gateRunId === "AP-PLAN-1")!;
    Object.assign(gate, { runtime: { cli: "claude", available: false, reason } });
    return s;
  });
  renderReview("AP-PLAN-1", locale, h);
  expect(await screen.findByText(message)).toBeVisible();
});
it.each([
  ["en", "Ready to use."],
  ["vi", "Sẵn sàng dùng."],
])("shows the selected available CLI in %s", async (locale, message) => {
  const h = createHarness();
  const original = h.client.snapshot.bind(h.client);
  vi.spyOn(h.client, "snapshot").mockImplementation(async (project) => {
    const snapshot = await original(project);
    const gate = snapshot.gates.find((item) => item.gateRunId === "AP-PLAN-1")!;
    Object.assign(gate, { runtime: { cli: "claude", available: true, reason: null } });
    return snapshot;
  });
  renderReview("AP-PLAN-1", locale, h);
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.getByText(/claude/)).toBeVisible();
});

it.each([
  [
    "AP-PLAN-1",
    [
      ["Overview", "Workflow"],
      ["Tasks and dependencies", "Tasks"],
      ["Sources and requirements", "Acceptance criteria"],
    ],
  ],
  [
    "AP-DESIGN-1",
    [
      ["Overview", "Design specification"],
      ["Images and comments", "State and viewport gallery"],
      ["Design details", "Tokens"],
    ],
  ],
  [
    "AP-PR-1",
    [
      ["Overview", "Pull request"],
      ["Changes", "Files"],
      ["Checks", "Test suites"],
    ],
  ],
])("groups evidence in tabs for %s", async (id, groups) => {
  const user = userEvent.setup();
  window.history.replaceState(null, "", "/approvals/" + id);
  renderReview(id as string);
  await screen.findByRole("button", { name: /Approve/ });
  for (const [tab, heading] of groups as string[][]) {
    await user.click(screen.getByRole("tab", { name: new RegExp(`^${tab}`) }));
    const panel = screen.getByRole("tabpanel", { name: new RegExp(`^${tab}`) });
    expect(within(panel).getByRole("heading", { name: new RegExp(`^${heading}$`) })).toBeInTheDocument();
  }
});

it("opens checks and focuses the target of a verification link", async () => {
  const user = userEvent.setup();
  window.history.replaceState(null, "", "/approvals/AP-PR-1");
  renderReview("AP-PR-1");
  await screen.findByRole("button", { name: /Approve PR/ });
  await user.click(screen.getByRole("link", { name: /Test suites ·/ }));
  expect(screen.getByRole("tab", { name: /^Checks/ })).toHaveAttribute("aria-selected", "true");
  expect(document.getElementById("verify")).toHaveFocus();
});

it("retains a task comment across tabs and submits it with the decision", async () => {
  const user = userEvent.setup();
  window.history.replaceState(null, "", "/approvals/AP-PLAN-1");
  renderReview("AP-PLAN-1");
  await screen.findByRole("button", { name: /Approve plan/ });
  await user.click(screen.getByRole("tab", { name: /Tasks and dependencies/ }));
  await user.click(screen.getAllByRole("button", { name: /Add comment ·/ })[0]);
  const input = screen.getByLabelText(/Comment on TASK/);
  await user.type(input, "Keep this task note");
  await user.click(screen.getByRole("tab", { name: "Overview" }));
  await user.click(screen.getByRole("button", { name: "Request changes" }));
  expect(await screen.findByText("TASK-412: Keep this task note")).toBeInTheDocument();
});

it("shows an attention count for a failed suite in the closed checks tab", async () => {
  const h = createHarness();
  const original = h.client.snapshot.bind(h.client);
  vi.spyOn(h.client, "snapshot").mockImplementation(async (project) => {
    const snapshot = await original(project);
    const gate = snapshot.gates.find((item) => item.gateRunId === "AP-PR-1")!;
    const verify = snapshot.artifacts.findLast(
      (item) => item.data.request_id === gate.requestId && item.content.kind === "verify",
    );
    if (verify?.content.kind === "verify") verify.content.value.suites[0].failed = 1;
    return snapshot;
  });
  window.history.replaceState(null, "", "/approvals/AP-PR-1");
  renderReview("AP-PR-1", "en", h);
  expect(await screen.findByRole("tab", { name: /Checks 1 to check/ })).toHaveAttribute(
    "aria-selected",
    "false",
  );
});

it("does not show a count when plan criteria are covered", async () => {
  window.history.replaceState(null, "", "/approvals/AP-PLAN-1");
  renderReview("AP-PLAN-1");
  expect(await screen.findByRole("tab", { name: "Sources and requirements" })).toBeInTheDocument();
});

it("counts open design comments on their closed tab only", async () => {
  const h = createHarness();
  const threads = vi.spyOn(h.client, "designThreads").mockResolvedValue([]);
  window.history.replaceState(null, "", "/approvals/AP-DESIGN-1");
  renderReview("AP-DESIGN-1", "en", h);
  expect(await screen.findByRole("tab", { name: "Images and comments" })).toBeInTheDocument();
  cleanup();
  const thread = {
    id: "t1",
    targetKind: "token",
    targetId: "space.menu",
    body: "Wider",
    revision: 1,
    etag: "e",
    createdAt: "2026-12-28T00:00:00Z",
    closeReason: null,
    place: { state: "same", targetId: null, candidates: [] },
  };
  threads.mockResolvedValue([
    { ...thread, status: "open" },
    { ...thread, id: "t2", status: "closed", closeReason: "Done" },
  ] as unknown as Awaited<ReturnType<typeof h.client.designThreads>>);
  renderReview("AP-DESIGN-1", "en", h);
  expect(await screen.findByRole("tab", { name: "Images and comments 1 open" })).toBeInTheDocument();
});
it("shows no count on a pull request where every check passed", async () => {
  window.history.replaceState(null, "", "/approvals/AP-PR-1");
  renderReview("AP-PR-1");
  expect(await screen.findByRole("tab", { name: /^Checks/ })).toHaveAccessibleName("Checks");
});
