"use client";
import { useSyncExternalStore } from "react";
import { useLocale } from "@/lib/i18n/provider";
import { writeStatus } from "@/lib/api/write-status";
import { Button } from "./ui/button";

const messages = {
  en: {
    retrying: "Connection dropped. Sending again…",
    lost: "The command may not have reached the server. Check the current state before pressing again.",
    reload: "Reload data",
    dismiss: "Dismiss",
  },
  vi: {
    retrying: "Mất kết nối. Đang gửi lại…",
    lost: "Lệnh có thể chưa đến máy chủ. Hãy kiểm tra trạng thái hiện tại trước khi nhấn lại.",
    reload: "Tải lại dữ liệu",
    dismiss: "Đóng",
  },
};
export function WriteNotice({ onReload }: { onReload?: () => void }) {
  const status = useSyncExternalStore(writeStatus.subscribe, writeStatus.getSnapshot, () => null);
  const { locale } = useLocale();
  const m = messages[locale];
  if (!status) return null;
  return (
    <div className="fixed inset-x-3 top-3 z-[60] mx-auto max-w-lg rounded-md border border-border bg-card p-3 shadow-overlay">
      <p role={status === "lost" ? "alert" : "status"}>{m[status]}</p>
      {status === "lost" && (
        <div className="mt-2 flex flex-wrap gap-2">
          <Button onClick={onReload}>{m.reload}</Button>
          <Button variant="outline" onClick={writeStatus.dismiss}>
            {m.dismiss}
          </Button>
        </div>
      )}
    </div>
  );
}
