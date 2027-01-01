import userEvent from "@testing-library/user-event";
import { fireEvent, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import type { CommandResult } from "@/lib/studio-client";
import { RequestDetail } from "./request-detail";
import { RequestList } from "./request-list";
import { renderRequest, requestHarness } from "./test-support";
import { createHarness } from "@/lib/fixture/test-harness";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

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
)(
  "shows the fetched base and failed refresh on the request in %s",
  async (locale, label, time, warning, error) => {
    const clock = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-12-29T00:02:00Z"));
    const h = requestHarness();
    const snapshot = await h.client.snapshot(h.projectId);
    const request = snapshot.requests.find((item) => item.data.key === "REQ-071")!;
    Object.assign(request, {
      baseSha: "8d2ab70" + "a".repeat(33),
      baseFetchedAt: "2026-12-29T00:00:00Z",
      baseRefreshError: error,
    });
    vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
    renderRequest(<RequestDetail requestKey="REQ-071" />, h, locale);
    const region = await screen.findByRole("region", { name: label });
    expect(region).toHaveTextContent("8d2ab70");
    expect(await screen.findByText(time)).toBeVisible();
    if (error) expect(screen.getByText(warning)).toBeVisible();
    else expect(screen.queryByText(warning)).not.toBeInTheDocument();
    expect(screen.queryByText("network_failed")).not.toBeInTheDocument();
    clock.mockRestore();
  },
);
afterEach(() => {
  cleanup();
  document.body.style.pointerEvents = "";
});

const cases = ["recorded", "pending", "blocked", "conflict", "stale", "precondition_required"] as const;
type ResultKind = (typeof cases)[number];

function resultForCreate(kind: ResultKind): CommandResult<{ key: string }> {
  if (kind === "recorded") return { kind, value: { key: "REQ-999" } };
  if (kind === "pending") return { kind, statusUrl: "/commands/1" };
  if (kind === "blocked") return { kind, reasons: ["waiting_on_gate"] };
  if (kind === "conflict") return { kind, code: "idempotency_conflict" };
  if (kind === "stale") return { kind, currentRevision: 3 };
  return { kind, reloadUrl: "/requests/REQ-071" };
}

function resultForControl(kind: ResultKind): CommandResult<{ requestId: string; revision: number }> {
  if (kind === "recorded") return { kind, value: { requestId: "request", revision: 2 } };
  if (kind === "pending") return { kind, statusUrl: "/commands/1" };
  if (kind === "blocked") return { kind, reasons: ["waiting_on_gate"] };
  if (kind === "conflict") return { kind, code: "idempotency_conflict" };
  if (kind === "stale") return { kind, currentRevision: 3 };
  return { kind, reloadUrl: "/requests/REQ-071" };
}

it.each(cases)("shows %s in the form and on the detail page", async (kind) => {
  const formHarness = requestHarness();
  vi.spyOn(formHarness.client, "createRequest").mockResolvedValue(resultForCreate(kind));
  const form = renderRequest(<RequestList />, formHarness);
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Example" } });
  fireEvent.click(screen.getByRole("radio", { name: /Small change/ }));
  fireEvent.click(screen.getByRole("button", { name: "Create request" }));
  const messages: Record<string, string> = {
    recorded: "Recorded.",
    pending: "Pending.",
    blocked: "Blocked: Waiting for approval",
    conflict: "The command conflicts with an earlier command.",
    stale: "The request changed. Review the latest version.",
    precondition_required: "Reload before trying again.",
  };
  if (kind !== "recorded") expect(await screen.findByText(messages[kind])).toBeVisible();
  form.unmount();

  const detailHarness = requestHarness();
  vi.spyOn(detailHarness.client, "control").mockResolvedValue(resultForControl(kind));
  renderRequest(<RequestDetail requestKey="REQ-071" />, detailHarness);
  fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
  expect(await screen.findAllByText(messages[kind])).not.toHaveLength(0);
  if (kind === "pending") expect(screen.getByRole("button", { name: "Pause" })).toBeDisabled();
});

it("shows the unknown result after a rejected form command", async () => {
  const harness = requestHarness();
  vi.spyOn(harness.client, "createRequest").mockRejectedValue(new Error("lost"));
  const form = renderRequest(<RequestList />, harness);
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Example" } });
  fireEvent.click(screen.getByRole("radio", { name: /Small change/ }));
  fireEvent.click(screen.getByRole("button", { name: "Create request" }));
  expect(await screen.findByText("Result unknown, check again.")).toBeVisible();
  form.unmount();

  const detail = requestHarness();
  vi.spyOn(detail.client, "control").mockRejectedValue(new Error("lost"));
  renderRequest(<RequestDetail requestKey="REQ-071" />, detail);
  fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
  expect(await screen.findAllByText("Result unknown, check again.")).not.toHaveLength(0);
});

