import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import type { ManagerClient, ManagerQuestion } from "@/lib/manager-work";
import { QuestionCard } from "./question-card";

const question: ManagerQuestion = {
  id: "q",
  revision: 1,
  etag: '"1"',
  at: "2026-12-29T00:00:00Z",
  taskKey: "TASK-2",
  stuck: "Stuck text",
  tried: ["First attempt", "Second attempt"],
  question: "Choose a direction?",
  options: [
    { id: "a", label: "First choice", effect: "First effect", needsApproval: false },
    { id: "b", label: "Second choice", effect: "Second effect", needsApproval: true },
  ],
  stillRunning: ["TASK-3"],
  answered: null,
  canAnswer: true,
};
function show(value = question) {
  return render(
    <LocaleProvider>
      <QuestionCard question={value} />
    </LocaleProvider>,
  );
}
afterEach(() => {
  localStorage.clear();
  window.dispatchEvent(new Event("aegisflow-locale-change"));
});
describe.each([
  [
    "en",
    "Stuck on",
    "Tried",
    "Still running",
    "Something else",
    "Answer and continue",
    "A new plan version will wait for approval.",
  ],
  [
    "vi",
    "Đang vướng",
    "Đã thử",
    "Vẫn đang chạy",
    "Cách khác",
    "Trả lời và chạy tiếp",
    "Bản plan mới sẽ chờ bạn duyệt.",
  ],
])("question card %s", (locale, stuck, tried, running, other, submit, approval) => {
  it("shows the question and choices, and accepts other text", () => {
    localStorage.setItem("aegisflow.locale", locale);
    show();
    for (const value of [
      stuck,
      tried,
      running,
      "TASK-2",
      "TASK-3",
      "Stuck text",
      "First attempt",
      "Second attempt",
      "Choose a direction?",
      "First choice",
      "First effect",
      "Second choice",
      "Second effect",
      approval,
    ])
      expect(screen.getByText(value)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(other));
    fireEvent.change(screen.getByRole("textbox", { name: other }), { target: { value: "My answer" } });
    expect(screen.getByRole("textbox", { name: other })).toHaveValue("My answer");
    expect(screen.getByRole("button", { name: submit })).toBeInTheDocument();
  });
  it("shows the answer and its effect", () => {
    localStorage.setItem("aegisflow.locale", locale);
    show({ ...question, answered: { optionId: "b", text: null, at: "2026-12-29T01:00:00Z" } });
    expect(screen.getByText("Second choice")).toBeInTheDocument();
    expect(screen.getByText("Second effect")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: submit })).toBeNull();
  });
  it("is read only without permission", () => {
    localStorage.setItem("aegisflow.locale", locale);
    show({ ...question, canAnswer: false });
    expect(screen.getByText("First choice")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: submit })).toBeNull();
    expect(screen.queryByRole("radio")).toBeNull();
  });
});

it("keeps the other answer across fresh fixture data and renders markup as text", () => {
  const markup = "<img src=x> **literal**";
  const initial = {
    ...question,
    stuck: markup,
    options: [
      ...question.options,
      { id: "other", label: "Third choice", effect: markup, needsApproval: false },
    ],
  };
  const view = show(initial);
  fireEvent.click(screen.getByLabelText("Something else"));
  fireEvent.change(screen.getByRole("textbox", { name: "Something else" }), { target: { value: markup } });
  view.rerender(
    <LocaleProvider>
      <QuestionCard question={{ ...initial }} />
    </LocaleProvider>,
  );
  expect(screen.getByRole("textbox", { name: "Something else" })).toHaveValue(markup);
  expect(screen.getByLabelText("Third choice", { exact: false })).not.toBeChecked();
  expect(view.container.querySelector("img")).toBeNull();
  expect(screen.getAllByText(markup)).toHaveLength(3);
});

describe.each([
  ["en", "The Manager will use your answer to decide what happens next."],
  ["vi", "Manager sẽ dựa vào câu trả lời để quyết định bước tiếp theo."],
])("custom answer %s", (locale, next) => {
  it("shows the text and what happens next", () => {
    localStorage.setItem("aegisflow.locale", locale);
    show({ ...question, answered: { optionId: null, text: "A custom answer", at: "2026-12-29T01:00:00Z" } });
    expect(screen.getByText("A custom answer")).toBeInTheDocument();
    expect(screen.getByText(next)).toBeInTheDocument();
  });
});

