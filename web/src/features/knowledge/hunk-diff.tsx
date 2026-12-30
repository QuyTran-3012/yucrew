"use client";
import { DiffViewer } from "@/features/approvals/diff-viewer";
import type { KnowledgeVersion } from "@/lib/studio-client";
import { useMessages, visible } from "./parts";

const marks = { same: " ", added: "+", removed: "-" };

/** Đổi hunk của API về dạng unified diff để dùng lại `DiffViewer`. */
export function HunkDiff({
  title,
  label,
  hunks,
}: {
  title: string;
  label: string;
  hunks: NonNullable<KnowledgeVersion["parentDiff"]>;
}) {
  const { m } = useMessages();
  const text = hunks
    .flatMap((hunk) => [
      `@@ -${hunk.oldStart} +${hunk.newStart} @@`,
      ...hunk.lines.map((line) => marks[line.kind] + visible(line.text)),
    ])
    .join("\n");
  return (
    <section aria-label={title} className="min-w-0 space-y-2">
      <h2 className="text-base font-semibold">{title}</h2>
      {hunks.length ? <DiffViewer text={text} name={label} /> : <p>{m.same}</p>}
    </section>
  );
}
