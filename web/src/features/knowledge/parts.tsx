"use client";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useLoad } from "@/features/evaluations/parts";
import { formatDateTime } from "@/lib/format";
import { useLocale } from "@/lib/i18n/provider";
import type { KnowledgeItem } from "@/lib/studio-client";
import { codeSentence } from "./codes";
import { messages } from "./messages";

export { useLoad };
export type Go = (values: Record<string, string>) => void;
export const short = (digest: string) => digest.slice(0, 12);

/** Ký tự điều khiển và ký tự ẩn hiện thành mã, để người duyệt thấy đúng thứ mình duyệt. */
export const visible = (text: string) =>
  text.replace(/(?![\n\t])[\p{Cc}\p{Cf}]/gu, (char) => {
    const code = char.codePointAt(0)!.toString(16).toUpperCase().padStart(4, "0");
    return `⟨U+${code}⟩`;
  });

export function useMessages() {
  const { locale } = useLocale();
  return {
    m: messages[locale],
    locale,
    why: (code: string) => codeSentence(locale, code),
    fill: (text: string, values: Record<string, string | number>) =>
      text.replace(/\{(\w+)\}/g, (all, key: string) => String(values[key] ?? all)),
    time: (value: string) => formatDateTime(value, locale, Intl.DateTimeFormat().resolvedOptions().timeZone),
  };
}

/** Trang đầu đọc theo `key`; các trang sau nối thêm và bị bỏ khi trang đầu được đọc lại. */
export function useList<P extends { nextCursor: string | null }>(
  key: string | null,
  load: (cursor?: string) => Promise<P>,
) {
  const first = useLoad(key, () => load());
  const [extra, setExtra] = useState<{ base: P | null; pages: P[]; failed: boolean }>({
    base: null,
    pages: [],
    failed: false,
  });
  const current = extra.base === first.data;
  const pages = first.data ? [first.data, ...(current ? extra.pages : [])] : [];
  const next = pages.at(-1)?.nextCursor ?? null;
  async function more() {
    const rest = pages.slice(1);
    try {
      const page = await load(next!);
      setExtra({ base: first.data, pages: [...rest, page], failed: false });
    } catch {
      setExtra({ base: first.data, pages: rest, failed: true });
    }
  }
  return { pages, next, more, failed: current && extra.failed, error: first.error, reload: first.reload };
}

export function Pending({ error, reload }: { error: string | null; reload: () => void }) {
  const { m, why } = useMessages();
  if (!error) return <p role="status">{m.loading}</p>;
  return (
    <div role="alert" className="space-y-2 rounded-xl border border-border bg-card p-4">
      <p>{m.loadError}</p>
      <p>{why(error)}</p>
      <Button variant="outline" onClick={reload}>
        {m.retry}
      </Button>
    </div>
  );
}

export function More({ list }: { list: { next: string | null; failed: boolean; more: () => void } }) {
  const { m } = useMessages();
  return (
    <>
      {list.failed && <p role="alert">{m.loadError}</p>}
      {list.next && (
        <Button variant="outline" onClick={() => void list.more()}>
          {m.more}
        </Button>
      )}
    </>
  );
}

export function Status({ value }: { value: KnowledgeItem["newest"]["status"] }) {
  const { m } = useMessages();
  return <Badge>{m[value]}</Badge>;
}

/** Liên kết có địa chỉ thật; bấm thường thì đổi địa chỉ tại chỗ. */
export function Address({
  values,
  go,
  children,
}: {
  values: Record<string, string>;
  go: Go;
  children: React.ReactNode;
}) {
  return (
    <a
      className="text-link underline [overflow-wrap:anywhere]"
      href={`/knowledge?${new URLSearchParams(values)}`}
      onClick={(event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey) return;
        event.preventDefault();
        go(values);
      }}
    >
      {children}
    </a>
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
