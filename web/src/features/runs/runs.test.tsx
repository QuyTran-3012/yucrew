import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ApiClientError } from "@/lib/api/errors";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider, useStudio } from "@/lib/studio-provider";
import { createFixtureClient } from "@/lib/fixture/fixture-client";
import { createHarness } from "@/lib/fixture/test-harness";
import { RequestDetail } from "@/features/requests/request-detail";
import { AttemptDetail } from "./attempt-detail";
import { RunDetail } from "./run-detail";
import { RunList } from "./run-list";

it("marks the request and its stuck task as waiting for an answer", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
        <RunList />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "The Manager needs your decision" });
  await waitFor(() =>
    expect(screen.getAllByText("Waiting for your answer").length).toBeGreaterThanOrEqual(4),
  );
});

it("shows resolved steps and skipped reasons for a request", async () => {
  window.history.pushState(null, "", "/runs/REQ-071?attemptId=attempt-original&project=fixture-workspace");
  const values = new Map<string, string>();
  const client = createFixtureClient({
    storage: {
      getItem: (key) => values.get(key) ?? null,
      setItem: (key, value) => {
        values.set(key, value);
      },
    },
    locks: { request: async (_name, callback) => callback() },
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => true,
    onStorage: () => () => {},
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RunDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: /REQ-071/ })).toBeInTheDocument();
  expect(screen.getAllByText("Skipped").length).toBeGreaterThan(0);
  expect(screen.getAllByText("The approved baseline is reused.")[0]).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Attempt 1 · Earlier attempt/ })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /Attempt 1 · Earlier attempt/ }));
  expect(window.location.search).toContain("attempt=plan");
  expect(window.location.search).not.toContain("attemptId");
  expect(within(screen.getByRole("complementary")).getByText("Usage")).toBeInTheDocument();
  window.history.pushState(null, "", "?attempt=unknown");
  fireEvent.popState(window);
  expect(screen.getByText("Attempt not found. Showing the timeline.")).toBeInTheDocument();
});

it.each([true, false, undefined])("shows the moved-base notice only when %s", async (waitingForBase) => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((item) => item.data.key === "REQ-072")!;
  if (waitingForBase === undefined) delete request.waitingForBase;
  else request.waitingForBase = waitingForBase;
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const notice =
    "The target branch moved. Checking whether the approved plan still applies before the final checks.";
  await screen.findAllByText(/REQ-072/); // trang đã tải xong
  if (waitingForBase) expect(await screen.findByText(notice)).toBeVisible();
  else expect(screen.queryByText(notice)).not.toBeInTheDocument();
});

