import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { ApprovalDetail } from "./approval-detail";
import { ApprovalList } from "./approval-list";
import { ConnectedShell } from "@/app/(console)/console-shell";
vi.mock("next/navigation", async (original) => ({
  ...(await original<typeof import("next/navigation")>()),
  usePathname: () => "/approvals",
}));

beforeAll(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});
function mount(id?: string, locale = "en", harness = createHarness()) {
  localStorage.setItem("aegisflow.locale", locale);
  render(
    <LocaleProvider>
      <StudioProvider client={harness.client}>
        {id ? <ApprovalDetail id={id} /> : <ApprovalList filter={null} />}
      </StudioProvider>
    </LocaleProvider>,
  );
  return harness;
}
describe("approval review", () => {
  it("lists open manager questions with a link to the run", async () => {
    mount();
    expect(await screen.findByRole("heading", { name: "The Manager needs your decision" })).toBeVisible();
    expect(screen.getByRole("link", { name: /View run · REQ-072/ })).toHaveAttribute(
      "href",
      "/runs/REQ-072?project=fixture-workspace",
    );
    expect(screen.getByText("6 pending")).toBeVisible();
    expect(screen.getByRole("link", { name: /View run · REQ-072/ })).toHaveClass("block");
  });
  it("counts questions in the menu and removes the count after an answer", async () => {
    const h = createHarness();
    localStorage.setItem("aegisflow.locale", "en");
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <ConnectedShell source="fixture">
            <ApprovalList filter={null} />
          </ConnectedShell>
        </StudioProvider>
      </LocaleProvider>,
    );
    const card = await screen.findByRole("heading", { name: "The Manager needs your decision" });
    expect(await screen.findByText("6 pending")).toBeVisible();
    expect(screen.getAllByRole("link", { name: /Approvals.*6/ }).length).toBeGreaterThan(0);
    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: /Filter by status/ }));
    await user.click(screen.getByRole("button", { name: "Answer and continue" }));
    expect(await screen.findByText("5 pending")).toBeVisible();
    expect(card).toHaveTextContent("Your answer to the Manager");
    expect(await screen.findByRole("heading", { name: "Your answer to the Manager" })).toBeVisible();
  });
  it("reloads the latest question after a stale answer", async () => {
    const h = createHarness();
    const list = (await h.client.managerQuestions())!;
    const old = list.items[0].question;
    const latest = {
      ...old,
      revision: 2,
      etag: '"new"',
      question: "Updated question",
      options: old.options.map((o) => ({ ...o, label: `New ${o.label}` })),
    };
    vi.spyOn(h.client, "managerWork").mockResolvedValue({
      enabled: true,
      used: 0,
      limit: 10,
      perTask: 3,
      fixes: [],
      question: latest,
    });
    const send = vi
      .spyOn(h.client, "answerManagerQuestion")
      .mockResolvedValueOnce({ kind: "stale" })
      .mockResolvedValue({ kind: "recorded", value: { revision: 3 } });
    mount(undefined, "en", h);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("radio", { name: /Filter by status/ }));
    await user.click(screen.getByRole("button", { name: "Answer and continue" }));
    await user.click(await screen.findByRole("button", { name: "Review latest" }));
    expect(await screen.findByText("Updated question")).toBeVisible();
    await user.click(screen.getByRole("radio", { name: /New Filter by status/ }));
    await user.click(screen.getByRole("button", { name: "Answer and continue" }));
    expect(send.mock.calls[1][0]).toMatchObject({ revision: 2, etag: '"new"' });
  });
  it("reports when the latest question is no longer open", async () => {
    const h = createHarness();
    vi.spyOn(h.client, "managerWork").mockResolvedValue(null);
    vi.spyOn(h.client, "answerManagerQuestion").mockResolvedValue({ kind: "stale" });
    mount(undefined, "en", h);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("radio", { name: /Filter by status/ }));
    await user.click(screen.getByRole("button", { name: "Answer and continue" }));
    expect(await screen.findByText("This question is no longer open.")).toBeVisible();
  });
  it("reloads the latest question when checking an unknown outcome", async () => {
    const h = createHarness();
    const item = (await h.client.managerQuestions())!.items[0];
    const latest = { ...item.question, revision: 2, etag: '"new"', question: "Updated after check" };
    vi.spyOn(h.client, "managerWork").mockResolvedValue({
      enabled: true,
      used: 0,
      limit: 10,
      perTask: 3,
      fixes: [],
      question: latest,
    });
    vi.spyOn(h.client, "answerManagerQuestion").mockRejectedValue(new Error("offline"));
    mount(undefined, "en", h);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("radio", { name: /Filter by status/ }));
    await user.click(screen.getByRole("button", { name: "Answer and continue" }));
    await user.click(await screen.findByRole("button", { name: /Check/ }));
    expect(await screen.findByText("Updated after check")).toBeVisible();
  });
  it("shows the question in Vietnamese", async () => {
    mount(undefined, "vi");
    expect(await screen.findByRole("heading", { name: "Manager cần bạn quyết" })).toBeVisible();
    expect(screen.getByRole("link", { name: /Xem run · REQ-072/ })).toBeVisible();
  });
  it("renders manager text as plain text", async () => {
    const h = createHarness();
    const result = (await h.client.managerQuestions())!;
    result.items[0].question.stuck = "<img src=x> **unsafe**";
    vi.spyOn(h.client, "managerQuestions").mockResolvedValue(result);
    mount(undefined, "en", h);
    expect(await screen.findByText("<img src=x> **unsafe**")).toBeVisible();
    expect(document.querySelector("img[src=x]")).toBeNull();
  });
  it("shows request keys, separates issues and history", async () => {
    mount();
    expect(await screen.findByRole("heading", { name: "Waiting for a decision" })).toBeVisible();
    expect(await screen.findByText("6 pending")).toBeVisible();
    expect(screen.getByRole("heading", { name: "Issues" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "History" })).toBeVisible();
    expect(screen.getAllByRole("link", { name: /REQ-071/ }).length).toBeGreaterThan(0);
    expect(screen.queryByText("AP-PLAN-1")).not.toBeInTheDocument();
  });
  it("opens a task comment on request", async () => {
    const user = userEvent.setup();
    mount("AP-PLAN-1");
    const button = (await screen.findAllByRole("button", { name: /Add comment/ }))[0];
    await user.click(button);
    expect(screen.getAllByRole("textbox").length).toBeGreaterThan(1);
  });
  it("shows plan evidence and requires a comment at the field", async () => {
    const user = userEvent.setup();
    mount("AP-PLAN-1");
    await screen.findByRole("button", { name: "Approve plan v2" });
    for (const name of ["Acceptance criteria", "Tasks", "Source tree", "Dependencies", "Requirements"])
      expect(screen.getByRole("heading", { name })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Request changes" }));
    expect(screen.getByLabelText("Comment")).toHaveFocus();
    expect(screen.getByText("Explain what needs to change.")).toBeVisible();
  });
  it("records a single decision on a double click and renders HTML comments as text", async () => {
    const user = userEvent.setup();
    const h = mount("AP-PLAN-1");
    const input = await screen.findByLabelText("Comment");
    const payload = "<img src=x onerror=alert(1)>";
    await user.type(input, payload);
    await user.dblClick(screen.getByRole("button", { name: "Request changes" }));
    expect(await screen.findByText("Decision recorded")).toBeVisible();
    expect(screen.getByText(payload)).toBeVisible();
    expect(document.querySelector("img[src=x]")).toBeNull();
    const snapshot = await h.client.snapshot(h.projectId);
    expect(snapshot.gates.filter((g) => g.gateRunId === "AP-PLAN-1" && g.state === "decided")).toHaveLength(
      1,
    );
  });
  it("locks a stale review across two clients and preserves the comment", async () => {
    const user = userEvent.setup();
    const h = mount("AP-PLAN-1");
    await user.type(await screen.findByLabelText("Comment"), "Keep my review");
    const second = h.secondTab();
    const s = await second.snapshot(h.projectId);
    const gate = s.gates.find((g) => g.gateRunId === "AP-PLAN-1")!;
    await second.decide({
      projectId: h.projectId,
      requestId: gate.requestId,
      gateRunId: gate.gateRunId,
      gate: gate.gate,
      revision: gate.revision,
      etag: gate.etag,
      digest: gate.digest,
      decision: "request_changes",
      comment: "Split the work",
      idempotencyKey: "other-review",
    });
    expect(await screen.findByRole("button", { name: "Review latest version" })).toBeVisible();
    expect(screen.getByLabelText("Comment")).toHaveValue("Keep my review");
    expect(screen.getByRole("button", { name: "Approve plan v2" })).toBeDisabled();
    expect(screen.getByRole("heading", { name: "What changed" })).toBeVisible();
  });
  it("has a Vietnamese not-found state", async () => {
    mount("unknown", "vi");
    expect(await screen.findByText("Không tìm thấy lượt phê duyệt.")).toBeVisible();
    expect(screen.getByRole("link", { name: "Về danh sách phê duyệt" })).toBeVisible();
  });
});

