"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useWritable } from "@/components/async-state";
import { Button } from "@/components/ui/button";
import type { Suggestion } from "@/lib/agent-management";
import { useStudio } from "@/lib/studio-provider";
import { RegistrySuggestions } from "./registry-suggestions";
import { suggestionProblem } from "./suggestion-messages";
import { useCommand } from "./use-command";

type Props = {
  stageId: string;
  locale: "en" | "vi";
  hasDraft: boolean;
  onDraftCreated: () => void;
  onCount: (open: number | null) => void;
};
export function RegistrySuggestionsPanel({
  stageId,
  locale,
  hasDraft,
  onDraftCreated,
  onCount,
}: Props): React.ReactElement {
  const { client } = useStudio();
  const writable = useWritable();
  const [items, setItems] = useState<Suggestion[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [problem, setProblem] = useState<{ kind: "stale" | "failed" | "code"; code?: string } | null>(null);
  const { busy, lost, run, resend } = useCommand();
  const serial = useRef(0);
  const stage = useRef(stageId);
  const count = useRef(onCount);
  const alert = useRef<HTMLDivElement>(null);
  useEffect(() => {
    stage.current = stageId;
    count.current = onCount;
  }, [stageId, onCount]);
  const read = useCallback(
    async (next: string | null, previous: Suggestion[] = []) => {
      if (!client) return;
      const current = ++serial.current;
      setLoading(true);
      setFailed(false);
      count.current(null);
      try {
        const page = await client.agentSuggestions({ stage: stageId, cursor: next });
        if (current !== serial.current || stage.current !== stageId) return;
        const combined = [...previous, ...page.items];
        setItems(combined);
        setCursor(page.nextCursor);
        count.current(
          page.nextCursor === null ? combined.filter((item) => item.state === "open").length : null,
        );
      } catch {
        if (current !== serial.current || stage.current !== stageId) return;
        setFailed(true);
      } finally {
        if (current === serial.current && stage.current === stageId) setLoading(false);
      }
    },
    [client, stageId],
  );
  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => {
      if (!active) return;
      setItems([]);
      setCursor(null);
      setProblem(null);
      void read(null);
    });
    const sequence = serial;
    return () => {
      active = false;
      sequence.current++;
    };
  }, [read]);
  useEffect(() => {
    if (problem || lost) alert.current?.focus();
  }, [problem, lost]);
  function command(item: Suggestion, action: "draft" | "dismiss") {
    if (!client) return;
    const input = { id: item.id, revision: item.revision, etag: item.etag, key: crypto.randomUUID() };
    setProblem(null);
    void run(
      () => (action === "draft" ? client.draftSuggestion(input) : client.dismissSuggestion(input)),
      async (answer) => {
        if (stage.current !== stageId) return;
        if (answer.kind === "recorded") {
          if (action === "draft") onDraftCreated();
          else await read(null);
        } else if (answer.kind === "stale" || answer.kind === "not_found") {
          setProblem({ kind: "stale" });
          await read(null);
        } else if (answer.kind === "conflict" || answer.kind === "refused")
          setProblem({ kind: "code", code: answer.code });
        else setProblem({ kind: "failed" });
      },
    );
  }
  const vi = locale === "vi";
  const message = lost
    ? vi
      ? "Mất phản hồi. Hãy gửi lại đúng lệnh này."
      : "The answer was lost. Send the same command again."
    : problem?.kind === "stale"
      ? vi
        ? "Đề xuất đã đổi. Danh sách đã được tải lại."
        : "This suggestion changed. The list was read again."
      : problem?.kind === "failed"
        ? vi
          ? "Có lỗi. Hãy thử lại."
          : "Something went wrong. Try again."
        : problem?.kind === "code"
          ? suggestionProblem(problem.code ?? "", locale)
          : null;
  return (
    <div className="space-y-4">
      {hasDraft && (
        <p>
          {vi
            ? "Stage này đã có bản nháp. Hãy duyệt hoặc bỏ bản đó trước."
            : "This stage already has a draft. Approve or discard it first."}
        </p>
      )}
      {message && (
        <div role="alert" tabIndex={-1} ref={alert}>
          {message}{" "}
          {lost && (
            <Button disabled={busy} onClick={() => void resend()}>
              {vi ? "Gửi lại" : "Send again"}
            </Button>
          )}
        </div>
      )}
      {loading && <p role="status">{vi ? "Đang tải đề xuất…" : "Loading suggestions…"}</p>}
      {failed && (
        <div role="alert">
          {vi ? "Không tải được đề xuất." : "Could not load suggestions."}{" "}
          <Button onClick={() => void read(null)}>{vi ? "Thử lại" : "Try again"}</Button>
        </div>
      )}
      {!failed && !(loading && items.length === 0) && (
        <RegistrySuggestions
          items={items}
          hasMore={cursor !== null}
          disabled={hasDraft || busy || lost || !writable || loading}
          locale={locale}
          onMore={() => void read(cursor, items)}
          onDraft={(item) => command(item, "draft")}
          onDismiss={(item) => command(item, "dismiss")}
        />
      )}
    </div>
  );
}