it.each(["merged", "cancelled"] as const)("offers no next step once a request is %s", async (status) => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  vi.spyOn(h.client, "snapshot").mockResolvedValue({
    ...snapshot,
    requests: snapshot.requests.map((item) =>
      item.data.key === "REQ-072" ? { ...item, data: { ...item.data, status } } : item,
    ),
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: /REQ-072/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Simulate next step" })).not.toBeInTheDocument();
});

it.each(["budget", "budget_time"])("explains %s and raises the limit", async (reason) => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-072")!;
  request.data.status = "blocked";
  request.blockedReason = reason;
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  vi.spyOn(h.client, "budget").mockResolvedValue({
    time: { limitMinutes: 90, usedMinutes: 12 },
    funds: [
      {
        scope: "request",
        key: request.data.request_id,
        period: null,
        limit: 1000,
        spent: 700,
        held: 200,
        pending: 0,
        available: 100,
      },
    ],
  });
  const raise = vi.spyOn(h.client, "raiseBudget").mockResolvedValue({
    kind: "recorded",
    value: { requestId: request.data.request_id, revision: request.revision + 1 },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findByText(
      reason === "budget" ? "The token budget ran out." : "The active time budget ran out.",
    ),
  ).toBeInTheDocument();
  expect(
    await screen.findByText(reason === "budget" ? /700.*200.*1,000/ : /12.*90.*minutes/),
  ).toBeInTheDocument();
  const button = screen.getByRole("button", { name: "Raise limit" });
  fireEvent.click(button);
  const field = screen.getByRole("spinbutton", {
    name: reason === "budget_time" ? "New limit (minutes)" : "New limit",
  });
  fireEvent.change(field, { target: { value: "2000" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByText("Limit raised. Retry continues the request.")).toBeInTheDocument();
  expect(raise).toHaveBeenCalledTimes(1);
  expect(button).toHaveFocus();
});

it.each([
  [
    "agent_version_unknown",
    "Its steps ran with different agent versions, so the right one is unknown. Cancel this request and create a new one.",
    "Các bước đã chạy bằng nhiều phiên bản agent khác nhau nên không xác định được bản đúng. Hãy hủy request này và tạo request mới.",
  ],
  [
    "snapshot_missing",
    "The agent version this request started with is no longer stored. Restore the database backup and retry, or cancel and create a new request.",
    "Phiên bản agent mà request này bắt đầu dùng không còn được lưu. Hãy khôi phục bản sao lưu database rồi thử lại, hoặc hủy và tạo request mới.",
  ],
  [
    "snapshot_corrupt",
    "The stored agent version of this request is damaged. Restore the database backup and retry, or cancel and create a new request.",
    "Bản lưu phiên bản agent của request này đã hỏng. Hãy khôi phục bản sao lưu database rồi thử lại, hoặc hủy và tạo request mới.",
  ],
  [
    "snapshot_incompatible",
    "This YuCrew version cannot use the agent version of this request. Install the previous YuCrew version and retry, or cancel and create a new request.",
    "Bản YuCrew này không dùng được phiên bản agent của request. Hãy cài lại bản YuCrew trước đó rồi thử lại, hoặc hủy và tạo request mới.",
  ],
  [
    "snapshot_invalid",
    "The stored agent version of this request is damaged. Restore the database backup and retry, or cancel and create a new request.",
    "Bản lưu phiên bản agent của request này đã hỏng. Hãy khôi phục bản sao lưu database rồi thử lại, hoặc hủy và tạo request mới.",
  ],
] as const)("explains %s with the next step in both locales", async (reason, en, viSentence) => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((item) => item.data.key === "REQ-072")!;
  request.data.status = "blocked";
  request.blockedReason = reason;
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  for (const [localeCode, sentence] of [
    ["en", en],
    ["vi", viSentence],
  ] as const) {
    localStorage.setItem("aegisflow.locale", localeCode);
    for (const page of [
      <RunDetail key="run" requestKey="REQ-072" />,
      <RequestDetail key="request" requestKey="REQ-072" />,
    ]) {
      const view = render(
        <LocaleProvider>
          <StudioProvider client={h.client}>{page}</StudioProvider>
        </LocaleProvider>,
      );
      expect(await screen.findByText(sentence)).toBeVisible();
      view.unmount();
    }
  }
  localStorage.clear();
});

it("shows a server error beside the field and retries a lost response with the same key", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-072")!;
  request.data.status = "blocked";
  request.blockedReason = "budget";
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  vi.spyOn(h.client, "budget").mockResolvedValue({
    time: { limitMinutes: 90, usedMinutes: 12 },
    funds: [
      {
        scope: "request",
        key: request.data.request_id,
        period: null,
        limit: 1000,
        spent: 700,
        held: 200,
        pending: 0,
        available: 100,
      },
    ],
  });
  const raise = vi
    .spyOn(h.client, "raiseBudget")
    .mockRejectedValueOnce(new ApiClientError("budget_not_raised"))
    .mockRejectedValueOnce(new Error("response_lost"))
    .mockResolvedValueOnce({ kind: "recorded", value: { requestId: request.data.request_id, revision: 2 } });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const trigger = await screen.findByRole("button", { name: "Raise limit" });
  await waitFor(() => expect(trigger).toBeEnabled());
  fireEvent.click(trigger);
  const field = screen.getByRole("spinbutton", { name: "New limit" });
  fireEvent.change(field, { target: { value: "2000" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("server rejected");
  expect(field).toHaveAttribute("aria-describedby", "limit-error");
  fireEvent.change(field, { target: { value: "3000" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("result is unknown");
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByText("Limit raised. Retry continues the request.")).toBeInTheDocument();
  expect(raise.mock.calls[1][0].idempotencyKey).toBe(raise.mock.calls[2][0].idempotencyKey);
});

it("updates the meter after raising and separates held from pending", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-072")!;
  request.data.status = "blocked";
  request.blockedReason = "budget";
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  let limit = 1000;
  let finish = () => {};
  const reloading = new Promise<Awaited<ReturnType<typeof h.client.budget>>>((resolve) => {
    finish = () => void h.client.budget(h.projectId).then(resolve);
  });
  vi.spyOn(h.client, "budget").mockImplementation(async () => ({
    time: null,
    funds: [
      {
        scope: "request",
        key: request.data.request_id,
        period: null,
        limit,
        spent: 700,
        held: 200,
        pending: 50,
        available: 100,
      },
    ],
  }));
  vi.spyOn(h.client, "raiseBudget").mockImplementation(async () => {
    limit = 2000;
    vi.mocked(h.client.budget).mockReturnValueOnce(reloading);
    return {
      kind: "recorded",
      value: { requestId: request.data.request_id, revision: request.revision + 1 },
    };
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("700 / 1k · Request")).toBeInTheDocument();
  expect(screen.getByText("Held: 150 · Awaiting reconciliation: 50")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Raise limit" }));
  fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "2000" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByText("Limit raised. Retry continues the request.")).toBeInTheDocument();
  expect(screen.getByText("700 / 1k · Request")).toBeInTheDocument(); // đang tải lại: giữ số cũ
  finish();
  expect(await screen.findByText("700 / 2k · Request")).toBeInTheDocument();
});

it("keeps the existing meter when no request fund exists", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "budget").mockResolvedValue({ funds: [], time: null });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: /REQ-072/ })).toBeInTheDocument();
  expect(screen.getByText(/Held: No data/)).toBeInTheDocument();
});

it("selects the requested attempt id from a Cost link", async () => {
  const client = createHarness().client;
  const snapshot = await client.snapshot("fixture-workspace");
  const request = snapshot.requests.find((item) => item.data.key === "REQ-071")!;
  const step = request.steps.find((step) => {
    const runs = snapshot.stageRuns.filter(
      (run) =>
        run.data.request_id === request.data.request_id &&
        run.data.stage_id === step.stageId &&
        run.data.scope === step.scope,
    );
    return (
      snapshot.attempts.filter((a) => runs.some((run) => run.data.stage_run_id === a.data.stage_run_id))
        .length > 1
    );
  })!;
  const runs = snapshot.stageRuns.filter(
    (run) =>
      run.data.request_id === request.data.request_id &&
      run.data.stage_id === step.stageId &&
      run.data.scope === step.scope,
  );
  const attempt = runs.flatMap((run) =>
    snapshot.attempts.filter((a) => a.data.stage_run_id === run.data.stage_run_id),
  )[1];
  window.history.replaceState(
    null,
    "",
    `/runs/REQ-071?project=fixture-workspace&request=${encodeURIComponent(request.data.request_id)}&attemptId=${encodeURIComponent(attempt.data.attempt_id)}`,
  );
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RunDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await waitFor(() =>
    expect(screen.getByRole("complementary")).toHaveAttribute(
      "aria-label",
      expect.stringContaining("Attempt 2"),
    ),
  );
  expect(screen.queryByText("Attempt not found. Showing the timeline.")).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Progress" })).toHaveAttribute("aria-selected", "true");
});

it("opens a link to another project once and then follows the project picker", async () => {
  const h = createHarness({ allProjects: true });
  const snapshot = await h.client.snapshot(h.foreignProjectId);
  const key = snapshot.requests[0].data.key;
  window.history.replaceState(null, "", `/runs/${key}?project=${h.foreignProjectId}`);
  function Picker() {
    const { projectId, setProject } = useStudio();
    return <button onClick={() => setProject(h.projectId)}>{projectId}</button>;
  }
  render(
    <LocaleProvider>
      <StudioProvider client={h.client} initialProjectId={h.projectId}>
        <Picker />
        <RunDetail requestKey={key} />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("button", { name: h.foreignProjectId })).toBeInTheDocument();
  expect(await screen.findByRole("heading", { level: 1 })).toBeInTheDocument();
  expect(window.location.search).not.toContain("project=");
  fireEvent.click(screen.getByRole("button", { name: h.foreignProjectId }));
  expect(await screen.findByRole("button", { name: h.projectId })).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByRole("status", { name: "Loading" })).not.toBeInTheDocument());
  localStorage.clear();
});