it.each([true, false, undefined])("shows the moved-base notice only when %s", async (waitingForBase) => {
  const harness = requestHarness();
  const snapshot = await harness.client.snapshot(harness.projectId);
  const request = snapshot.requests.find((item) => item.data.key === "REQ-071")!;
  if (waitingForBase === undefined) delete request.waitingForBase;
  else request.waitingForBase = waitingForBase;
  vi.spyOn(harness.client, "snapshot").mockResolvedValue(snapshot);
  renderRequest(<RequestDetail requestKey="REQ-071" />, harness);
  const notice =
    "The target branch moved. Checking whether the approved plan still applies before the final checks.";
  await screen.findAllByText(/REQ-071/); // trang đã tải xong
  if (waitingForBase) expect(await screen.findByText(notice)).toBeVisible();
  else expect(screen.queryByText(notice)).not.toBeInTheDocument();
});

it("preserves form input and shows unknown blocked reasons and field limits", async () => {
  const harness = requestHarness();
  vi.spyOn(harness.client, "createRequest").mockResolvedValue({
    kind: "blocked",
    reasons: ["future_reason" as Extract<CommandResult<unknown>, { kind: "blocked" }>["reasons"][number]],
  });
  renderRequest(<RequestList />, harness);
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  const title = screen.getByLabelText("Title");
  const description = screen.getByLabelText("Description");
  expect(title).toHaveAttribute("maxLength", "200");
  expect(description).toHaveAttribute("maxLength", "10000");
  fireEvent.change(title, { target: { value: "Example" } });
  fireEvent.change(description, { target: { value: "Keep this text" } });
  fireEvent.click(screen.getByRole("radio", { name: /Small change/ }));
  fireEvent.click(screen.getByRole("button", { name: "Create request" }));
  expect(await screen.findByText(/future_reason/)).toBeVisible();
  expect(description).toHaveValue("Keep this text");
});

it.each(["failed", "blocked", "running", "paused", "cancelled"] as const)(
  "shows request retry only for eligible status %s",
  async (status) => {
    const h = requestHarness();
    const snapshot = await h.client.snapshot(h.projectId);
    const request = snapshot.requests.find((r) => r.data.key === "REQ-071")!;
    request.data.status = status;
    snapshot.tasks = snapshot.tasks.filter((t) => t.data.request_id !== request.data.request_id);
    vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
    renderRequest(<RequestDetail requestKey="REQ-071" />, h);
    await screen.findByRole("heading", { name: /REQ-071/ });
    expect(screen.queryByRole("button", { name: "Retry" }) !== null).toBe(
      status === "failed" || status === "blocked",
    );
  },
);

it("hides request retry when a task has failed", async () => {
  const h = requestHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const r = snapshot.requests.find((v) => v.data.key === "REQ-071")!;
  r.data.status = "failed";
  const task = snapshot.tasks.find((t) => t.data.request_id === r.data.request_id)!;
  task.data.status = "failed";
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  renderRequest(<RequestDetail requestKey="REQ-071" />, h);
  await screen.findByRole("heading", { name: /REQ-071/ });
  expect(screen.queryAllByRole("button", { name: "Retry" })).toHaveLength(1);
});

it.each(["recorded", "blocked"] as const)("activates retry and displays %s result", async (kind) => {
  const h = requestHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const r = snapshot.requests.find((v) => v.data.key === "REQ-071")!;
  r.data.status = "failed";
  snapshot.tasks = snapshot.tasks.filter((t) => t.data.request_id !== r.data.request_id);
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  const control = vi.spyOn(h.client, "control").mockResolvedValue(resultForControl(kind));
  renderRequest(<RequestDetail requestKey="REQ-071" />, h);
  const button = await screen.findByRole("button", { name: "Retry" });
  button.focus();
  await userEvent.keyboard("{Enter}");
  expect(
    await screen.findByText(kind === "recorded" ? "Recorded." : "Blocked: Waiting for approval"),
  ).toBeVisible();
  expect(control).toHaveBeenCalledWith(expect.objectContaining({ action: "retry" }));
});

