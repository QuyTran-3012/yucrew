import { describe, it, expect } from "vitest";
import { hiddenQuestion } from "./use-chat";
import type { AskQuestion } from "@/lib/ask-manager";

describe("withdrawn questions", () => {
  it("removes the question and answer immediately", () => {
    const question = { text: "private", answer: { blocks: [] }, hidden: false } as unknown as AskQuestion;
    expect(hiddenQuestion(question)).toMatchObject({ text: null, answer: null, hidden: true });
  });
});

import { act, renderHook, waitFor } from "@testing-library/react";
import { vi } from "vitest";
import { useChat } from "./use-chat";
import type { AskFollower } from "@/lib/ask-manager";
const fake = vi.hoisted(() => ({
  client: {
    startAsk: vi.fn(),
    askMore: vi.fn(),
    quickAsk: vi.fn(),
    stopAsk: vi.fn(),
    askConversation: vi.fn(),
    followAsk: vi.fn(),
  },
}));
vi.mock("@/lib/studio-provider", () => ({ useStudio: () => fake }));
vi.mock("@/lib/i18n/provider", () => ({ useLocale: () => ({ locale: "en" }) }));
it("removes streamed text on withdrawal and ignores later events", async () => {
  let follower: AskFollower | undefined;
  const q = { id: "q", text: "question", answer: null, hidden: false, state: "running" } as AskQuestion;
  fake.client.startAsk.mockResolvedValue({
    kind: "recorded",
    value: { conversationId: "c", questionId: "q" },
  });
  fake.client.askConversation.mockResolvedValue({ questions: [q] });
  fake.client.followAsk.mockImplementation((_id: string, on: AskFollower) => {
    follower = on;
    return () => {};
  });
  const { result } = renderHook(() => useChat({ projectId: null }));
  await act(async () => {
    await result.current.ask({ kind: "chat", text: "question", screen: "manager" });
  });
  await waitFor(() => expect(follower).toBeDefined());
  act(() => {
    follower?.block(0, { kind: "finding", text: "private", sources: [] });
  });
  expect(result.current.questions[0].answer?.blocks[0]).toHaveProperty("text", "private");
  act(() => {
    follower?.hidden();
    follower?.block(0, { kind: "finding", text: "late", sources: [] });
  });
  expect(result.current.questions[0]).toMatchObject({ text: null, answer: null, hidden: true });
});

it("keeps a write pending when the followed answer ends", async () => {
  let follower: AskFollower | undefined;
  let resolve!: (value: unknown) => void;
  const q = { id: "q", state: "running", hidden: false } as AskQuestion;
  fake.client.askConversation.mockResolvedValue({ questions: [q] });
  fake.client.followAsk.mockImplementation((_id: string, on: AskFollower) => {
    follower = on;
    return () => {};
  });
  fake.client.askMore.mockReturnValue(
    new Promise((r) => {
      resolve = r;
    }),
  );
  const { result } = renderHook(() => useChat({ projectId: null }));
  await act(() => result.current.open("c"));
  act(() => {
    void result.current.ask({ kind: "chat", text: "x", screen: "manager" });
  });
  act(() => follower?.answer(q));
  await act(async () => {
    resolve({ kind: "refused", code: "limit" });
  });
  expect(result.current.pending).toBe(false);
  expect(result.current.failure).toEqual({ kind: "refused", code: "limit" });
});

it("clears connecting on the next event and reports gone", async () => {
  let follower: AskFollower | undefined;
  const q = { id: "q", state: "running", hidden: false } as AskQuestion;
  fake.client.askConversation.mockResolvedValue({ questions: [q] });
  fake.client.followAsk.mockImplementation((_id: string, on: AskFollower) => {
    follower = on;
    return () => {};
  });
  const { result } = renderHook(() => useChat({ projectId: null }));
  await act(() => result.current.open("c"));
  act(() => follower?.lost());
  expect(result.current.connecting).toBe(true);
  act(() => follower?.state({ state: "running", reason: null }));
  expect(result.current.connecting).toBe(false);
  fake.client.askConversation.mockResolvedValue(null);
  await act(() => result.current.open("missing"));
  expect(result.current.failure).toEqual({ kind: "gone", code: null });
});

it("retries unknown writes with their key, but new questions get new keys", async () => {
  fake.client.startAsk
    .mockReset()
    .mockResolvedValueOnce({ kind: "result_unknown" })
    .mockResolvedValue({ kind: "refused", code: "no" });
  const { result } = renderHook(() => useChat({ projectId: null }));
  const input = { kind: "chat" as const, text: "x", screen: "manager" };
  await act(() => result.current.ask(input));
  expect(result.current.retry).not.toBeNull();
  await act(async () => {
    result.current.retry?.();
  });
  expect(fake.client.startAsk.mock.calls[0][0].key).toBe(fake.client.startAsk.mock.calls[1][0].key);
  await act(() => result.current.ask(input));
  expect(fake.client.startAsk.mock.calls[2][0].key).not.toBe(fake.client.startAsk.mock.calls[1][0].key);
});