it("ignores a late budget response for another request", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const first = snapshot.requests.find((r) => r.data.key === "REQ-071")!;
  const second = snapshot.requests.find((r) => r.data.key === "REQ-072")!;
  let resolveFirst!: (value: Awaited<ReturnType<typeof h.client.budget>>) => void;
  vi.spyOn(h.client, "budget").mockImplementation(async (_project, id) =>
    id === first.data.request_id
      ? new Promise((resolve) => {
          resolveFirst = resolve;
        })
      : {
          funds: [
            {
              scope: "request",
              key: second.data.request_id,
              period: null,
              limit: 2000,
              spent: 30,
              held: 20,
              pending: 5,
              available: 1950,
            },
          ],
          time: null,
        },
  );
  const view = (key: string) => (
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey={key} />
      </StudioProvider>
    </LocaleProvider>
  );
  const { rerender } = render(view("REQ-071"));
  await waitFor(() => expect(resolveFirst).toBeDefined());
  rerender(view("REQ-072"));
  expect(await screen.findByText("30 / 2k · Request")).toBeInTheDocument();
  resolveFirst({
    funds: [
      {
        scope: "request",
        key: first.data.request_id,
        period: null,
        limit: 9999,
        spent: 1,
        held: 0,
        pending: 0,
        available: 9998,
      },
    ],
    time: null,
  });
  await waitFor(() => expect(screen.getByText("30 / 2k · Request")).toBeInTheDocument());
  expect(screen.queryByText("1 / 10k · Request")).not.toBeInTheDocument();
});
it.each([
  ["en", "global_day", "The global daily token budget ran out."],
  ["vi", "project_day", "Ngân sách token ngày của dự án đã hết."],
] as const)("names the blocked fund in %s", async (locale, fund, sentence) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-072")!;
  request.data.status = "blocked";
  request.blockedReason = "budget";
  request.blockedFund = fund;
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(sentence)).toBeVisible();
  expect(screen.getByRole("link", { name: locale === "vi" ? "Chi phí" : "Cost" })).toHaveAttribute(
    "href",
    expect.stringContaining("cost"),
  );
  localStorage.clear();
});

