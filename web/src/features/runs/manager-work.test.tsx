import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { ManagerWorkPanel } from "./manager-work";

it("shows a short empty state when the manager has not acted", () => {
  render(
    <LocaleProvider>
      <ManagerWorkPanel work={{ enabled: true, used: 0, limit: 10, perTask: 3, fixes: [], question: null }} />
    </LocaleProvider>,
  );
  expect(screen.getByText("Nothing has happened yet.")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "What the Manager did" }).closest("section")).toContainElement(
    screen.getByText("Nothing has happened yet."),
  );
});

it("renders manager text as text and keeps evidence closed", () => {
  const text = "<img src=x> **unsafe**";
  const work = {
    enabled: true,
    used: 1,
    limit: 10,
    perTask: 3,
    question: null,
    fixes: [
      {
        id: "1",
        at: "2026-12-29T00:00:00Z",
        endedAt: null,
        state: "resolved" as const,
        source: "llm" as const,
        taskKey: null,
        stageId: null,
        runId: null,
        errorKind: "timeout",
        cause: text,
        action: "ask_owner" as const,
        targetTaskKey: null,
        guidance: null,
        evidence: [{ path: null, line: null, text }],
        account: null,
        tokens: null,
        current: null,
      },
    ],
  };
  const { container } = render(
    <LocaleProvider>
      <ManagerWorkPanel work={work} />
    </LocaleProvider>,
  );
  expect(screen.getAllByText(text, { exact: false })).toHaveLength(2);
  expect(container.querySelector("img")).toBeNull();
  expect(container.querySelector("details")).not.toHaveAttribute("open");
});

it("links disabled manager settings to the existing settings page", () => {
  render(
    <LocaleProvider>
      <ManagerWorkPanel
        work={{ enabled: false, used: 0, limit: 10, perTask: 3, fixes: [], question: null }}
      />
    </LocaleProvider>,
  );
  expect(screen.getByRole("link", { name: "Turn it on in Settings" })).toHaveAttribute(
    "href",
    "/admin/settings",
  );
});

afterEach(() => {
  localStorage.clear();
  window.dispatchEvent(new Event("aegisflow-locale-change"));
});
describe.each([
  [
    "en",
    "Timed out",
    "Fixing",
    "Wait and check",
    "Evidence",
    "Handled by a fixed rule, no AI, not counted.",
    "Show older fixes",
  ],
  [
    "vi",
    "Hết thời gian",
    "Đang sửa",
    "Chờ và kiểm tra",
    "Bằng chứng",
    "Xử lý bằng luật có sẵn, không dùng AI, không tính vào số lần.",
    "Xem các lần trước",
  ],
])("manager work %s", (locale, failure, state, action, evidence, rule, older) => {
  it("translates codes, folds older fixes and explains rule handling", () => {
    localStorage.setItem("aegisflow.locale", locale);
    const base = {
      id: "1",
      at: "2026-12-29T00:00:00Z",
      endedAt: null,
      state: "fixing" as const,
      source: "rule" as const,
      taskKey: "TASK-1",
      stageId: null,
      runId: null,
      errorKind: "timeout",
      cause: null,
      action: "wait_and_check" as const,
      targetTaskKey: null,
      guidance: null,
      evidence: [],
      account: null,
      tokens: null,
      current: null,
    };
    const work = {
      enabled: true,
      used: 1,
      limit: 10,
      perTask: 3,
      question: null,
      fixes: [base, { ...base, id: "2" }, { ...base, id: "3" }, { ...base, id: "4" }],
    };
    render(
      <LocaleProvider>
        <ManagerWorkPanel work={work} />
      </LocaleProvider>,
    );
    expect(screen.getAllByText(failure)).toHaveLength(3);
    expect(screen.getAllByText(state)).toHaveLength(3);
    expect(screen.getAllByText(action, { exact: false })).toHaveLength(3);
    const details = screen.getAllByText(evidence)[0].closest("details")!;
    expect(details).not.toHaveAttribute("open");
    fireEvent.click(within(details).getByText(evidence));
    expect(within(details).getByText(rule)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: older }));
    expect(screen.getAllByText(failure)).toHaveLength(4);
  });
});

it.each([
  ["en", "The step failed (novel)", "Request", "Action: Return to task TASK-1.", "Guidance."],
  ["vi", "Bước này thất bại (novel)", "Yêu cầu", "Cách xử lý: Quay lại task TASK-1.", "Guidance."],
])("shows fix details correctly in %s", (locale, failure, request, action, guidance) => {
  localStorage.setItem("aegisflow.locale", locale);
  const fix = {
    id: "fix",
    at: "2026-12-29T00:00:00Z",
    endedAt: null,
    state: "fixing" as const,
    source: "llm" as const,
    taskKey: null,
    stageId: null,
    runId: null,
    errorKind: "novel",
    cause: null,
    action: "back_to_task" as const,
    targetTaskKey: "TASK-1",
    guidance,
    evidence: [],
    account: null,
    tokens: null,
    current: { runId: "run", taskKey: null, stageId: "implement" },
  };
  const { container } = render(
    <LocaleProvider>
      <ManagerWorkPanel
        work={{ enabled: true, used: 1, limit: 10, perTask: 3, fixes: [fix], question: null }}
        currentLink={() => ({ href: "#run", select() {} })}
      />
    </LocaleProvider>,
  );
  expect(screen.getByText(failure)).toBeVisible();
  expect(screen.getByText(action)).toBeVisible();
  expect(screen.getByText(guidance).tagName).toBe("P");
  expect(screen.getByRole("link", { name: new RegExp(request) })).toBeVisible();
  expect(container.querySelector("time")!.textContent).toBe(
    new Intl.DateTimeFormat(locale, {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    }).format(new Date(fix.at)),
  );
  expect(screen.getByText(failure).parentElement).toContainElement(
    screen.getByText(locale === "vi" ? "Đang sửa" : "Fixing"),
  );
  expect(screen.getByText(locale === "vi" ? "Đang sửa" : "Fixing").querySelector("svg")).not.toBeNull();
});

it("does not show an unrelated target for another action", () => {
  const fix = {
    id: "fix",
    at: "2026-12-29T00:00:00Z",
    endedAt: null,
    state: "resolved" as const,
    source: "rule" as const,
    taskKey: null,
    stageId: null,
    runId: null,
    errorKind: "timeout",
    cause: null,
    action: "wait_and_check" as const,
    targetTaskKey: "TASK-999",
    guidance: null,
    evidence: [],
    account: null,
    tokens: null,
    current: null,
  };
  render(
    <LocaleProvider>
      <ManagerWorkPanel
        work={{ enabled: true, used: 1, limit: 10, perTask: 3, fixes: [fix], question: null }}
      />
    </LocaleProvider>,
  );
  expect(screen.getByText("Action: Wait and check.")).toBeVisible();
  expect(screen.queryByText(/TASK-999/)).not.toBeInTheDocument();
});
