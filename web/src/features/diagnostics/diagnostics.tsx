"use client";
import { useCallback, useEffect, useState } from "react";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";

type Result = { text: string; createdAt: string };
type State = "loading" | "ready" | "failed" | "refused" | "offline";

export function Diagnostics() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const [result, setResult] = useState<Result | null>(null);
  const [state, setState] = useState<State>("loading");
  const [copyRefused, setCopyRefused] = useState(false);
  const [online, setOnline] = useState(() => navigator.onLine);

  const load = useCallback(async () => {
    setCopyRefused(false);
    if (!client) {
      setState("loading");
      return;
    }
    if (!navigator.onLine) {
      setState("offline");
      return;
    }
    setState("loading");
    try {
      const value = await client.diagnostics(locale);
      setResult(value);
      setState("ready");
    } catch (error) {
      const code =
        typeof error === "object" && error !== null && "message" in error
          ? String(error.message)
          : String(error);
      setState(code === "owner_only" || code === "owner_required" ? "refused" : "failed");
    }
  }, [client, locale]);

  useEffect(() => {
    const onOnline = () => {
      setOnline(true);
      void load();
    };
    const onOffline = () => setOnline(false);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, [load]);

  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const copy = async () => {
    if (!result) return;
    setCopyRefused(false);
    try {
      await navigator.clipboard.writeText(result.text);
    } catch {
      setCopyRefused(true);
    }
  };

  const save = () => {
    if (!result) return;
    const blob = new Blob([result.text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `yucrew-diagnostics-${result.createdAt.slice(0, 10)}.txt`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const messages = {
    title: vi ? "Báo lỗi" : "Report an error",
    description: vi
      ? "Gói chỉ gồm thông tin vận hành, phần riêng tư đã che. Đọc trước khi lưu."
      : "The package holds operational details only, with private parts masked. Read it before saving.",
    included: vi ? "Gói chẩn đoán" : "Diagnostic package",
    privacy: vi
      ? "Không có gì được tự gửi đi. Bạn tự quyết định gửi cho ai."
      : "Nothing is sent by itself. You decide who gets it.",
    loading: vi ? "Đang tải…" : "Loading…",
    failed: vi ? "Không tải được dữ liệu." : "Could not load data.",
    refused: vi ? "Chỉ chủ sở hữu có thể xem trang này." : "Only the owner can see this page.",
    offline: vi ? "Bạn đang ngoại tuyến." : "You are offline.",
    retry: vi ? "Thử lại" : "Retry",
    created: vi ? "Tạo lúc" : "Created",
    copy: vi ? "Sao chép" : "Copy",
    save: vi ? "Lưu thành tệp" : "Save as file",
    clipboard: vi ? "Trình duyệt đã từ chối quyền sao chép." : "Clipboard access was refused.",
  };

  return (
    <div className="space-y-6">
      <PageHeader title={messages.title} description={messages.description} />
      <section className="space-y-4 rounded-xl border border-border bg-card p-4 sm:p-6">
        <div className="space-y-2 rounded-lg border border-border bg-background p-4">
          <h2 className="font-semibold">{messages.included}</h2>
          <p className="text-sm text-muted-foreground">{messages.privacy}</p>
        </div>
        {state === "loading" && <p role="status">{messages.loading}</p>}
        {state === "offline" && (
          <div role="status" className="space-y-2">
            <p>{messages.offline}</p>
            <Button variant="link" className="underline" onClick={() => void load()}>
              {messages.retry}
            </Button>
          </div>
        )}
        {(state === "failed" || state === "refused") && (
          <div role="alert" className="space-y-2">
            <p>{state === "refused" ? messages.refused : messages.failed}</p>
            {state === "failed" && (
              <Button variant="link" className="underline" onClick={() => void load()}>
                {messages.retry}
              </Button>
            )}
          </div>
        )}
        {state === "ready" && result && (
          <div className="min-w-0 space-y-3">
            <p className="text-sm text-muted-foreground">
              {messages.created}: {new Date(result.createdAt).toLocaleString(vi ? "vi-VN" : "en-US")}
            </p>
            <pre className="max-h-[min(60vh,32rem)] min-w-0 max-w-full overflow-auto whitespace-pre rounded-lg border border-border bg-background p-4 font-mono text-sm leading-relaxed">
              {result.text}
            </pre>
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="secondary" onClick={() => void copy()}>
                {messages.copy}
              </Button>
              <Button onClick={save}>{messages.save}</Button>
            </div>
            {copyRefused && <p role="alert">{messages.clipboard}</p>}
          </div>
        )}
        {!online && state !== "offline" && <p role="status">{messages.offline}</p>}
      </section>
    </div>
  );
}