it.each([
  ["en", "Unfinished work", "Unfinished diff"],
  ["vi", "Phần làm dở", "Thay đổi còn dở"],
])("shows the unfinished diff on its own attempt only (%s)", async (locale, heading, label) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((item) => item.data.key === "REQ-071")!;
  const runs = snapshot.stageRuns.filter((item) => item.data.request_id === request.data.request_id);
  const [owner, other] = snapshot.attempts.filter((item) =>
    runs.some((run) => run.data.stage_run_id === item.data.stage_run_id),
  );
  const sample = snapshot.artifacts.find((item) => item.content.kind === "text")!;
  snapshot.artifacts.push({
    ...sample,
    data: {
      ...sample.data,
      id: "half",
      kind: "unfinished_diff",
      request_id: request.data.request_id,
      stage_run_id: owner.data.stage_run_id,
      attempt_id: owner.data.attempt_id,
    },
    content: { kind: "text", value: "+half done" },
  });
  const show = (attempt: typeof owner) =>
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <AttemptDetail
            attempt={attempt}
            stage={runs.find((run) => run.data.stage_run_id === attempt.data.stage_run_id)!.data.stage_id}
            snapshot={snapshot}
            headingRef={{ current: null }}
            title="Attempt"
          />
        </StudioProvider>
      </LocaleProvider>,
    );
  const view = show(owner);
  const section = (await screen.findByRole("heading", { name: heading })).closest("section")!;
  expect(within(section).getByText(label)).toBeInTheDocument();
  expect(within(section).getByText("+half done")).toBeInTheDocument();
  view.unmount();
  show(other);
  expect(screen.queryByRole("heading", { name: heading })).not.toBeInTheDocument();
  localStorage.removeItem("aegisflow.locale");
});

