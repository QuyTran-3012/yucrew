"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { useWritable } from "@/components/async-state";
import { formatDateTime } from "@/lib/format";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { RequestView } from "@/lib/studio-client";

export function quotaTime(value: string | null, locale: "en" | "vi") {
  if (value && Date.parse(value) <= Date.now()) return locale === "vi" ? "bất cứ lúc nào" : "any moment now";
  return formatDateTime(value, locale, Intl.DateTimeFormat().resolvedOptions().timeZone);
}
export function QuotaBadge() {
  const { locale } = useLocale();
  return (
    <span className="inline-block whitespace-nowrap rounded-md bg-warning-surface px-2 py-1 text-xs font-medium text-warning">
      {locale === "vi" ? "Chờ quota" : "Waiting for quota"}
    </span>
  );
}
export function QuotaWait({ request }: { request: RequestView }) {
  const { client, projectId, refresh } = useStudio();
  const { locale } = useLocale();
  const writable = useWritable();
  const [owner, setOwner] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  const key = useRef<string | null>(null);
  const sending = useRef(false);
  useEffect(() => {
    let live = true;
    void client?.viewerKind().then(
      (kind) => {
        if (live) setOwner(kind === "owner");
      },
      () => {
        if (live) setOwner(false);
      },
    );
    return () => {
      live = false;
    };
  }, [client]);
  const wait = request.quotaWait;
  if (!wait) return null;
  const vi = locale === "vi";
  async function send() {
    if (!client || !owner || !writable || sending.current) return;
    sending.current = true;
    setBusy(true);
    key.current ??= crypto.randomUUID();
    try {
      const response = await client.tryNow({ projectId, requestId: request.data.request_id }, key.current);
      if (response.kind === "recorded") {
        key.current = null;
        setResult("woken");
      } else if (response.kind === "refused") {
        key.current = null;
        setResult(response.code);
        if (response.code === "not_waiting") await refresh();
      } else {
        setResult(response.kind);
      }
    } catch {
      setResult("unknown");
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }
  return (
    <section className="space-y-2 rounded-xl border border-warning bg-warning-surface p-4" role="status">
      <p className="font-semibold">
        {vi ? "Đang chờ quota. Thử lại lúc" : "Waiting for quota. Next try at"}{" "}
        {quotaTime(wait.nextTryAt, locale)}
      </p>
      <p>
        {wait.cli === "claude" ? "Claude" : "Codex"}:{" "}
        {wait.resetAt
          ? `${vi ? "hồi lúc" : "resets at"} ${formatDateTime(wait.resetAt, locale, Intl.DateTimeFormat().resolvedOptions().timeZone)}`
          : vi
            ? "không báo giờ quota hồi. YuCrew thử lại sau 30 phút, sau đó mỗi giờ một lần."
            : "did not report when quota comes back. YuCrew tries after 30 minutes, then once an hour."}
      </p>
      {request.data.status === "paused" && (
        <p>{vi ? "Quota hồi cũng không tự chạy." : "It will not start by itself when quota comes back."}</p>
      )}
      {result && (
        <p>
          {result === "woken"
            ? vi
              ? "Đang thử lại."
              : "Trying again."
            : result === "probe_running"
              ? vi
                ? "Một request khác đang thử tài khoản này."
                : "Another request is trying this account now."
              : result === "unknown" || result === "pending"
                ? vi
                  ? "Chưa rõ kết quả. Thử lại cùng yêu cầu."
                  : "Result unknown. Retry the same request."
                : result === "not_waiting"
                  ? vi
                    ? "Không còn chờ quota."
                    : "No longer waiting for quota."
                  : vi
                    ? "Không thể thử ngay."
                    : "Could not try now."}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-3">
        {owner && request.data.status !== "paused" && (
          <Button
            variant="outline"
            disabled={!writable || busy || result === "woken"}
            onClick={() => void send()}
          >
            {busy
              ? vi
                ? "Đang gửi…"
                : "Sending…"
              : result === "unknown" || result === "pending"
                ? vi
                  ? "Thử lại"
                  : "Retry"
                : vi
                  ? "Thử ngay"
                  : "Try now"}
          </Button>
        )}
        <Link className="text-link underline" href="/workspace/runtime">
          {vi ? "Mở Tài khoản và model" : "Open Accounts & models"}
        </Link>
      </div>
    </section>
  );
}
