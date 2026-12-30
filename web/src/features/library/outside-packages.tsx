"use client";
import Link from "next/link";
import { useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { useLoad } from "@/features/evaluations/parts";
import { formatDateTime } from "@/lib/format";
import { useLocale } from "@/lib/i18n/provider";
import { outsideChanged, type OutsidePackage } from "@/lib/library-outside";
import { useStudio } from "@/lib/studio-provider";
import { outsideMessages } from "./outside-messages";

const id = (p: OutsidePackage) => `${p.ecosystem}:${p.name}`;

export function OutsidePackages() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = outsideMessages[locale];
  const list = useLoad(client ? "outside" : null, () => client!.libraryOutside());
  const [aside, setAside] = useState<OutsidePackage | null>(null);
  const [reason, setReason] = useState("");
  const [pending, setPending] = useState(false);
  const [note, setNote] = useState<{ text: string; bad: boolean } | null>(null);
  // Gửi lại sau khi mất trả lời phải dùng đúng khóa cũ, nên khóa gắn với nội dung lệnh.
  const sent = useRef<{ body: string; key: string } | null>(null);
  const lock = useRef(false);

  async function change(p: OutsidePackage, why: string | null) {
    if (!client || lock.current) return;
    lock.current = true;
    setPending(true);
    setNote(null);
    const body = JSON.stringify([id(p), p.revision, why]);
    if (sent.current?.body !== body) sent.current = { body, key: crypto.randomUUID() };
    const input = {
      ecosystem: p.ecosystem,
      name: p.name,
      revision: p.revision,
      etag: p.etag,
      key: sent.current.key,
    };
    try {
      const answer =
        why === null
          ? await client.libraryOutsideBringBack(input)
          : await client.libraryOutsideSetAside({ ...input, reason: why });
      if (answer.kind !== "unavailable") sent.current = null;
      if (answer.kind === "done") {
        setNote({ text: why === null ? m.returned(p.name) : m.saved(p.name), bad: false });
        window.dispatchEvent(new Event(outsideChanged));
      } else setNote({ text: answer.kind === "stale" ? m.stale : m.refused, bad: true });
      if (answer.kind === "done" || answer.kind === "stale") {
        setAside(null);
        list.reload();
      }
    } catch {
      setNote({ text: m.unclear, bad: true });
    } finally {
      lock.current = false;
      setPending(false);
    }
  }

  const view = list.data?.kind === "done" ? list.data.value : null;
  const failed = list.error !== null || (list.data !== null && !view);
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const of = (state: OutsidePackage["state"]) => view?.packages.filter((p) => p.state === state) ?? [];
  const row = (p: OutsidePackage) => (
    <li
      key={id(p)}
      className="flex min-w-0 flex-wrap items-start justify-between gap-3 border-t border-border py-3 first:border-t-0"
    >
      <div className="min-w-0 flex-1 basis-60 space-y-1">
        <p className="flex flex-wrap items-center gap-2">
          <span className="break-all font-mono text-sm font-medium">{p.name}</span>
          <Badge>{p.ecosystem}</Badge>
        </p>
        {p.purpose && <p className="wrap-anywhere">{p.purpose}</p>}
        {p.state === "set_aside" && p.reason && (
          <p className="wrap-anywhere text-muted-foreground">
            {m.reason}: {p.reason}
          </p>
        )}
        <p className="text-muted-foreground">
          {p.projects.map((project) => project.projectName).join(" · ")}
          {p.firstAt && ` · ${m.since} ${formatDateTime(p.firstAt, locale, zone)}`}
        </p>
        {p.uses.length > 0 && (
          <p className="text-muted-foreground">
            {m.usedBy}{" "}
            {p.uses.slice(0, 5).map((use, i) => (
              <span key={use.requestId}>
                {i > 0 && ", "}
                <Link
                  className="text-foreground underline"
                  href={`/requests/${encodeURIComponent(use.requestKey)}`}
                >
                  {use.requestKey}
                </Link>
              </span>
            ))}
            {p.usesTotal > Math.min(5, p.uses.length) &&
              ` ${m.more(p.usesTotal - Math.min(5, p.uses.length))}`}
          </p>
        )}
      </div>
      {view?.canChange && p.state !== "existing" && (
        <Button
          size="sm"
          variant="outline"
          disabled={pending}
          aria-label={`${p.state === "open" ? m.setAside : m.bringBack}: ${p.name}`}
          onClick={() => {
            if (p.state === "set_aside") return void change(p, null);
            setReason("");
            setNote(null);
            setAside(p);
          }}
        >
          {p.state === "open" ? m.setAside : m.bringBack}
        </Button>
      )}
    </li>
  );
  const message = note && (
    <p role={note.bad ? "alert" : "status"} className={note.bad ? "text-danger" : "text-success"}>
      {note.text}
    </p>
  );
  return (
    <section aria-label={m.title} className="space-y-3 rounded-xl border border-border bg-card p-4">
      <div>
        <h2 className="font-semibold">{m.title}</h2>
        <p className="text-muted-foreground">{m.intro}</p>
      </div>
      {!aside && message}
      {failed && (
        <div role="alert" className="space-y-2">
          <p>{m.error}</p>
          <Button variant="outline" size="sm" onClick={list.reload}>
            {m.retry}
          </Button>
        </div>
      )}
      {!view && !failed && <p role="status">{m.loading}</p>}
      {view && (of("open").length ? <ul>{of("open").map(row)}</ul> : <p>{m.empty}</p>)}
      {of("set_aside").length > 0 && (
        <details>
          <summary className="cursor-pointer font-medium">{m.aside(of("set_aside").length)}</summary>
          <ul className="mt-2">{of("set_aside").map(row)}</ul>
        </details>
      )}
      {of("existing").length > 0 && (
        <details>
          <summary className="cursor-pointer font-medium">{m.existing(of("existing").length)}</summary>
          <p className="mt-2 text-muted-foreground">{m.existingHint}</p>
          <ul>{of("existing").map(row)}</ul>
        </details>
      )}
      {aside && (
        <Dialog open onOpenChange={(open) => !open && !pending && setAside(null)}>
          <DialogContent className="max-h-[90dvh] w-[calc(100vw-2rem)] space-y-3 overflow-y-auto sm:w-full">
            <DialogTitle className="break-all text-lg font-semibold">
              {m.setAsideTitle(aside.name)}
            </DialogTitle>
            <DialogDescription className="text-sm text-muted-foreground">{m.setAsideText}</DialogDescription>
            <div className="space-y-2">
              <label htmlFor="outside-reason" className="text-sm font-medium">
                {m.reason}
              </label>
              <Textarea
                id="outside-reason"
                className="w-full"
                rows={3}
                maxLength={300}
                value={reason}
                disabled={pending}
                aria-describedby="outside-reason-hint"
                onChange={(event) => setReason(event.target.value)}
              />
              <p id="outside-reason-hint" className="text-xs text-muted-foreground">
                {m.reasonHint}
              </p>
            </div>
            {message}
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" disabled={pending} onClick={() => setAside(null)}>
                {m.cancel}
              </Button>
              <Button disabled={pending || !reason.trim()} onClick={() => void change(aside, reason.trim())}>
                {pending ? m.sending : m.setAside}
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      )}
    </section>
  );
}