it("places progress and results in tabs and marks failed delivery", async () => {
  window.history.replaceState(null, "", "/runs/REQ-071");
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests.find((r) => r.data.key === "REQ-071")!;
  const delivery = await h.client.getDelivery(h.projectId, request.data.request_id);
  vi.spyOn(h.client, "getDelivery").mockResolvedValue({
    ...delivery,
    push: { ...delivery.push, state: "failed" },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const progress = await screen.findByRole("tab", { name: "Progress" });
  const result = await screen.findByRole("tab", { name: /Result 1 to check/ });
  expect(progress).toHaveAttribute("aria-selected", "true");
  expect(
    within(document.getElementById(progress.getAttribute("aria-controls")!)!).getByRole("list", {
      name: "Timeline",
    }),
  ).toBeInTheDocument();
  const resultPanel = within(document.getElementById(result.getAttribute("aria-controls")!)!);
  expect(resultPanel.getByRole("heading", { name: "Delivery" })).toBeInTheDocument();
  expect(resultPanel.getByRole("heading", { name: "Test report" })).toBeInTheDocument();
  fireEvent.mouseDown(result, { button: 0 });
  expect(window.location.search).toContain("tab=result");
});

it("marks failed tests and does not mark unavailable results", async () => {
  window.history.replaceState(null, "", "/runs/REQ-071");
  const h = createHarness();
  const request = (await h.client.snapshot(h.projectId)).requests.find((r) => r.data.key === "REQ-071")!;
  const report = await h.client.testReport(h.projectId, request.data.request_id);
  vi.spyOn(h.client, "testReport").mockResolvedValue({
    ...report,
    suites: [{ id: "suite", executed: 1, passed: 0, failed: 1, skipped: 0, previousExecuted: null }],
  });
  vi.spyOn(h.client, "getDelivery").mockRejectedValue(Error());
  const view = render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("tab", { name: /Result 1 to check/ })).toBeInTheDocument();
  view.unmount();
  vi.mocked(h.client.testReport).mockRejectedValue(Error());
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByText("Could not load the report.");
  expect(screen.getByRole("tab", { name: "Result" })).toBeInTheDocument();
});

it.each([
  ["en", "The request went through without a problem, nothing to learn"],
  ["vi", "Request chạy trót lọt, không có gì để rút kinh nghiệm"],
] as const)("shows the saved learning skip in %s", async (locale, message) => {
  const { stageWithOutput } = await import("@/lib/registry");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((item) => item.data.key === "REQ-071")!;
  const step = request.steps.find((item) => item.stageId === stageWithOutput("lessons"))!;
  const original = snapshot.stageRuns.find((item) => item.data.request_id === request.data.request_id)!;
  snapshot.stageRuns.push({
    ...original,
    data: { ...original.data, stage_id: step.stageId, scope: "request", task_id: null, status: "skipped" },
  });
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  localStorage.setItem("aegisflow.locale", locale);
  window.dispatchEvent(new Event("aegisflow-locale-change"));
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(message)).toBeVisible();
  localStorage.removeItem("aegisflow.locale");
  window.dispatchEvent(new Event("aegisflow-locale-change"));
});