it.each(["AP-PLAN-1", "AP-DESIGN-1"])(
  "shows previous revision changes and feedback on opening %s",
  async (id) => {
    const h = mount(id);
    const snapshot = await h.client.snapshot(h.projectId);
    const gate = snapshot.gates.find((item) => item.gateRunId === id)!;
    const previous = snapshot.gates.find(
      (item) =>
        item.requestId === gate.requestId &&
        item.gate === gate.gate &&
        item.state === "decided" &&
        item.decision === "request_changes",
    );
    const region = await screen.findByRole("region", { name: "What changed" });
    expect(region).toBeVisible();
    expect(region).toHaveTextContent(previous!.comment!);
    expect(region).not.toHaveFocus();
  },
);

it("does not show previous changes on a first revision", async () => {
  mount("AP-PR-1");
  await screen.findByRole("button", { name: /Approve PR/ });
  expect(screen.queryByRole("region", { name: "What changed" })).not.toBeInTheDocument();
});

it.each(["AP-PLAN-1", "AP-DESIGN-1"])(
  "does not compare a first plan or design revision for %s",
  async (id) => {
    const h = createHarness();
    const snapshot = await h.client.snapshot(h.projectId);
    const gate = snapshot.gates.find((item) => item.gateRunId === id)!;
    const request = snapshot.requests.find((item) => item.data.request_id === gate.requestId)!;
    const targetRevision = gate.gate === "plan" ? request.plans[0].revision : request.designs[0].revision;
    vi.spyOn(h.client, "snapshot").mockResolvedValue({
      ...snapshot,
      gates: snapshot.gates.map((item) => (item.gateRunId === id ? { ...item, targetRevision } : item)),
    });
    mount(id, "en", h);
    await screen.findByRole("heading", { name: /REQ-0/ });
    expect(screen.queryByRole("region", { name: "What changed" })).not.toBeInTheDocument();
  },
);

it.each([
  [["claude", "codex"], "Allowed for this plan: Claude, Codex"],
  [["claude"], "Allowed for this plan: Claude"],
  [[], "No CLI was enabled when this plan was prepared."],
  [null, null],
] as const)("shows the approved CLI scope %s", async (clis, expected) => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gateRunId === "AP-PLAN-1")!;
  gate.enabledClis = clis ? [...clis] : null;
  h.client.snapshot = async () => structuredClone(snapshot);
  mount("AP-PLAN-1", "en", h);
  await screen.findByRole("button", { name: "Approve plan v2" });
  if (expected) {
    expect(screen.getByText(expected)).toBeVisible();
    expect(screen.getByText("A CLI enabled later is not used by this request.")).toBeVisible();
  } else {
    expect(screen.queryByText(/Allowed for this plan:/)).not.toBeInTheDocument();
  }
});
