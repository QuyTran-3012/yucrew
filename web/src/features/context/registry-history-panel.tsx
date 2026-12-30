import { useCallback, useEffect, useRef, useState } from "react";
import { useWritable } from "@/components/async-state";
import { Button } from "@/components/ui/button";
import type { ActivationResult } from "@/lib/agent-management";
import { useStudio } from "@/lib/studio-provider";
import { activationProblem } from "./activation-messages";
import { RegistryHistory } from "./registry-history";
import { useCommand } from "./use-command";

type Result = { done: boolean; ask?: "edits" | "evaluation"; problem?: string };
type Page = Awaited<ReturnType<NonNullable<ReturnType<typeof useStudio>["client"]>["agentHistory"]>>;
export function RegistryHistoryPanel({
  locale,
  onChanged,
}: {
  locale: "en" | "vi";
  onChanged: () => Promise<{ versionNumber: number | null } | void> | void;
}) {
  const { client } = useStudio();
  const writable = useWritable();
  const [first, setFirst] = useState<Page | null>(null);
  const [items, setItems] = useState<Page["value"]["items"]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [cancelled, setCancelled] = useState(false);
  const [outcome, setOutcome] = useState<Result | null>(null);
  const noticeRef = useRef<HTMLDivElement>(null);
  const { busy, lost, run, resend } = useCommand();
  const read = useCallback(
    async (next?: string) => {
      if (!client) {
        setLoading(false);
        setFailed(true);
        return null;
      }
      setLoading(true);
      try {
        const page = await client.agentHistory(next);
        if (!next) setFirst(page);
        setItems((old) => (next ? [...old, ...page.value.items] : page.value.items));
        setCursor(page.value.nextCursor);
        setFailed(false);
        return page;
      } catch {
        setFailed(true);
        return null;
      } finally {
        setLoading(false);
      }
    },
    [client],
  );
  useEffect(() => {
    void Promise.resolve().then(() => read());
  }, [read]);
  useEffect(() => {
    if (notice) noticeRef.current?.focus();
  }, [notice]);
  const active =
    first?.value.items.reduce<Page["value"]["items"][number] | null>(
      (a, b) => (!a || b.revision > a.revision ? b : a),
      null,
    ) ?? null;
  async function command(fn: (key: string) => Promise<ActivationResult>, installed = false): Promise<Result> {
    setCancelled(false);
    const key = crypto.randomUUID();
    let result: Result = { done: false };
    setNotice(null);
    setOutcome(null);
    await run(
      () => fn(key),
      async (answer) => {
        if (answer.kind === "recorded") {
          await read();
          const current = await onChanged();
          if (current)
            setNotice(
              locale === "en"
                ? `Version ${current.versionNumber ?? "No data"} is in use for new requests.`
                : `Phiên bản ${current.versionNumber ?? "Chưa có số liệu"} được dùng cho request mới.`,
            );
          result = { done: true };
        } else if (answer.kind === "stale") {
          await read();
          result = {
            done: false,
            problem:
              locale === "en"
                ? "The version in use changed. Check the history and try again."
                : "Phiên bản đang dùng đã đổi. Hãy xem lại lịch sử rồi thử lại.",
          };
        } else {
          const code = answer.kind === "refused" || answer.kind === "conflict" ? answer.code : "unknown";
          result = {
            done: false,
            problem: activationProblem(code, locale),
            ...(installed && code === "edited_version_active"
              ? { ask: "edits" as const }
              : installed && code === "evaluation_missing"
                ? { ask: "evaluation" as const }
                : {}),
          };
        }
        setOutcome(result);
      },
    );
    return result;
  }
  return (
    <div className="space-y-3">
      {loading && <p role="status">{locale === "en" ? "Loading…" : "Đang tải…"}</p>}
      {failed && (
        <div role="alert">
          {locale === "en" ? "Could not load the history." : "Không tải được lịch sử."}{" "}
          <Button onClick={() => void read()}>{locale === "en" ? "Try again" : "Thử lại"}</Button>
        </div>
      )}
      {notice && (
        <div role="status" tabIndex={-1} ref={noticeRef}>
          {notice}
        </div>
      )}
      {first && (
        <RegistryHistory
          items={items}
          currentVersion={active?.version ?? null}
          hasMore={cursor !== null}
          disabled={!writable || busy || loading || !first.etag || !active}
          locale={locale}
          moreDisabled={loading}
          onMore={() => {
            if (cursor) void read(cursor);
          }}
          lost={lost && !cancelled}
          onCancel={() => setCancelled(true)}
          onResend={() => void resend()}
          outcome={outcome}
          onRollback={(input) =>
            command((key) =>
              client!.rollbackAgents({ ...input, key, pointerRevision: active!.revision, etag: first.etag! }),
            )
          }
          onUseInstalled={(input) =>
            command(
              (key) =>
                client!.useInstalled({ ...input, key, pointerRevision: active!.revision, etag: first.etag! }),
              true,
            )
          }
        />
      )}
    </div>
  );
}