it("links a failed stage to its attempt", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-071")!;
  request.data.status = "failed";
  const run = snapshot.stageRuns.find(
    (r) =>
      r.data.request_id === request.data.request_id &&
      request.steps.some(
        (step) => step.stageId === r.data.stage_id && step.scope === r.data.scope && step.scope === "request",
      ) &&
      snapshot.attempts.some((a) => a.data.stage_run_id === r.data.stage_run_id),
  )!;
  run.data.status = "failed";
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const link = await screen.findByRole("button", { name: /Failed stage:/ });
  fireEvent.click(link);
  expect(window.location.search).toContain("attempt=");
});

it("shows the fixture manager question above the task timeline", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const heading = await screen.findByRole("heading", { name: "The Manager needs your decision" });
  const timeline = screen.getByRole("heading", { name: "Timeline" });
  expect(heading.compareDocumentPosition(timeline) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

it("hides manager work when the endpoint is unavailable", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "managerWork").mockResolvedValue(null);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await waitFor(() => expect(h.client.managerWork).toHaveBeenCalled());
  expect(screen.queryByRole("heading", { name: "The Manager needs your decision" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "What the Manager did" })).toBeNull();
});

it("loads manager work and refreshes it after a live snapshot", async () => {
  const h = createHarness();
  const spy = vi.spyOn(h.client, "managerWork");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("heading", { name: "What the Manager did" })).toBeInTheDocument();
  expect(spy).toHaveBeenCalled();
});

it("preserves expanded evidence and focused text during a streamed update", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const requestId = snapshot.requests.find((r) => r.data.key === "REQ-072")!.data.request_id;
  const initial = (await h.client.managerWork({ projectId: h.projectId, requestId }))!;
  let notify: ((value: typeof snapshot) => void) | undefined;
  vi.spyOn(h.client, "subscribe").mockImplementation((_project, _after, onChange) => {
    notify = onChange;
    return () => {};
  });
  const work = vi.spyOn(h.client, "managerWork").mockResolvedValue(initial);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "What the Manager did" });
  const evidence = screen.getAllByText("Evidence")[0];
  fireEvent.click(evidence);
  const details = evidence.closest("details")!;
  expect(details).toHaveAttribute("open");
  fireEvent.click(screen.getByLabelText("Something else"));
  const textarea = screen.getByRole("textbox", { name: "Something else" });
  fireEvent.change(textarea, { target: { value: "A considered answer" } });
  textarea.focus();
  work.mockResolvedValue({
    ...initial,
    used: 2,
    fixes: initial.fixes.map((fix) => ({ ...fix, cause: fix.source === "llm" ? "Updated diagnosis" : null })),
  });
  await act(async () => {
    notify?.({ ...snapshot, streamSeq: snapshot.streamSeq + 1 });
  });
  expect(await screen.findByText("Updated diagnosis", { exact: false })).toBeInTheDocument();
  expect(details).toHaveAttribute("open");
  expect(screen.getByRole("textbox", { name: "Something else" })).toBe(textarea);
  expect(textarea).toHaveValue("A considered answer");
  expect(textarea).toHaveFocus();
});