it("retries a recorded question after a failed read without recording twice", async () => {
  fake.client.startAsk
    .mockReset()
    .mockResolvedValue({ kind: "recorded", value: { conversationId: "c", questionId: "q" } });
  fake.client.askConversation
    .mockReset()
    .mockRejectedValueOnce(new Error())
    .mockResolvedValue({ questions: [{ id: "q", state: "done", hidden: false }] });
  const { result } = renderHook(() => useChat({ projectId: null }));
  await act(() => result.current.ask({ kind: "chat", text: "x", screen: "manager" }));
  await act(async () => {
    result.current.retry?.();
  });
  expect(result.current.questions[0].id).toBe("q");
  expect(fake.client.startAsk).toHaveBeenCalledTimes(1);
});

it("retries stop with the same key and ignores a response after reset", async () => {
  fake.client.stopAsk
    .mockReset()
    .mockResolvedValueOnce({ kind: "result_unknown" })
    .mockResolvedValueOnce({ kind: "recorded", value: {} });
  const { result } = renderHook(() => useChat({ projectId: null }));
  await act(() => result.current.stop("q"));
  await act(async () => {
    result.current.retry?.();
  });
  expect(fake.client.stopAsk.mock.calls[0][0].key).toBe(fake.client.stopAsk.mock.calls[1][0].key);
  let resolve!: (value: unknown) => void;
  fake.client.stopAsk.mockReturnValueOnce(
    new Promise((r) => {
      resolve = r;
    }),
  );
  act(() => {
    void result.current.stop("q");
    result.current.reset();
  });
  await act(async () => {
    resolve({ kind: "refused", code: "late" });
  });
  expect(result.current.failure).toBeNull();
  expect(result.current.pending).toBe(false);
});

it("prevents double writes and ignores late writes on project change and unmount", async () => {
  let resolve!: (value: unknown) => void;
  fake.client.startAsk.mockReset().mockReturnValue(
    new Promise((r) => {
      resolve = r;
    }),
  );
  const { result, rerender, unmount } = renderHook(({ projectId }) => useChat({ projectId }), {
    initialProps: { projectId: "a" as string | null },
  });
  const input = { kind: "chat" as const, text: "x", screen: "manager" };
  act(() => {
    void result.current.ask(input);
    void result.current.ask(input);
  });
  expect(fake.client.startAsk).toHaveBeenCalledTimes(1);
  rerender({ projectId: "b" });
  await act(async () => {
    resolve({ kind: "refused", code: "late" });
  });
  expect(result.current.failure).toBeNull();
  act(() => {
    void result.current.ask(input);
  });
  unmount();
  await act(async () => {
    resolve({ kind: "refused", code: "late" });
  });
});

it("stops followers on project change and replaces a block after loss", async () => {
  let follower!: AskFollower;
  const cancel = vi.fn();
  const q = { id: "q", state: "running", hidden: false, answer: null } as AskQuestion;
  fake.client.askConversation.mockReset().mockResolvedValue({ questions: [q] });
  fake.client.followAsk.mockImplementation((_id: string, on: AskFollower) => {
    follower = on;
    return cancel;
  });
  const { result, rerender, unmount } = renderHook(({ projectId }) => useChat({ projectId }), {
    initialProps: { projectId: "a" as string | null },
  });
  await act(() => result.current.open("c"));
  act(() => {
    follower.block(0, { kind: "finding", text: "first", sources: [] });
    follower.lost();
  });
  act(() => follower.block(0, { kind: "finding", text: "replacement", sources: [] }));
  expect(result.current.questions[0].answer?.blocks).toHaveLength(1);
  expect(result.current.questions[0].answer?.blocks[0]).toHaveProperty("text", "replacement");
  rerender({ projectId: "b" });
  expect(cancel).toHaveBeenCalled();
  act(() => follower.block(0, { kind: "finding", text: "late", sources: [] }));
  expect(result.current.questions).toEqual([]);
  await act(() => result.current.open("c"));
  unmount();
  expect(cancel).toHaveBeenCalledTimes(2);
});