it.each([
  [
    "en",
    "no_test_suite",
    "This project has no test suite YuCrew can run (pytest, node:test or Vitest). Add one, then retry.",
  ],
  [
    "vi",
    "no_test_suite",
    "Project này chưa có bộ kiểm thử YuCrew có thể chạy (pytest, node:test hoặc Vitest). Hãy thêm một bộ, rồi thử lại.",
  ],
  ["en", "approval_invalid", "The approval is no longer valid; approve again."],
  ["vi", "base_changed", "Nhánh gốc đã đổi so với bản kế hoạch."],
  [
    "en",
    "dependencies_disabled",
    "The checks need the project's npm packages, but installing packages is turned off.",
  ],
  ["en", "library_revoked", "The pinned library content was withdrawn for rights or safety reasons."],
  ["vi", "library_revoked", "Nội dung thư viện đã ghim bị thu hồi vì quyền sử dụng hoặc an toàn."],
  ["en", "future_reason", "This request is blocked."],
] as const)("shows translated or general reason in %s", async (locale, reason, message) => {
  const h = requestHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const r = snapshot.requests.find((v) => v.data.key === "REQ-071")!;
  r.data.status = "blocked";
  r.blockedReason = reason;
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  renderRequest(<RequestDetail requestKey="REQ-071" />, h, locale);
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByText(reason)).not.toBeInTheDocument();
});

it.each([
  ["approval_invalid", "Bản duyệt không còn hiệu lực, cần duyệt lại."],
  ["base_changed", "Nhánh gốc đã đổi so với bản kế hoạch."],
  ["reconciliation_required", "Cần đối soát kết quả trước."],
  ["input_missing", "Thiếu đầu vào cho bước kế"],
  ["unsupported_stage", "Bước này chưa được hỗ trợ"],
  ["artifact_invalid", "Kết quả bước không hợp lệ"],
  ["invalid_task_dependencies", "Kế hoạch có task phụ thuộc vòng tròn hoặc phụ thuộc task không tồn tại"],
  ["retry_limit", "Đã hết lượt thử"],
  ["template_changed", "Template không còn khớp với bản bạn đã đồng ý."],
  ["base_moved", "Nhánh gốc không còn là commit khởi tạo."],
  ["test_fail", "Kiểm tra không đạt."],
  ["security_blocked", "Kiểm bảo mật không đạt."],
  ["review_changes", "Bước rà soát yêu cầu sửa."],
  ["environment_missing", "Thiếu môi trường để chạy bước này."],
  ["dependencies_disabled", "Bước kiểm tra cần các gói npm của project, nhưng việc cài gói đang tắt."],
  ["lockfile_missing", "Bước kiểm tra cần các gói npm của project, nhưng thiếu file package-lock.json."],
  ["lockfile_unsupported", "Không thể cài gói an toàn từ file package-lock.json của project này."],
  ["dependencies_failed", "Không cài được các gói npm của project nên chưa chạy kiểm tra."],
  ["dependencies_too_large", "Các gói npm của project vượt giới hạn dung lượng nên chưa chạy kiểm tra."],
] as const)("shows Vietnamese reason %s and retry label", async (reason, message) => {
  const h = requestHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-071")!;
  request.data.status = "blocked";
  request.blockedReason = reason;
  snapshot.tasks = snapshot.tasks.filter((task) => task.data.request_id !== request.data.request_id);
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  renderRequest(<RequestDetail requestKey="REQ-071" />, h, "vi");
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.getByRole("button", { name: "Thử lại" })).toBeVisible();
});

it("explains an incompatible agent version on the form", async () => {
  const h = requestHarness();
  vi.spyOn(h.client, "createRequest").mockResolvedValue({
    kind: "blocked",
    reasons: ["snapshot_incompatible"],
  });
  renderRequest(<RequestList />, h);
  fireEvent.click(await screen.findByRole("button", { name: "New request" }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Example" } });
  fireEvent.click(screen.getByRole("radio", { name: /Small change/ }));
  fireEvent.click(screen.getByRole("button", { name: "Create request" }));
  expect(
    await screen.findByText(
      "The active agent version cannot run with this version of YuCrew. New requests will be blocked.",
    ),
  ).toBeVisible();
});

it("refuses creation in Vietnamese without changing the fixture", async () => {
  const h = createHarness({ agentVersionState: "snapshot_incompatible" });
  const before = h.currentSequence();
  renderRequest(<RequestList />, h, "vi");
  fireEvent.click(await screen.findByRole("button", { name: /Yêu cầu mới/i }));
  fireEvent.change(screen.getByLabelText("Tiêu đề"), { target: { value: "Example" } });
  fireEvent.click(screen.getByRole("radio", { name: /Thay đổi nhỏ/i }));
  fireEvent.click(screen.getByRole("button", { name: /Tạo yêu cầu/i }));
  expect(
    await screen.findByText(
      "Phiên bản agent đang dùng không chạy được với bản YuCrew này. Yêu cầu mới sẽ bị chặn.",
    ),
  ).toBeVisible();
  expect(h.currentSequence()).toBe(before);
});
