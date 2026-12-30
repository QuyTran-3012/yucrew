"use client";
import { useEffect, useState } from "react";
import { useWritable } from "@/components/async-state";
import { StatusBadge } from "@/components/status-badge";
import { formatDuration } from "@/lib/format";
import { useLocale } from "@/lib/i18n/provider";

/** Chấm nhấp nháy: có việc đang chạy. Chỉ để nhìn; chữ bên cạnh phải tự nói trạng thái. */
export function LiveDot({ className = "" }: { className?: string }) {
  return (
    <span aria-hidden="true" data-live className={`relative inline-flex size-2 shrink-0 ${className}`}>
      <span className="absolute inset-0 animate-ping rounded-full bg-current opacity-60" />
      <span className="relative size-2 rounded-full bg-current" />
    </span>
  );
}

/** Thời gian đã chạy, nhảy từng giây; dừng khi mất kết nối vì lúc đó không biết còn chạy hay không. */
export function Elapsed({ since }: { since: string }) {
  const { locale } = useLocale();
  const live = useWritable();
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    if (!live) return;
    const update = () => setNow(Date.now());
    const first = setTimeout(update, 0);
    const timer = setInterval(update, 1000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [live]);
  if (now === null) return null;
  return <span className="tabular-nums">{formatDuration(Math.max(0, now - Date.parse(since)), locale)}</span>;
}

/** Nhãn trạng thái có vòng xoay, chỉ xoay khi dữ liệu trên trang còn mới. */
export function LiveStatusBadge({ code }: { code: string }) {
  return <StatusBadge code={code} live={useWritable()} />;
}