it("links to the latest attempt of the running stage and preserves the remaining query", async () => {
  window.history.pushState(null, "", "/runs/REQ-072?project=fixture-workspace&attemptId=old&extra=keep");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-072")!;
  const run = snapshot.stageRuns.find(
    (r) =>
      r.data.request_id === request.data.request_id &&
      snapshot.attempts.some((a) => a.data.stage_run_id === r.data.stage_run_id),
  )!;
  const attempt = snapshot.attempts.find((a) => a.data.stage_run_id === run.data.stage_run_id)!;
  snapshot.attempts.push({ ...attempt, data: { ...attempt.data, attempt_id: "second-sample-attempt" } });
  const task = snapshot.tasks.find((t) => t.data.task_id === run.data.task_id)?.data.key ?? null;
  const runs = snapshot.stageRuns.filter(
    (item) =>
      item.data.request_id === request.data.request_id &&
      item.data.stage_id === run.data.stage_id &&
      item.data.scope === run.data.scope &&
      (item.data.scope === "request" || item.data.task_id === run.data.task_id),
  );
  const count = runs.flatMap((item) =>
    snapshot.attempts.filter((a) => a.data.stage_run_id === item.data.stage_run_id),
  ).length;
  const work = (await h.client.managerWork({ projectId: h.projectId, requestId: request.data.request_id }))!;
  work.fixes[0].current = { runId: run.data.stage_run_id, stageId: run.data.stage_id, taskKey: task };
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  vi.spyOn(h.client, "managerWork").mockResolvedValue(work);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const panel = (await screen.findByRole("heading", { name: "What the Manager did" })).closest("section")!;
  const link = within(panel).getByRole("link");
  const href = new URL(link.getAttribute("href")!, "http://localhost");
  expect(href.searchParams.has("project")).toBe(false);
  expect(href.searchParams.get("extra")).toBe("keep");
  expect(href.searchParams.has("attemptId")).toBe(false);
  expect(href.searchParams.get("attempt")).toBe(`${run.data.stage_id}~${task ?? "request"}~${count}`);
  fireEvent.click(link);
  expect(new URL(window.location.href).searchParams.get("attempt")).toBe(href.searchParams.get("attempt"));
});

it("keeps the existing work visible and ignores an older response during rapid updates", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const requestId = snapshot.requests.find((r) => r.data.key === "REQ-072")!.data.request_id;
  const initial = (await h.client.managerWork({ projectId: h.projectId, requestId }))!;
  let notify: ((value: typeof snapshot) => void) | undefined;
  vi.spyOn(h.client, "subscribe").mockImplementation((_p, _s, callback) => {
    notify = callback;
    return () => {};
  });
  let finishOld!: (value: typeof initial) => void;
  let finishNew!: (value: typeof initial) => void;
  const old = new Promise<typeof initial>((resolve) => {
    finishOld = resolve;
  });
  const next = new Promise<typeof initial>((resolve) => {
    finishNew = resolve;
  });
  const work = vi
    .spyOn(h.client, "managerWork")
    .mockResolvedValueOnce(initial)
    .mockReturnValueOnce(old)
    .mockReturnValueOnce(next);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "What the Manager did" });
  await act(async () => {
    notify?.({ ...snapshot, streamSeq: snapshot.streamSeq + 1 });
  });
  await waitFor(() => expect(work).toHaveBeenCalledTimes(2));
  expect(screen.getByRole("heading", { name: "What the Manager did" })).toBeInTheDocument();
  await act(async () => {
    notify?.({ ...snapshot, streamSeq: snapshot.streamSeq + 2 });
  });
  await waitFor(() => expect(work).toHaveBeenCalledTimes(3));
  await act(async () => {
    finishNew({ ...initial, used: 3 });
  });
  expect(await screen.findByText("3 of 10 fixes")).toBeInTheDocument();
  await act(async () => {
    finishOld({ ...initial, used: 2 });
  });
  expect(screen.getByText("3 of 10 fixes")).toBeInTheDocument();
});

