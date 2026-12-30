"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useT } from "@/lib/i18n/provider";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { CloseDesignThreadInput, DesignThreadView, OpenDesignThreadInput } from "@/lib/studio-client";
import { comparisonName } from "@/lib/comparison-key";
import { TimeAgo } from "@/components/time-ago";
import { Button } from "@/components/ui/button";
import { Select, SelectField } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { CommandFeedback, type Feedback } from "./command-feedback";
import { Section } from "./evidence";

export type CommentObject = { kind: "component" | "token" | "screen"; id: string; name: string };
export type CommentSelection = { kind: CommentObject["kind"]; id: string; serial: number };
export function DesignComments({
  projectId,
  requestId,
  digest,
  writable,
  objects,
  selection,
  onOpenCount,
}: {
  projectId: string;
  requestId: string;
  digest: string;
  writable: boolean;
  objects: CommentObject[];
  selection?: CommentSelection;
  onOpenCount?(count: number | null): void;
}) {
  const t = useT();
  const { client, refresh, snapshot } = useStudio();
  const seq = snapshot?.streamSeq;
  const [threads, setThreads] = useState<DesignThreadView[] | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    onOpenCount?.(
      error || threads === null ? null : threads.filter((thread) => thread.status === "open").length,
    );
  }, [threads, error, onOpenCount]);
  const [kind, setKind] = useState<CommentObject["kind"]>("component");
  const [target, setTarget] = useState("");
  const [seenSelection, setSeenSelection] = useState(selection);
  if (selection !== seenSelection) {
    setSeenSelection(selection);
    if (selection) {
      setKind(selection.kind);
      setTarget(selection.id);
    }
  }
  const [body, setBody] = useState("");
  const [closing, setClosing] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const lock = useRef(false);
  const action = useRef<(() => Promise<void>) | null>(null);
  const onRecorded = useRef<(() => void) | null>(null);
  const read = useCallback(async () => {
    if (!client) return;
    try {
      const result = await client.designThreads(projectId, requestId);
      setThreads(result);
      setError(false);
    } catch {
      setError(true);
    }
  }, [client, projectId, requestId]);
  // Đọc lại khi snapshot đổi: tab khác góp ý, hoặc có bản thiết kế mới.
  useEffect(() => {
    if (!client || seq === undefined) return;
    let active = true;
    void client.designThreads(projectId, requestId).then(
      (result) => {
        if (active) {
          setThreads(result);
          setError(false);
        }
      },
      () => {
        if (active) setError(true);
      },
    );
    return () => {
      active = false;
    };
  }, [client, projectId, requestId, seq]);
  useEffect(() => {
    if (!selection) return;
    input.current?.focus();
  }, [selection]);
  const sendOpen = useCallback((value: OpenDesignThreadInput) => client!.openDesignThread(value), [client]);
  const sendClose = useCallback(
    (value: CloseDesignThreadInput) => client!.closeDesignThread(value),
    [client],
  );
  const open = useCommandIntent<OpenDesignThreadInput, unknown>(sendOpen);
  const close = useCommandIntent<CloseDesignThreadInput, unknown>(sendClose);
  const kinds = (["component", "token", "screen"] as const).filter((k) => objects.some((o) => o.kind === k));
  const shownKind = kinds.includes(kind) ? kind : (kinds[0] ?? kind);
  const choices = objects.filter((o) => o.kind === shownKind);
  const selected = choices.some((o) => o.id === target) ? target : (choices[0]?.id ?? "");
  async function execute(
    run: () => Promise<import("@/lib/studio-client").CommandResult<unknown>>,
    success: () => void,
  ) {
    if (lock.current || !client) return;
    lock.current = true;
    setBusy(true);
    setFeedback(null);
    action.current = () => execute(run, success);
    onRecorded.current = success;
    try {
      const result = await run();
      if (result.kind === "recorded") {
        success();
        await Promise.all([read(), refresh()]);
      } else {
        setFeedback(result);
        if (result.kind === "stale") await Promise.all([read(), refresh()]);
      }
    } catch {
      setFeedback({ kind: "unknown" });
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  function add() {
    if (!selected || !body.trim() || body.length > 4000) return;
    void execute(
      () => open({ projectId, requestId, digest, targetKind: shownKind, targetId: selected, body }),
      () => setBody(""),
    );
  }
  function finish(thread: DesignThreadView) {
    if (!reason.trim() || reason.length > 4000) return;
    void execute(
      () =>
        close({
          projectId,
          requestId,
          threadId: thread.id,
          revision: thread.revision,
          etag: thread.etag,
          reason,
        }),
      () => {
        setClosing(null);
        setReason("");
      },
    );
  }
  const label = (kind: CommentObject["kind"]) => t(`approvals.commentKind.${kind}`);
  const display = (kind: string, id: string) =>
    objects.find((o) => o.kind === kind && o.id === id)?.name ??
    (kind === "screen" ? comparisonName(id) : id);
  return (
    <Section id="design-comments" title={t("approvals.commentsTitle")}>
      <p className="text-sm text-muted-foreground">{t("approvals.commentsHelp")}</p>
      {writable && (
        <div className="my-4 space-y-3">
          <SelectField label={t("approvals.commentKindLabel")} layout="stacked">
            <Select
              value={shownKind}
              onChange={(e) => {
                setKind(e.target.value as CommentObject["kind"]);
                setTarget("");
              }}
            >
              {kinds.map((k) => (
                <option key={k} value={k}>
                  {label(k)}
                </option>
              ))}
            </Select>
          </SelectField>
          <SelectField label={t("approvals.commentObject")} layout="stacked">
            <Select value={selected} onChange={(e) => setTarget(e.target.value)}>
              {choices.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </Select>
          </SelectField>
          <label className="block">
            {t("approvals.commentText")}{" "}
            <Textarea
              ref={input}
              className="mt-1 block w-full"
              maxLength={4000}
              value={body}
              onChange={(e) => setBody(e.target.value)}
            />
          </label>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy || !selected || !body.trim()}
            onClick={add}
          >
            {t("approvals.addThread")}
          </Button>
        </div>
      )}
      <CommandFeedback
        result={feedback}
        onRetry={() => void action.current?.()}
        onCheck={() => {
          if (feedback?.kind === "pending" && client)
            void client
              .getCommandStatus(feedback.statusUrl)
              .then((result) => {
                setFeedback(result);
                if (result.kind === "recorded") {
                  onRecorded.current?.();
                  void Promise.all([read(), refresh()]);
                }
              })
              .catch(() => setFeedback({ kind: "unknown" }));
          else void Promise.all([read(), refresh()]);
        }}
      />

      {error ? (
        <p role="alert">
          {t("approvals.commentsError")}{" "}
          <Button type="button" variant="outline" size="sm" onClick={() => void read()}>
            {t("approvals.commentsRetry")}
          </Button>
        </p>
      ) : threads === null ? (
        <p role="status">{t("approvals.commentsLoading")}</p>
      ) : (
        <ul className="space-y-4">
          {[...threads]
            .sort((a, b) => Number(a.status === "closed") - Number(b.status === "closed"))
            .map((thread) => {
              const content = (
                <>
                  <p className="font-medium">{display(thread.targetKind, thread.targetId)}</p>
                  <p className="whitespace-pre-wrap break-words">{thread.body}</p>
                  <TimeAgo value={thread.createdAt} />
                  <p>
                    {thread.place.state === "same"
                      ? t("approvals.commentSame")
                      : thread.place.state === "renamed"
                        ? `${display(thread.targetKind, thread.targetId)} → ${display(thread.targetKind, thread.place.targetId ?? thread.targetId)}`
                        : `${t("approvals.commentCheck")}${thread.place.candidates.length ? `: ${thread.place.candidates.map((c) => display(thread.targetKind, c)).join(", ")}` : ""}`}
                  </p>
                </>
              );
              return (
                <li key={thread.id} className="space-y-2 border-t border-border pt-3">
                  {thread.status === "closed" ? (
                    <details>
                      <summary>{display(thread.targetKind, thread.targetId)}</summary>
                      {content}
                      <p>
                        {t("approvals.closeReason")}: {thread.closeReason}
                      </p>
                    </details>
                  ) : (
                    <>
                      {content}
                      {writable &&
                        (closing === thread.id ? (
                          <div className="space-y-2">
                            <label className="block">
                              {t("approvals.closeReason")}{" "}
                              <Textarea
                                className="mt-1 block w-full"
                                maxLength={4000}
                                value={reason}
                                onChange={(e) => setReason(e.target.value)}
                              />
                            </label>
                            <div className="flex flex-wrap gap-2">
                              <Button
                                type="button"
                                variant="outline"
                                size="sm"
                                disabled={busy || !reason.trim()}
                                onClick={() => finish(thread)}
                              >
                                {t("approvals.confirmClose")}
                              </Button>
                              <Button
                                type="button"
                                variant="outline"
                                size="sm"
                                onClick={() => {
                                  setClosing(null);
                                  setReason("");
                                }}
                              >
                                {t("approvals.cancelClose")}
                              </Button>
                            </div>
                          </div>
                        ) : (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => setClosing(thread.id)}
                          >
                            {t("approvals.closeThread")}
                          </Button>
                        ))}
                    </>
                  )}
                </li>
              );
            })}
        </ul>
      )}
    </Section>
  );
}
