import type { AskBlock, AskFollower, AskManagerClient, AskQuestion } from "../ask-manager";
import type { WriteResult } from "../agent-management";
import type { Transport } from "./agent-drafts-client";
import { apiError, jsonObject } from "./errors";
import type { EventSourceLike } from "./event-stream";

const base = "/api/v1/ask-manager";
type Options = { origin: string; eventSource(url: string): EventSourceLike; onSessionEnded?(): void };
const id = encodeURIComponent;
function query(values: Record<string, string | null>) {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) if (value !== null) q.set(key, value);
  return q.size ? `?${q}` : "";
}
export function askManagerApi(transport: Transport, options: Options): AskManagerClient {
  async function read(path: string) {
    const r = await transport.request(path);
    if (!r.ok) throw apiError(r.status === 404 ? "not_found" : "response_lost");
    return r;
  }
  async function write<T>(
    path: string,
    key: string,
    body: object,
    method = "POST",
    etag: string | null = null,
  ): Promise<WriteResult<T>> {
    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        "Idempotency-Key": key,
        "X-CSRF-Token": await transport.token(),
      };
      if (etag !== null) headers["If-Match"] = etag;
      const r = await transport.request(path, { method, headers, body: JSON.stringify(body) });
      if (r.status === 404) return { kind: "not_found" };
      const v = jsonObject(await transport.json(r));
      if (!v) return { kind: "result_unknown" };
      if ([403, 422, 429].includes(r.status) && typeof v.code === "string")
        return { kind: "refused", code: v.code };
      if (v.kind === "recorded" && jsonObject(v.value)) return { kind: "recorded", value: v.value as T };
      if (v.kind === "stale" && typeof v.current_revision === "number")
        return { kind: "stale", currentRevision: v.current_revision };
      if (v.kind === "conflict")
        return { kind: "conflict", code: typeof v.code === "string" ? v.code : "conflict" };
      if (r.status === 409 && typeof v.code === "string") return { kind: "conflict", code: v.code };
      return { kind: "result_unknown" };
    } catch {
      return { kind: "result_unknown" };
    }
  }
  return {
    askCalls: async (input) =>
      (await transport.json(await read(`${base}/calls${query(input)}`))) as Awaited<
        ReturnType<AskManagerClient["askCalls"]>
      >,
    async resolveAskCall({ callId, actualTokens, key }) {
      const r = await transport.request(`${base}/calls/${id(callId)}/resolve`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": key,
          "X-CSRF-Token": await transport.token(),
        },
        body: JSON.stringify({ actualTokens }),
      });
      const v = jsonObject(await transport.json(r));
      if (!v) throw apiError("response_lost");
      if (v.kind === "recorded") return { kind: "recorded", value: v.value };
      if (v.kind === "pending" && typeof v.status_url === "string")
        return { kind: "pending", statusUrl: v.status_url };
      if (v.kind === "conflict") return { kind: "conflict", code: String(v.code ?? "conflict") };
      if (v.kind === "stale") return { kind: "stale", currentRevision: Number(v.current_revision) };
      if (v.kind === "precondition_required")
        return { kind: "precondition_required", reloadUrl: String(v.reload_url ?? "") };
      if (v.kind === "blocked")
        return { kind: "blocked", reasons: Array.isArray(v.reasons) ? v.reasons : [] };
      if (r.status === 404) return { kind: "blocked", reasons: ["project_unavailable"] };
      throw apiError("response_lost");
    },
    askState: async () =>
      (await transport.json(await read(`${base}/state`))) as Awaited<
        ReturnType<AskManagerClient["askState"]>
      >,
    askConversations: async (input) =>
      (await transport.json(await read(`${base}/conversations${query(input)}`))) as Awaited<
        ReturnType<AskManagerClient["askConversations"]>
      >,
    async askConversation(value) {
      const r = await transport.request(`${base}/conversations/${id(value)}`);
      if (r.status === 404) return null;
      if (!r.ok) throw apiError("response_lost");
      return (await transport.json(r)) as Awaited<ReturnType<AskManagerClient["askConversation"]>>;
    },
    startAsk: ({ key, ...body }) => write(`${base}/conversations`, key, body),
    askMore: ({ key, conversationId, ...body }) =>
      write(`${base}/conversations/${id(conversationId)}/questions`, key, body),
    quickAsk: ({ key, ...body }) => write(`${base}/quick`, key, body),
    createReport: ({ key, ...body }) => write(`${base}/reports`, key, body),
    stopAsk: ({ key, questionId }) => write(`${base}/questions/${id(questionId)}/cancel`, key, {}),
    deleteAsk: ({ key, conversationId }) =>
      write(`${base}/conversations/${id(conversationId)}`, key, {}, "DELETE"),
    useAskDraft: ({ key, questionId, block }) =>
      write(`${base}/questions/${id(questionId)}/draft`, key, { block }),
    async askMarkdown(questionId) {
      const r = await transport.request(`${base}/questions/${id(questionId)}/markdown`);
      // 409: câu chưa xong hoặc nội dung đã bị ẩn, thử lại cũng không có.
      if (!r.ok) throw apiError([404, 409].includes(r.status) ? "not_found" : "response_lost");
      const match = /^attachment; filename="(ask-manager-[a-z]+(?:-[a-z]+)*-\d{4}-\d{2}-\d{2}\.md)"$/.exec(
        r.headers.get("Content-Disposition") ?? "",
      );
      return { name: match?.[1] ?? "ask-manager.md", text: await r.text() };
    },
    async askSchedule(projectId) {
      const r = await read(`${base}/report-schedule${query({ projectId })}`);
      return {
        value: (await transport.json(r)) as Awaited<ReturnType<AskManagerClient["askSchedule"]>>["value"],
        etag: r.headers.get("ETag"),
      };
    },
    saveAskSchedule: ({ projectId, etag, key, ...body }) =>
      write(`${base}/report-schedule${query({ projectId })}`, key, body, "PUT", etag),
    followAsk: (questionId, on) =>
      follow(`${options.origin}${base}/questions/${id(questionId)}/events`, on, options),
  };
}
function follow(url: string, on: AskFollower, options: Options) {
  let active = true,
    source: EventSourceLike | null = null,
    timer: ReturnType<typeof setTimeout> | null = null,
    attempt = 0;
  const stop = () => {
    active = false;
    source?.close();
    source = null;
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };
  const lost = () => {
    if (!active || !source) return;
    source.close();
    source = null;
    on.lost();
    if (!active) return;
    const waits = [1000, 2000, 5000, 10000, 30000];
    timer = setTimeout(open, waits[Math.min(attempt++, waits.length - 1)]);
  };
  const open = () => {
    if (!active) return;
    timer = null;
    try {
      source = options.eventSource(url);
    } catch {
      source = { readyState: 2, close() {}, onopen: null, onerror: null };
      lost();
      return;
    }
    const current = source;
    current.onopen = () => {
      if (active && source === current) attempt = 0;
    };
    current.onerror = () => {
      if (source === current) lost();
    };
    for (const type of ["state", "block", "answer", "hidden", "closed"])
      current.addEventListener?.(type, (event) => {
        if (!active || source !== current) return;
        let v: Record<string, unknown> | null;
        try {
          v = jsonObject(JSON.parse(event.data));
        } catch {
          lost();
          return;
        }
        if (!v) {
          lost();
          return;
        }
        if (
          type === "state" &&
          typeof v.state === "string" &&
          (v.reason === null || typeof v.reason === "string")
        ) {
          const terminal = v.state === "failed" || v.state === "cancelled";
          if (terminal) stop();
          on.state({ state: v.state, reason: v.reason });
        } else if (
          type === "block" &&
          Number.isSafeInteger(v.index) &&
          (v.index as number) >= 0 &&
          jsonObject(v.block) &&
          typeof (v.block as Record<string, unknown>).kind === "string"
        )
          on.block(v.index as number, v.block as AskBlock);
        else if (type === "answer" && typeof v.id === "string" && typeof v.state === "string") {
          stop();
          on.answer(v as AskQuestion);
        } else if (type === "hidden" && typeof v.id === "string") {
          stop();
          on.hidden();
        } else if (type === "closed") {
          stop();
          options.onSessionEnded?.();
          on.closed();
        } else lost();
      });
  };
  open();
  return stop;
}
