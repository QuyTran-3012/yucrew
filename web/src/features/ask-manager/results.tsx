import { useRef, useState } from "react";
import { flushSync } from "react-dom";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import type { AskBlock, AskQuestion } from "@/lib/ask-manager";
import { messages } from "./messages";

type AskResult = NonNullable<AskQuestion["answer"]>["results"][number];
// Khung chat hẹp: bảng quá ba cột chỉ hiện vài số của dòng đầu, bảng đầy đủ nằm trong hộp thoại.
const inlineColumns = 3;
function ResultTable({ title, result, shown }: { title: string; result: AskResult; shown: number[] }) {
  const { locale } = useLocale();
  const m = messages[locale];
  const table = (
    <Table className="text-left [&_td]:px-3 [&_td]:py-2 [&_td]:break-words [&_th]:px-3 [&_th]:py-2">
      <caption className="sr-only">{title}</caption>
      <thead>
        <TableRow>
          {shown.map((i) => (
            <TableHead key={i}>{result.labels[i]}</TableHead>
          ))}
        </TableRow>
      </thead>
      <tbody>
        {result.rows.map((row, i) => (
          <TableRow key={i}>
            {shown.map((j) => (
              <TableCell key={j}>{cellText(row[j], locale)}</TableCell>
            ))}
          </TableRow>
        ))}
      </tbody>
    </Table>
  );
  const more = result.more && <small className="text-muted-foreground">{m.firstRows}</small>;
  if (shown.length <= inlineColumns || !result.rows.length)
    return (
      <div role="region" tabIndex={0} aria-label={title} className="relative min-w-0">
        <p className="font-semibold">{title}</p>
        {table}
        {more}
      </div>
    );
  const first = result.rows[0];
  const facts = shown.filter((i) => first[i] !== null && first[i] !== "").slice(0, 4);
  return (
    <div className="grid min-w-0 gap-2 rounded-md border border-border p-3">
      <p className="font-semibold">{title}</p>
      <dl className="grid gap-1">
        {facts.map((i) => (
          <div key={i} className="flex justify-between gap-3">
            <dt className="text-muted-foreground">{result.labels[i]}</dt>
            <dd className="min-w-0 break-words text-right">{cellText(first[i], locale)}</dd>
          </div>
        ))}
      </dl>
      {result.rows.length > 1 && (
        <small className="text-muted-foreground">
          + {result.rows.length - 1} {m.moreRows}
        </small>
      )}
      <Dialog>
        <DialogTrigger asChild>
          <Button size="sm" variant="outline" className="justify-self-start">
            {m.viewDetails}
          </Button>
        </DialogTrigger>
        <DialogContent
          aria-describedby={undefined}
          className="grid max-h-[85vh] max-w-[min(72rem,calc(100vw-2rem))] grid-rows-[auto_minmax(0,1fr)_auto] gap-4"
        >
          <DialogTitle className="text-lg font-semibold">{title}</DialogTitle>
          <div role="region" tabIndex={0} aria-label={title} className="relative min-w-0 overflow-y-auto">
            {table}
            {more}
          </div>
          <DialogClose asChild>
            <Button variant="outline" className="justify-self-end">
              {m.closeDetails}
            </Button>
          </DialogClose>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export function safeRoute(route: string | null): route is string {
  return !!route && /^\/(?![\/\\])/.test(route) && !/[\u0000-\u001f\\]/.test(route);
}
function screenName(route: string, locale: "en" | "vi") {
  const path = route.split(/[?#]/)[0];
  const names: Record<string, string> = {
    "/manager": "Manager",
    "/fleet": "Fleet",
    "/overview": "Overview",
    "/requests": "Requests",
    "/runs": "Runs",
    "/approvals": "Approvals",
    "/knowledge": "Knowledge",
    "/cost": "Cost",
    "/workspace/repositories": "Repositories",
    "/workspace/manager": "Manager",
    "/workspace": "Manager",
    "/workspace/agents": "Agent Registry",
    "/workspace/fleet": "Fleet",
    "/workspace/runtime": "Accounts & models",
    "/admin/audit": "Audit",
  };
  return names[path] ?? (locale === "en" ? "screen" : "màn hình");
}
function sourceName(s: { requestKey: string | null; title: string | null }) {
  return s.title && s.requestKey && !s.title.includes(s.requestKey)
    ? `${s.requestKey} ${s.title}`
    : (s.title ?? s.requestKey);
}
function cellText(cell: string | number | boolean | null | undefined, locale: "en" | "vi") {
  const m = messages[locale];
  if (cell === null || cell === undefined || cell === "") return m.noData;
  if (typeof cell === "boolean") return cell ? m.yes : m.no;
  if (typeof cell === "number")
    return new Intl.NumberFormat(locale, { maximumFractionDigits: 4 }).format(cell);
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(cell) && Number.isFinite(Date.parse(cell)))
    return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(
      new Date(cell),
    );
  if (cell === "too_few") return m.tooFew;
  return readable(cell) ?? m.noData;
}
// Vài cột (chi phí, chi tiết) là JSON dạng chuỗi: hiện thành chữ, rỗng thì là không có dữ liệu.
function readable(cell: string): string | null {
  if (!/^[{[]/.test(cell)) return cell;
  const plain = (value: unknown): string =>
    Array.isArray(value)
      ? value.map(plain).join(", ")
      : value && typeof value === "object"
        ? Object.entries(value)
            .map(([name, item]) => `${name}: ${plain(item)}`)
            .join(" · ")
        : String(value);
  try {
    return plain(JSON.parse(cell)) || null;
  } catch {
    return cell;
  }
}
function short(text: string) {
  if (text.length <= 1500) return text;
  const part = text.slice(0, 1500);
  const end = part.search(/\s+\S*$/);
  return (end > 0 ? part.slice(0, end) : part) + "…";
}
export function Results({ question, screen }: { question: AskQuestion; screen: string }) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = messages[locale];
  const [expanded, setExpanded] = useState(false);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const keys = useRef<Record<string, string>>({});
  const answer = question.answer;
  if (!answer) return null;
  const long = answer.blocks.length > 12 || answer.blocks.some((b) => "text" in b && b.text.length > 1500);
  const blocks = expanded ? answer.blocks : answer.blocks.slice(0, 12);
  const render = (block: AskBlock, index: number) => {
    if (block.kind === "finding" || block.kind === "maybe")
      return (
        <p key={index} className={block.kind === "maybe" ? "border-l-3 border-input pl-3" : undefined}>
          {block.kind === "maybe" && <strong>{m.maybe}: </strong>}
          {expanded ? block.text : short(block.text)}{" "}
          {block.sources
            .filter((n) => Number.isInteger(n) && n >= 0 && n < answer.sources.length)
            .map((n) => (
              <Button
                variant="link"
                type="button"
                key={n}
                aria-label={`${m.source} ${n + 1} [${n + 1}]`}
                onClick={() => {
                  flushSync(() => setSourcesOpen(true));
                  document.getElementById(`source-${question.id}-${n}`)?.focus();
                }}
                className="text-link text-xs"
              >
                [{n + 1}]
              </Button>
            ))}
        </p>
      );
    if (block.kind === "table") {
      const result = answer.results[block.result];
      if (!result) return null;
      const title = block.title ?? m.table;
      const shown = result.labels.flatMap((name, i) => (name === null ? [] : [i]));
      return <ResultTable key={index} title={title} result={result} shown={shown} />;
    }
    if (block.kind === "open")
      return safeRoute(block.route) ? (
        <p key={index}>
          <Link className="text-link underline" href={block.route}>
            {m.open} {screenName(block.route, locale)}
          </Link>
        </p>
      ) : null;
    if (block.kind !== "draft") return null;
    if (block.reason) return <p key={index}>{block.reason === "secret" ? m.heldSecret : m.heldBack}</p>;
    const id = `${question.id}:${index}`;
    const state = drafts[id];
    const submitDraft = async () => {
      if (!client || busy[id]) return;
      keys.current[id] ??= crypto.randomUUID();
      setBusy((v) => ({ ...v, [id]: true }));
      try {
        const result = await client.useAskDraft({
          questionId: question.id,
          block: index,
          key: keys.current[id],
        });
        setDrafts((v) => ({ ...v, [id]: result.kind }));
      } catch {
        setDrafts((v) => ({ ...v, [id]: "result_unknown" }));
      } finally {
        setBusy((v) => ({ ...v, [id]: false }));
      }
    };
    return (
      <div key={index}>
        <pre className="whitespace-pre-wrap break-words">{expanded ? block.text : short(block.text)}</pre>
        <p>{m.draftNote}</p>
        {state === "recorded" ? (
          <Link
            className="text-link underline"
            href={`/workspace/agents?stage=${encodeURIComponent(screen.replace(/^registry:/, ""))}`}
          >
            {m.draftCreated} · {m.open} Agent Registry
          </Link>
        ) : (
          <Button size="sm" disabled={!!busy[id]} onClick={() => void submitDraft()}>
            {m.draft}
          </Button>
        )}
        {state && state !== "recorded" && (
          <p role="alert">
            {state === "conflict"
              ? m.draftConflict
              : state === "not_found"
                ? m.draftNotFound
                : state === "result_unknown"
                  ? m.draftUnknown
                  : m.draftRefused}
          </p>
        )}
      </div>
    );
  };
  return (
    <div className="grid min-w-0 gap-2 break-words">
      {blocks.map(render)}
      {long && (
        <Button
          variant="link"
          size="sm"
          className="justify-self-start px-0"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? m.less : m.show}
        </Button>
      )}
      {answer.sources.length === 0 && question.state !== "done" ? null : answer.sources.length === 0 ? (
        <p className="text-muted-foreground text-sm">{m.noSource}</p>
      ) : (
        <div className="flex flex-wrap gap-2 text-sm">
          <span>{m.sources}:</span>
          {(sourcesOpen ? answer.sources : answer.sources.slice(0, 4)).map((s, i) => (
            <span key={i} id={`source-${question.id}-${i}`} tabIndex={-1}>
              [{i + 1}]{" "}
              {safeRoute(s.route) ? (
                <Link className="text-link underline" href={s.route}>
                  {sourceName(s)}
                </Link>
              ) : (
                (sourceName(s) ?? m.sourceGone)
              )}
            </span>
          ))}
          {answer.sources.length > 4 && !sourcesOpen && (
            <Button variant="link" size="sm" onClick={() => setSourcesOpen(true)}>
              {answer.sources.length - 4} {m.more}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
