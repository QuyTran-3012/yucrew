"use client";
import Link from "next/link";
import type { StudioSnapshot } from "@/lib/studio-client";
import { useMessages } from "./parts";

/** Việc tri thức chờ chủ dự án; tách khỏi các cửa duyệt. */
export function KnowledgeWaiting({ waiting }: { waiting: StudioSnapshot["knowledgeWaiting"] }) {
  const { m, fill } = useMessages();
  if (!waiting || waiting.pending + waiting.approved === 0) return null;
  return (
    <section className="min-w-0 rounded-[14px] border border-border bg-card p-5">
      <h2 className="mb-2 text-base font-semibold">{m.overviewTitle}</h2>
      <p className="text-sm">{fill(m.overviewCounts, waiting)}</p>
      <Link className="text-sm text-link underline" href="/knowledge">
        {m.overviewOpen}
      </Link>
    </section>
  );
}