it("resets when the conversation disappears after a loss", async () => {
  let follower!: AskFollower;
  fake.client.askConversation
    .mockReset()
    .mockResolvedValueOnce({ questions: [{ id: "q", state: "running", hidden: false }] })
    .mockResolvedValueOnce(null);
  fake.client.followAsk.mockImplementation((_id: string, on: AskFollower) => {
    follower = on;
    return () => {};
  });
  const { result } = renderHook(() => useChat({ projectId: null }));
  await act(() => result.current.open("c"));
  await act(async () => {
    follower.lost();
  });
  expect(result.current.conversationId).toBeNull();
  expect(result.current.connecting).toBe(false);
});

it("reset stops following and ignores subsequent events", async () => {
  let follower!: AskFollower;
  const cancel = vi.fn();
  fake.client.askConversation.mockResolvedValue({
    questions: [{ id: "q", state: "running", hidden: false }],
  });
  fake.client.followAsk.mockImplementation((_id: string, on: AskFollower) => {
    follower = on;
    return cancel;
  });
  const { result } = renderHook(() => useChat({ projectId: null }));
  await act(() => result.current.open("c"));
  act(() => {
    result.current.reset();
    follower.hidden();
  });
  expect(cancel).toHaveBeenCalledOnce();
  expect(result.current.questions).toEqual([]);
});

it.each(["block", "answer", "hidden"] as const)(
  "a table asked meanwhile does not undo the %s of the running question",
  async (event) => {
    let follower!: AskFollower;
    let read!: (value: unknown) => void;
    const q = { id: "q", state: "running", hidden: false, answer: null } as AskQuestion;
    const table = { id: "t", state: "done", hidden: false, answer: null } as AskQuestion;
    const text = { kind: "finding" as const, text: "shown", sources: [] };
    fake.client.askConversation
      .mockReset()
      .mockResolvedValueOnce({ questions: [q] })
      .mockReturnValueOnce(new Promise((r) => (read = r)));
    fake.client.quickAsk.mockResolvedValue({
      kind: "recorded",
      value: { conversationId: "c", questionId: "t" },
    });
    fake.client.followAsk.mockImplementation((_id: string, on: AskFollower) => {
      follower = on;
      return () => {};
    });
    const { result } = renderHook(() => useChat({ projectId: null }));
    await act(() => result.current.open("c"));
    await act(async () => {
      void result.current.quick("running");
    });
    act(() => {
      if (event === "block") follower.block(0, text);
      else if (event === "hidden") follower.hidden();
      else follower.answer({ ...q, state: "done", answer: { blocks: [text] } } as unknown as AskQuestion);
    });
    // Máy chủ đọc trước khi câu đang chạy đổi trạng thái.
    await act(async () => read({ questions: [q, table] }));
    expect(result.current.questions.map((item) => item.id)).toEqual(["q", "t"]);
    const shown = result.current.questions[0];
    expect(shown.hidden).toBe(event === "hidden");
    if (event !== "hidden") expect(shown.answer?.blocks[0]).toEqual(text);
    expect(shown.state).toBe(event === "answer" ? "done" : "running");
  },
);

it("a slow read after a loss does not undo what came on the new connection", async () => {
  let follower!: AskFollower;
  let read!: (value: unknown) => void;
  const q = { id: "q", state: "running", hidden: false, answer: null } as AskQuestion;
  fake.client.askConversation
    .mockReset()
    .mockResolvedValueOnce({ questions: [q] })
    .mockReturnValueOnce(new Promise((r) => (read = r)));
  fake.client.followAsk.mockImplementation((_id: string, on: AskFollower) => {
    follower = on;
    return () => {};
  });
  const { result } = renderHook(() => useChat({ projectId: null }));
  await act(() => result.current.open("c"));
  act(() => follower.lost());
  act(() => follower.block(0, { kind: "finding", text: "new", sources: [] }));
  await act(async () => read(null));
  expect(result.current.conversationId).toBe("c");
  expect(result.current.questions[0].answer?.blocks[0]).toHaveProperty("text", "new");
});

it("counts an answer that ended while it was followed, not one opened from the history", async () => {
  let follower: AskFollower | undefined;
  const done = { id: "old", state: "done", hidden: false } as AskQuestion;
  const running = { id: "q", state: "running", hidden: false } as AskQuestion;
  fake.client.askConversation.mockResolvedValue({ questions: [done] });
  fake.client.followAsk.mockImplementation((_id: string, on: AskFollower) => {
    follower = on;
    return () => {};
  });
  const { result } = renderHook(() => useChat({ projectId: null }));
  await act(() => result.current.open("c"));
  expect(result.current.completed).toBe(0);
  fake.client.askConversation.mockResolvedValue({ questions: [done, running] });
  await act(() => result.current.open("c"));
  act(() => follower?.state({ state: "done", reason: null }));
  act(() => follower?.answer({ ...running, state: "done" }));
  expect(result.current.completed).toBe(1);
});