it("reports a failed manager read and can retry without discarding the page", async () => {
  const h = createHarness();
  const work = vi.spyOn(h.client, "managerWork");
  const original = work.getMockImplementation()!;
  work.mockRejectedValueOnce(new Error("offline")).mockImplementation(original);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText("Could not load the Manager's work.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("heading", { name: "What the Manager did" })).toBeInTheDocument();
});

it("links to the running stage even when its attempt has not appeared yet", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-072")!;
  const run = snapshot.stageRuns.find((r) => r.data.request_id === request.data.request_id)!;
  snapshot.attempts = snapshot.attempts.filter((a) => a.data.stage_run_id !== run.data.stage_run_id);
  const taskKey = snapshot.tasks.find((t) => t.data.task_id === run.data.task_id)?.data.key ?? null;
  const work = (await h.client.managerWork({ projectId: h.projectId, requestId: request.data.request_id }))!;
  work.fixes[0].current = { runId: run.data.stage_run_id, stageId: run.data.stage_id, taskKey };
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  vi.spyOn(h.client, "managerWork").mockResolvedValue(work);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const panel = (await screen.findByRole("heading", { name: "What the Manager did" })).closest("section")!;
  const link = within(panel).getByRole("link");
  expect(new URL(link.getAttribute("href")!, "http://localhost").hash).toMatch(/^#stage-\d+$/);
  fireEvent.click(screen.getByRole("tab", { name: /Result/ }));
  fireEvent.click(link);
  expect(window.location.hash).toMatch(/^#stage-\d+$/);
  await waitFor(() => expect(document.querySelector(window.location.hash)).toBeVisible());
});

it("keeps the answered question above the timeline", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const requestId = snapshot.requests.find((r) => r.data.key === "REQ-072")!.data.request_id;
  const initial = (await h.client.managerWork({ projectId: h.projectId, requestId }))!;
  vi.spyOn(h.client, "managerWork").mockResolvedValue({
    ...initial,
    question: {
      ...initial.question!,
      answered: { optionId: initial.question!.options[0].id, text: null, at: initial.question!.at },
    },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("heading", { name: "What the Manager did" });
  expect(screen.queryByRole("heading", { name: "A question from the Manager" })).not.toBeInTheDocument();
  const answer = screen.getByRole("heading", { name: "Your answer to the Manager" });
  expect(
    answer.compareDocumentPosition(screen.getByRole("heading", { name: "Timeline" })) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

it("explains an open Manager case while keeping owner controls", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-072")!;
  request.data.status = "blocked";
  request.blockedReason = "manager_fixing";
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-072" />
        <RequestDetail requestKey="REQ-072" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect((await screen.findAllByText("The Manager is examining this failure.")).length).toBe(2);
  expect(screen.getAllByRole("button", { name: "Cancel request" }).length).toBeGreaterThan(0);
});

it("shows the matching outside-scope Manager question inside Impact and records an existing answer", async () => {
  window.history.pushState(null, "", "/runs/REQ-078?project=fixture-workspace&tab=result");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-078" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const impact = await screen.findByRole("region", { name: "Impact" });
  expect(await within(impact).findByText("Outside approved files")).toBeVisible();
  const option = await within(impact).findByRole("radio", { name: /Change the plan/ });
  fireEvent.click(option);
  fireEvent.click(within(impact).getByRole("button", { name: "Answer and continue" }));
  expect(await within(impact).findByText("You chose:")).toBeVisible();
  expect(within(impact).getByText("A new plan version will wait for approval.")).toBeVisible();
});

it.each([
  ["en", "Not reviewed", "Skills left out"],
  ["vi", "Chưa được rà", "Skill bị bỏ"],
])("shows design review and omitted skills in %s", async (locale, review, skills) => {
  const { designSample, droppedSkillsSample } = await import("@/features/system-design/sample");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.find((r) => r.data.key === "REQ-071")!;
  request.designReview.state = "unreviewed";
  const base = snapshot.artifacts.find((a) => a.data.request_id === request.data.request_id)!;
  snapshot.artifacts.push({ ...base, content: { kind: "system_design", value: designSample } });
  request.plans.at(-1)!.data.tasks[0].skills = droppedSkillsSample;
  vi.spyOn(h.client, "snapshot").mockResolvedValue(snapshot);
  localStorage.setItem("aegisflow.locale", locale);
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <RunDetail requestKey="REQ-071" />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByText(review)).toBeVisible();
  expect(screen.getByRole("heading", { name: skills })).toBeVisible();
  expect(screen.getByText("shop-extra")).toBeVisible();
});
