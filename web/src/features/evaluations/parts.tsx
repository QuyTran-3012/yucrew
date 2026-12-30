"use client";
import {
  CircleCheck,
  CircleDashed,
  CircleX,
  OctagonAlert,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { useLocale } from "@/lib/i18n/provider";
import { formatDateTime } from "@/lib/format";
import { sentence } from "./codes";
import { messages } from "./messages";

export function useMessages() {
  const { locale } = useLocale();
  const m = messages[locale];
  return {
    m,
    locale,
    why: (code: string) => sentence(locale, code),
    fill: (text: string, values: Record<string, string | number>) =>
      Object.entries(values).reduce((out, [key, value]) => out.replace(`{${key}}`, String(value)), text),
    number: (value: number) => new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(value),
    time: (value: string | null) =>
      formatDateTime(value, locale, Intl.DateTimeFormat().resolvedOptions().timeZone),
  };
}

/** Đọc một lần mỗi khi `key` đổi hoặc gọi `reload`; dữ liệu cũ cùng `key` được giữ trong lúc đọc lại. */
export function useLoad<T>(key: string | null, load: () => Promise<T>) {
  const [state, setState] = useState<{ key: string; data: T | null; error: string | null } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (key === null) return;
    let live = true;
    load().then(
      (data) => live && setState({ key, data, error: null }),
      (error) =>
        live &&
        setState((old) => ({
          key,
          data: old?.key === key ? old.data : null,
          error: error instanceof Error ? error.message : "unknown",
        })),
    );
    return () => {
      live = false;
    };
    // `load` đổi ở mỗi lần vẽ; `key` là thứ quyết định đọc lại.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, round]);
  const current = state && state.key === key ? state : null;
  const reload = useCallback(() => setRound((n) => n + 1), []);
  return { data: current?.data ?? null, error: current?.error ?? null, reload };
}

export function Pending({ error, reload }: { error: string | null; reload: () => void }) {
  const { m, why } = useMessages();
  if (!error) return <p role="status">{m.loading}</p>;
  return (
    <div role="alert" className="space-y-2 rounded-xl border border-border bg-card p-4">
      <p>{m.loadError}</p>
      {error !== "response_lost" && <p>{why(error)}</p>}
      <Button variant="outline" onClick={reload}>
        {m.retry}
      </Button>
    </div>
  );
}

type Tone = "success" | "danger" | "warning" | "neutral";
const tones: Record<Tone, string> = {
  success: "bg-success-surface text-success",
  danger: "bg-danger-surface text-danger",
  warning: "bg-warning-surface text-warning",
  neutral: "bg-muted text-muted-foreground",
};
const states = {
  met: ["success", CircleCheck],
  passed: ["success", CircleCheck],
  not_met: ["danger", CircleX],
  failed: ["danger", CircleX],
  blocked: ["danger", OctagonAlert],
  incomplete: ["warning", TriangleAlert],
  not_measured: ["neutral", CircleDashed],
} satisfies Record<string, [Tone, LucideIcon]>;

export function State({ value }: { value: keyof typeof states }) {
  const { m } = useMessages();
  const [tone, Icon] = states[value];
  const label = value === "not_met" ? m.notMet : value === "not_measured" ? m.notMeasured : m[value];
  return (
    <span
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded border border-border px-2 py-1 text-xs ${tones[tone]}`}
    >
      <Icon aria-hidden="true" size={14} />
      {label}
    </span>
  );
}

export function Warning({ children }: { children: React.ReactNode }) {
  return (
    <div
      role="alert"
      className="flex gap-2 rounded-xl border border-border bg-warning-surface p-4 text-warning"
    >
      <TriangleAlert aria-hidden="true" size={18} className="shrink-0" />
      <p>{children}</p>
    </div>
  );
}

export function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section aria-label={title} className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4">
      <h2 className="text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}
