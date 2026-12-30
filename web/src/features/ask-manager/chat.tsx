"use client";
import { Textarea } from "@/components/ui/textarea";
import { useCallback, useEffect, useRef, useState } from "react";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import { registry } from "@/lib/registry";
import { formatTokens } from "@/lib/format";
import type { AskState } from "@/lib/ask-manager";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Select, SelectField } from "@/components/ui/select";
import { Turn } from "./turn";
import { Reports } from "./reports";
import { History } from "./history";
import { useChat } from "./use-chat";
import { reasonMessage, useWideAsk } from "./messages";
import type { AskRequest } from "./ask-provider";

export function Chat({ isOpen, request, close }: { isOpen: boolean; request: AskRequest; close(): void }) {
  const { client, projects } = useStudio();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const [project, setProject] = useState<string | null>(request.projectId ?? null);
  const [section, setSection] = useState<"chat" | "reports" | "history">("chat");
  const [draft, setDraft] = useState(request.draftStage);
  const [screen, setScreen] = useState(
    request.draftStage ? `registry:${request.draftStage.id}` : (request.ask?.screen ?? "manager"),
  );
  const [text, setText] = useState("");
  const [state, setState] = useState<AskState | null>(null);
  const [stateError, setStateError] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const wide = useWideAsk();
  const panel = useRef<HTMLElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const latest = useRef<HTMLDivElement>(null);
  const openedDraft = useRef(draft);
  const started = useRef(false);
  const chat = useChat({ projectId: project });
  const load = useCallback(() => {
    if (!client) {
      setStateError(true);
      return;
    }
    void client
      .askState()
      .then((value) => {
        setState(value);
        setStateError(false);
      })
      .catch(() => {
        setState(null);
        setStateError(true);
      });
  }, [client]);
  useEffect(() => {
    if (isOpen) {
      (openedDraft.current ? input.current : title.current)?.focus();
    }
  }, [isOpen]);
  useEffect(() => {
    if (isOpen) queueMicrotask(load);
  }, [isOpen, load]);
  useEffect(() => {
    if (!isOpen) return;
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.isComposing && (!wide || panel.current?.contains(document.activeElement)))
        close();
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [isOpen, close, wide]);
  const { ask } = chat;
  useEffect(() => {
    if (isOpen && client && request.ask && !started.current) {
      let active = true;
      queueMicrotask(() => {
        if (active && !started.current && request.ask) {
          started.current = true;
          void ask(request.ask);
        }
      });
      return () => {
        active = false;
      };
    }
  }, [isOpen, client, request, ask]);
  useEffect(() => {
    if (chat.completed) {
      queueMicrotask(() => {
        setAnnouncement(vi ? "Câu trả lời đã sẵn sàng" : "Answer ready");
        load();
      });
    }
  }, [chat.completed, load, vi]);
  const strong =
    !!draft && ["planner", "developer", "reviewer"].includes(registry.stages[draft.id]?.role ?? "");
  const tier = strong ? state?.strong : state?.cheap;
  const exhausted =
    state && state.fund.limit !== null && state.fund.used + state.fund.held >= state.fund.limit;
  const ready = (!!tier?.ready || tier?.code === "busy") && !exhausted && !stateError;
  useEffect(() => {
    if (isOpen && openedDraft.current && ready) {
      input.current?.focus();
      openedDraft.current = undefined;
    }
  }, [isOpen, ready]);
  useEffect(() => {
    if (chat.questions.length) latest.current?.scrollIntoView?.({ block: "start" });
  }, [chat.questions.length]);
  const owner = chat.failure?.code === "owner_required";
  const send = (
    value = text,
    kind: "chat" | "explain" | "draft" = draft ? "draft" : "chat",
    sendScreen = screen,
    again = false,
  ) => {
    if (!value.trim() || !ready || chat.pending) return;
    setText("");
    setDraft(undefined);
    setAnnouncement("");
    void chat.ask({ kind, text: value.trim(), screen: sendScreen, again }).then((result) => {
      if (result === "refused" || result === "conflict") setText((current) => current || value);
    });
  };
  if (!isOpen) return null;
  return (
    <section
      ref={panel}
      aria-label="Ask Manager"
      className="fixed inset-y-0 right-0 z-40 flex w-full max-w-md flex-col border-l border-border bg-popover text-sm shadow-xl min-[1400px]:sticky min-[1400px]:top-0 min-[1400px]:h-screen min-[1400px]:w-[26rem] min-[1400px]:shrink-0 min-[1400px]:shadow-none"
    >
      <header className="grid gap-3 border-b border-border p-4">
        <div className="flex justify-between">
          <h2 ref={title} tabIndex={-1} className="font-semibold">
            Ask Manager
          </h2>
          <Button variant="outline" size="sm" onClick={close}>
            {vi ? "Đóng" : "Close"}
          </Button>
        </div>
        <div role="group" aria-label={vi ? "Các phần" : "Sections"} className="flex border-b border-border">
          {(["chat", "reports", "history"] as const).map((s) => (
            <Button
              variant="ghost"
              key={s}
              type="button"
              className={section === s ? "bg-selected text-selected-foreground" : "text-muted-foreground"}
              aria-pressed={section === s}
              onClick={() => setSection(s)}
            >
              {s === "chat"
                ? vi
                  ? "Hỏi đáp"
                  : "Chat"
                : s === "reports"
                  ? vi
                    ? "Báo cáo"
                    : "Reports"
                  : vi
                    ? "Lịch sử"
                    : "History"}
            </Button>
          ))}
        </div>
        <div className="flex items-center justify-between gap-2">
          <SelectField label={vi ? "Dự án" : "Project"} layout="inline">
            <Select
              aria-label={vi ? "Dự án" : "Project"}
              value={project ?? ""}
              onChange={(e) => {
                setProject(e.target.value || null);
                chat.reset();
                setDraft(undefined);
              }}
            >
              <option value="">{vi ? "Tất cả dự án" : "All projects"}</option>
              {projects.map((p) => (
                <option key={p.projectId} value={p.projectId}>
                  {p.name}
                </option>
              ))}
            </Select>
          </SelectField>
          {chat.questions.length > 0 && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                chat.reset();
                setDraft(undefined);
              }}
            >
              {vi ? "Cuộc mới" : "New chat"}
            </Button>
          )}
        </div>
      </header>
      {section !== "chat" ? (
        <div className="relative min-w-0 flex-1 overflow-x-hidden overflow-y-auto p-4">
          {section === "reports" ? (
            <Reports
              project={project}
              ready={ready && !chat.pending}
              create={(kind, requestKey) => {
                setSection("chat");
                setAnnouncement("");
                void chat.report({ kind, requestKey });
              }}
            />
          ) : (
            <History
              key={project ?? "all"}
              project={project}
              open={(id) => {
                setSection("chat");
                void chat.open(id);
              }}
              deleted={(id) => {
                if (chat.conversationId === id) chat.reset();
                title.current?.focus();
              }}
            />
          )}
        </div>
      ) : (
        <>
          <div
            role="region"
            aria-label={vi ? "Cuộc trò chuyện" : "Conversation"}
            tabIndex={0}
            className="relative flex min-h-0 min-w-0 flex-1 flex-col gap-5 overflow-x-hidden overflow-y-auto p-4 [overflow-anchor:none]"
          >
            {stateError && (
              <div role="alert">
                {vi ? "Không đọc được trạng thái Ask Manager." : "Could not read Ask Manager status."}{" "}
                <Button variant="outline" size="sm" onClick={load}>
                  {vi ? "Thử lại" : "Try again"}
                </Button>
              </div>
            )}
            {!stateError && state && (!ready || tier?.code === "busy") && (
              <div role="status" className="grid gap-2">
                {tier?.code === "busy" && !exhausted ? (
                  <p>{reasonMessage("busy", locale)}</p>
                ) : exhausted || tier?.code === "budget_day" ? (
                  <>
                    <h3 className="font-semibold">
                      {vi ? "Đã dùng hết hạn mức chat hôm nay" : "Today's chat limit is used up"}
                    </h3>
                    <p>
                      {vi
                        ? 'Bạn hỏi tiếp được sau 00:00. Stage vẫn chạy, và các nút ở mục "Không dùng AI" vẫn dùng được.'
                        : 'You can ask again after 00:00. Stages keep running, and the buttons under "No AI" still work.'}
                    </p>
                    {tier?.returnsAt && (
                      <p>{new Date(tier.returnsAt).toLocaleString(locale === "vi" ? "vi-VN" : "en-US")}</p>
                    )}
                    <Link href="/cost" className="text-link underline">
                      {vi ? "Đổi hạn mức ở Cost" : "Change the limit in Cost"}
                    </Link>
                  </>
                ) : tier?.code === "no_account" ? (
                  <>
                    <h3 className="font-semibold">
                      {vi
                        ? "Đăng nhập một tài khoản hoặc thêm API key"
                        : "Sign in to an account or add an API key"}
                    </h3>
                    <Link href="/workspace/runtime" className="text-link underline">
                      {vi ? "Mở Tài khoản và model" : "Open Accounts & models"}
                    </Link>
                  </>
                ) : (
                  <p>
                    {reasonMessage(tier?.code ?? null, locale)}{" "}
                    {tier?.returnsAt &&
                      new Date(tier.returnsAt).toLocaleString(locale === "vi" ? "vi-VN" : "en-US")}{" "}
                    {["needs_signin", "model_missing", "model_off", "key", "money"].includes(
                      tier?.code ?? "",
                    ) && (
                      <Link href="/workspace/runtime" className="text-link underline">
                        {vi ? "Mở Tài khoản và model" : "Open Accounts & models"}
                      </Link>
                    )}
                  </p>
                )}
              </div>
            )}
            {!stateError &&
              state &&
              ready &&
              !chat.failure &&
              !chat.connecting &&
              chat.questions.length === 0 && (
                <div className="grid gap-2">
                  <h3 className="font-semibold">
                    {vi ? "Bạn muốn biết điều gì?" : "What do you want to know?"}
                  </h3>
                  <p className="text-muted-foreground">
                    {vi
                      ? "Tôi đọc được request, lỗi, chi phí, quota và cấu hình agent. Tôi không thay đổi được gì."
                      : "I read requests, failures, cost, quota and agent settings. I cannot change anything."}
                  </p>
                </div>
              )}
            {chat.failure && !owner && (
              <div role="alert">
                {reasonMessage(chat.failure.code, locale)}{" "}
                {chat.retry && (
                  <Button variant="outline" size="sm" onClick={chat.retry}>
                    {vi ? "Thử lại" : "Try again"}
                  </Button>
                )}
              </div>
            )}
            {chat.connecting && <p role="status">{vi ? "Đang kết nối lại" : "Reconnecting"}</p>}
            {chat.questions.map((q, index) => (
              <div
                key={q.id}
                ref={index === chat.questions.length - 1 ? latest : undefined}
                className={index === chat.questions.length - 1 ? "min-h-full shrink-0" : "shrink-0"}
              >
                <Turn
                  question={q}
                  screen={screen}
                  stop={(id) => void chat.stop(id)}
                  again={() =>
                    q.text &&
                    (q.kind === "chat" || q.kind === "explain" || q.kind === "draft") &&
                    send(q.text, q.kind, screen, true)
                  }
                />
              </div>
            ))}
          </div>
          <footer className="grid gap-2 border-t border-border p-4">
            <div className="flex flex-wrap gap-2">
              <small className="w-full">{vi ? "Không dùng AI" : "No AI"}</small>
              {(
                [
                  ["cost_week", vi ? "Chi phí tuần này" : "Cost this week"],
                  ["running", vi ? "Đang chạy gì?" : "What is running?"],
                  ["waiting", vi ? "Chờ tôi" : "Waiting for me"],
                ] as const
              ).map(([name, label]) => (
                <Button
                  key={name}
                  variant="outline"
                  size="sm"
                  disabled={chat.pending}
                  onClick={() => {
                    setAnnouncement("");
                    void chat.quick(name);
                  }}
                >
                  {label}
                </Button>
              ))}
            </div>
            <div className="flex flex-wrap gap-2">
              <small className="w-full">{vi ? "Dùng AI" : "Uses AI"}</small>
              <Button
                variant="outline"
                size="sm"
                disabled={!ready || chat.pending}
                onClick={() => send(vi ? "Tóm tắt hôm nay" : "Summarize today", "chat")}
              >
                {vi ? "Tóm tắt hôm nay" : "Summarize today"}
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={!ready || chat.pending}
                onClick={() => {
                  setAnnouncement("");
                  void chat.report({ kind: "week", requestKey: null });
                }}
              >
                {vi ? "Báo cáo tuần" : "Weekly report"}
              </Button>
            </div>
            {draft && (
              <div className="flex items-center justify-between gap-2">
                <p>
                  {vi ? `Soạn thay đổi prompt cho ${draft.name}` : `Draft a prompt change for ${draft.name}`}
                  <br />
                  <span>
                    {strong
                      ? vi
                        ? "Dùng model mạnh"
                        : "Uses the strong model"
                      : vi
                        ? "Dùng model nhẹ"
                        : "Uses the light model"}
                  </span>
                </p>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setDraft(undefined);
                    setScreen("manager");
                  }}
                >
                  {vi ? "Hủy" : "Cancel"}
                </Button>
              </div>
            )}
            {owner ? (
              <p>{vi ? "Chỉ chủ sở hữu có thể gửi câu hỏi." : "Only the owner can send questions."}</p>
            ) : (
              <form
                className="flex items-end gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  send();
                }}
              >
                <label className="sr-only" htmlFor="ask-input">
                  {vi ? "Câu hỏi của bạn" : "Your question"}
                </label>
                <Textarea
                  ref={input}
                  id="ask-input"
                  className="min-w-0 flex-1 resize-none"
                  rows={2}
                  placeholder={
                    draft
                      ? vi
                        ? "Agent cần làm khác đi điều gì?"
                        : "What should the agent do differently?"
                      : vi
                        ? "Hỏi bất cứ điều gì về YuCrew"
                        : "Ask about anything in YuCrew"
                  }
                  maxLength={4000}
                  value={text}
                  disabled={!ready}
                  onChange={(e) => setText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                      e.preventDefault();
                      send();
                    }
                  }}
                />
                <Button type="submit" disabled={!ready || !text.trim() || chat.pending}>
                  {vi ? "Gửi" : "Send"}
                </Button>
              </form>
            )}
            {tier && (tier.kind || tier.account) && (
              <p className="text-sm text-muted-foreground">
                {vi ? "Trả lời bằng " : "Answers using "}
                {tier.account ??
                  (tier.kind === "api_key"
                    ? "API key"
                    : vi
                      ? "tài khoản đã đăng nhập"
                      : "a signed-in account")}
                {tier.account && tier.model ? ` · ${tier.model}` : ""}
              </p>
            )}
            <small>
              {state
                ? `${formatTokens(state.fund.used, locale)} ${vi ? "trên" : "of"} ${state.fund.limit === null ? (vi ? "Chưa có số liệu" : "No data") : formatTokens(state.fund.limit, locale)} ${vi ? "token đã dùng hôm nay" : "tokens used today"}`
                : vi
                  ? "Chưa có số liệu"
                  : "No data"}
            </small>
            <span key={chat.completed} className="sr-only" aria-live="polite">
              {announcement}
            </span>
          </footer>
        </>
      )}
    </section>
  );
}
