"use client";
import { createContext, useContext, useEffect, useState } from "react";
import { useLocale, useT } from "@/lib/i18n/provider";
import { formatDateTime } from "@/lib/format";
import { Button } from "./ui/button";
const WritableContext = createContext(true);
export function useWritable() {
  return useContext(WritableContext);
}
/** Locks write controls that sit outside AsyncState, such as actions in a page header. */
export function WritableScope({ writable, children }: { writable: boolean; children: React.ReactNode }) {
  return <WritableContext.Provider value={writable}>{children}</WritableContext.Provider>;
}
export function AsyncState({
  status,
  onRetry,
  lastSyncedAt = null,
  traceId,
  children,
}: {
  status: "loading" | "empty" | "error" | "offline" | "stale" | "ready";
  onRetry?: () => void;
  lastSyncedAt?: string | null;
  traceId?: string;
  children?: React.ReactNode;
}) {
  const [show, setShow] = useState(false);
  const t = useT();
  const { locale } = useLocale();
  useEffect(() => {
    if (status !== "loading") return;
    const timer = setTimeout(() => setShow(true), 300);
    return () => {
      clearTimeout(timer);
      setShow(false);
    };
  }, [status]);
  const writable = status === "ready" || status === "empty";
  const shown = status === "ready" || status === "offline" || status === "stale";
  // Nội dung luôn nằm ở một vị trí trong cây: mất kết nối một nhịp không được gỡ trang ra dựng lại,
  // vì như vậy trang nhảy khi đang cuộn và ô đang nhập bị xóa.
  return (
    <WritableContext.Provider value={writable}>
      {status === "loading" && show && (
        <div role="status" aria-label={t("loading")} className="min-h-24 animate-pulse rounded bg-muted" />
      )}
      {status !== "loading" && status !== "ready" && (
        <div
          role="status"
          className="mb-6 rounded-xl border border-border bg-card py-4 pl-4 text-sm pr-shell-controls"
        >
          <p>{t(status === "empty" ? "empty" : status)}</p>
          {(status === "offline" || status === "stale") && (
            <p>
              {t("lastSynced", {
                time: formatDateTime(lastSyncedAt, locale, Intl.DateTimeFormat().resolvedOptions().timeZone),
              })}
            </p>
          )}
          {status === "error" && traceId && <p>{t("trace", { trace: traceId })}</p>}
          {onRetry && (status === "error" || status === "empty" || status === "stale") && (
            <Button variant="link" onClick={onRetry}>
              {t("retry")}
            </Button>
          )}
        </div>
      )}
      {shown && children}
    </WritableContext.Provider>
  );
}
