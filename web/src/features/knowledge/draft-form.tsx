"use client";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import type { KnowledgeSeen, KnowledgeVersion } from "@/lib/studio-client";
import type { Send } from "./command-dialog";
import { Card, short, useMessages, visible } from "./parts";

const internal = (tag: string) => tag.startsWith("aegis:");
export const shownTags = (tags: string[]) => tags.filter((tag) => !internal(tag));
type Outcome = { kind: "stale" | "unknown" | "processing" | "empty" } | { kind: "refused"; code: string };

/** Chữ đã gõ nằm trong form, nên lỗi và trả lời "đã cũ" không xóa nó. */
export function DraftForm({
  base,
  number,
  seen,
  command,
  reload,
  done,
  cancel,
}: {
  base: KnowledgeVersion;
  number: number;
  seen: Omit<KnowledgeSeen, "idempotencyKey">;
  command: Send;
  reload: () => void;
  done: (versionId: string) => void;
  cancel: () => void;
}) {
  const { m, why, fill } = useMessages();
  const [title, setTitle] = useState(base.title);
  const [tags, setTags] = useState(shownTags(base.tags).join(", "));
  const [body, setBody] = useState(base.body);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [pending, setPending] = useState(false);
  const lock = useRef(false);
  const unknown = outcome?.kind === "unknown" || outcome?.kind === "processing";

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (lock.current) return;
    if (!title.trim() || !body.trim()) {
      setOutcome({ kind: "empty" });
      return;
    }
    lock.current = true;
    setPending(true);
    try {
      const typed = tags
        .split(",")
        .map((tag) => tag.trim())
        .filter((tag) => tag && !internal(tag));
      const result = await command({
        ...seen,
        action: "draft",
        title,
        // Thẻ nội bộ (vd. đề nghị dùng chung) đi theo bản mới.
        tags: [...base.tags.filter(internal), ...typed],
        body,
      });
      if (result.kind === "recorded") {
        reload();
        done(String(result.value.versionId));
        return;
      }
      if (result.kind === "pending") setOutcome({ kind: "processing" });
      else {
        setOutcome(result);
        reload();
      }
    } catch {
      setOutcome({ kind: "unknown" });
    } finally {
      lock.current = false;
      setPending(false);
    }
  }
  const heading = fill(m.draftHeading, { title: visible(base.title), number, digest: short(seen.digest) });
  return (
    <Card title={heading}>
      <form className="space-y-3" onSubmit={(event) => void save(event)}>
        <label className="flex flex-col gap-1">
          {m.titleField}
          <Input
            value={title}
            maxLength={200}
            readOnly={unknown}
            onChange={(event) => setTitle(event.target.value)}
          />
        </label>
        <label className="flex flex-col gap-1">
          {m.tagsField}
          <Input value={tags} readOnly={unknown} onChange={(event) => setTags(event.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          {m.textField}
          <Textarea
            value={body}
            rows={10}
            maxLength={100000}
            readOnly={unknown}
            onChange={(event) => setBody(event.target.value)}
          />
        </label>
        {outcome && (
          <p role="alert">
            {outcome.kind === "refused"
              ? why(outcome.code)
              : outcome.kind === "empty"
                ? m.draftRequired
                : m[outcome.kind]}
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={pending}>
            {pending ? m.sending : unknown ? m.retrySame : m.saveDraft}
          </Button>
          <Button type="button" variant="outline" onClick={cancel}>
            {m.cancel}
          </Button>
        </div>
      </form>
    </Card>
  );
}