describe("sending an answer", () => {
  it("sends the chosen option, prevents duplicate submits while pending, and shows the result", async () => {
    let finish!: (value: { kind: "recorded"; value: { revision: number } }) => void;
    const send = vi.fn<ManagerClient["answerManagerQuestion"]>(
      () =>
        new Promise<{ kind: "recorded"; value: { revision: number } }>((resolve) => {
          finish = resolve;
        }),
    );
    showCommand(send);
    fireEvent.click(screen.getByLabelText("First choice", { exact: false }));
    fireEvent.click(screen.getByRole("button", { name: "Answer and continue" }));
    expect(send).toHaveBeenCalledOnce();
    expect(send.mock.calls[0][0]).toMatchObject({
      projectId: "p",
      requestId: "r",
      questionId: "q",
      revision: 1,
      etag: '"1"',
      optionId: "a",
      text: null,
    });
    expect(screen.getByRole("button", { name: /Answer and continue/ })).toBeDisabled();
    finish({ kind: "recorded", value: { revision: 2 } });
    expect(await screen.findByText("You chose:")).toBeInTheDocument();
    expect(screen.getByText("First effect")).toBeInTheDocument();
  });
  it.each(["stale", "already_answered"])("reports %s and refreshes", async (kind) => {
    const refresh = vi.fn().mockResolvedValue(question);
    const send = vi.fn().mockResolvedValue(kind === "stale" ? { kind } : { kind: "refused", code: kind });
    showCommand(send, refresh);
    fireEvent.click(screen.getByLabelText("First choice", { exact: false }));
    fireEvent.click(screen.getByRole("button", { name: "Answer and continue" }));
    expect(
      await screen.findByText(kind === "stale" ? /The version changed/ : /already been answered/),
    ).toBeInTheDocument();
    expect(refresh).toHaveBeenCalled();
  });
  it("keeps a custom answer after a lost response and retries the same intent", async () => {
    const send = vi
      .fn()
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce({ kind: "recorded", value: { revision: 2 } });
    const refresh = vi.fn().mockResolvedValue(question);
    showCommand(send, refresh);
    fireEvent.click(screen.getByLabelText("Something else"));
    fireEvent.change(screen.getByRole("textbox", { name: "Something else" }), {
      target: { value: "My answer" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Answer and continue" }));
    expect(await screen.findByText(/Result unknown/)).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Something else" })).toHaveValue("My answer");
    fireEvent.click(screen.getByRole("button", { name: /Check again/ }));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: /Retry/ }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(2));
    expect(send.mock.calls[1]).toEqual(send.mock.calls[0]);
    expect(await screen.findByText("My answer")).toBeInTheDocument();
  });
});

function showCommand(send: ReturnType<typeof vi.fn>, refresh = vi.fn().mockResolvedValue(question)) {
  return render(
    <LocaleProvider>
      <QuestionCard
        question={question}
        projectId="p"
        requestId="r"
        sendAnswer={send as ManagerClient["answerManagerQuestion"]}
        refreshQuestion={refresh}
      />
    </LocaleProvider>,
  );
}

describe.each([
  ["en", "This question has already been answered. Refresh to see the answer."],
  ["vi", "Câu hỏi này đã được trả lời. Tải lại để xem câu trả lời."],
])("answer reconciliation %s", (locale, message) => {
  it("reports an answer from another session", async () => {
    localStorage.setItem("aegisflow.locale", locale);
    const send = vi.fn().mockResolvedValue({ kind: "refused", code: "already_answered" });
    showCommand(send);
    fireEvent.click(screen.getByLabelText("First choice", { exact: false }));
    fireEvent.click(
      screen.getByRole("button", { name: locale === "vi" ? "Trả lời và chạy tiếp" : "Answer and continue" }),
    );
    expect(await screen.findByText(message)).toBeInTheDocument();
  });
});

it("reconciles a lost response before another submission", async () => {
  const send = vi.fn().mockRejectedValue(new Error("network"));
  const refresh = vi
    .fn()
    .mockResolvedValue({ ...question, answered: { optionId: "b", text: null, at: "2026-12-29T01:00:00Z" } });
  showCommand(send, refresh);
  fireEvent.click(screen.getByLabelText("First choice", { exact: false }));
  fireEvent.click(screen.getByRole("button", { name: "Answer and continue" }));
  expect(await screen.findByText(/Result unknown/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /Check again/ }));
  expect(await screen.findByText("Your answer to the Manager")).toBeInTheDocument();
  expect(screen.getByText("Second effect")).toBeInTheDocument();
  expect(send).toHaveBeenCalledOnce();
});

it("uses the warning status badge for an open question", () => {
  showCommand(vi.fn());
  const badge = screen.getByText("Waiting for your answer");
  expect(badge).toHaveClass("bg-warning-surface");
  expect(badge.querySelector("svg")).not.toBeNull();
});

it("uses a newer streamed revision after refreshing", async () => {
  const send = vi.fn().mockResolvedValue({ kind: "stale" });
  const refresh = vi.fn().mockResolvedValue({ ...question, revision: 2, question: "Revision two" });
  const view = showCommand(send, refresh);
  fireEvent.click(screen.getByLabelText("First choice", { exact: false }));
  fireEvent.click(screen.getByRole("button", { name: "Answer and continue" }));
  expect(await screen.findByText("Revision two")).toBeInTheDocument();
  view.rerender(
    <LocaleProvider>
      <QuestionCard
        question={{ ...question, revision: 3, question: "Revision three" }}
        projectId="p"
        requestId="r"
        sendAnswer={send}
        refreshQuestion={refresh}
      />
    </LocaleProvider>,
  );
  expect(screen.getByText("Revision three")).toBeInTheDocument();
});

it.each([
  ["en", "Try once more", "Change the plan", "Cancel request"],
  ["vi", "Thử thêm một lần", "Đổi kế hoạch", "Hủy yêu cầu"],
])("translates server fixed choices in %s", (locale, retry, replan, cancel) => {
  localStorage.setItem("aegisflow.locale", locale);
  show({
    ...question,
    stuck: "per_task",
    tried: ["no_progress"],
    question: "manager_question",
    options: [
      { id: "retry", label: "retry", effect: "retry", needsApproval: false },
      { id: "replan", label: "replan", effect: "replan", needsApproval: true },
      { id: "cancel", label: "cancel", effect: "cancel", needsApproval: false },
    ],
  });
  for (const label of [retry, replan, cancel]) expect(screen.getByText(label)).toBeInTheDocument();
  expect(screen.queryByText("per_task")).toBeNull();
  expect(screen.queryByText("no_progress")).toBeNull();
  expect(screen.queryByText("manager_question")).toBeNull();
});
