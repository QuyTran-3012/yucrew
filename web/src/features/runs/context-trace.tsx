"use client";
import Link from "next/link";
import { SkillsDropped } from "@/features/system-design/skills-dropped";
import { LibraryTrace } from "./library-trace";
import { visible } from "@/features/knowledge/parts";
import { useEffect, useState, type ReactNode } from "react";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { ContextAttempt } from "@/lib/studio-client";
import { blockedText, selectionReason, partNames, traceText } from "@/features/context/messages";

function List({ children, more }: { children: ReactNode[]; more: string }) {
  return (
    <>
      <ul className="list-inside list-disc">{children.slice(0, 5)}</ul>
      {children.length > 5 && (
        <details>
          <summary className="cursor-pointer">
            {more} ({children.length - 5})
          </summary>
          <ul className="list-inside list-disc">{children.slice(5)}</ul>
        </details>
      )}
    </>
  );
}
function kilobytes(bytes: number, locale: string) {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 1, minimumFractionDigits: 1 }).format(
    bytes / 1024,
  );
}
export function ContextTrace({
  runId,
  number,
  revision,
  status,
}: {
  runId: string;
  number: number;
  revision?: number;
  status?: string;
}) {
  const { client, projectId } = useStudio();
  const { locale } = useLocale();
  const text = traceText[locale];
  const [items, setItems] = useState<ContextAttempt[]>([]);
  const [kinds, setKinds] = useState<Record<string, string>>({});
  const [names, setNames] = useState<Record<string, string>>({});
  const item = items.find((a) => a.number === number) ?? null;
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  useEffect(() => {
    if (!client) return;
    let live = true;
    void client.context(projectId, runId).then(
      (trace) => {
        if (live) {
          setItems(trace.attempts);
          setState("ready");
        }
      },
      () => {
        if (live) setState("error");
      },
    );
    return () => {
      live = false;
    };
  }, [client, projectId, runId, revision, status]);
  useEffect(() => {
    if (!client || !item) return;
    let live = true;
    let pages = 0;
    const load = async (scope: string | null, shared: boolean) => {
      const needed = new Set(
        item.knowledge.filter((entry) => entry.shared === shared).map((entry) => entry.sourceId),
      );
      let cursor: string | undefined;
      while (needed.size && pages < 3) {
        pages++;
        const page = await client.knowledgeSources(scope, { limit: 200, cursor });
        if (!live) return;
        setNames((current) => ({
          ...current,
          ...Object.fromEntries(
            page.items
              .filter((entry) => needed.has(entry.sourceId))
              .map((entry) => [`${projectId}:${shared}:${entry.sourceId}`, visible(entry.newest.title)]),
          ),
        }));
        setKinds((current) => ({
          ...current,
          ...Object.fromEntries(
            page.items
              .filter((entry) => needed.has(entry.sourceId))
              .map((entry) => [`${projectId}:${shared}:${entry.sourceId}`, entry.kind]),
          ),
        }));
        page.items.forEach((entry) => needed.delete(entry.sourceId));
        cursor = needed.size ? (page.nextCursor ?? undefined) : undefined;
        if (!cursor) break;
      }
    };
    void Promise.all([load(projectId, false), load(null, true)]).catch(() => {});
    return () => {
      live = false;
    };
  }, [client, item, projectId]);
  const noData = text.noData;
  const more = text.more;
  const permission = (value: string | null) =>
    value && value in text.permission ? text.permission[value as keyof typeof text.permission] : noData;
  const list = (values: ReactNode[]) => (values.length ? <List more={more}>{values}</List> : null);
  return (
    <section className="min-w-0 space-y-3 wrap-anywhere">
      {state === "loading" ? (
        <p>{text.loading}</p>
      ) : state === "error" ? (
        <p role="alert">{text.error}</p>
      ) : !item ? (
        <p>{noData}</p>
      ) : (
        <>
          {item.reason && (
            <p role="status">
              {blockedText(item.reason, locale).replace(/\.$/, "")}
              {item.blockedItems.some((v) => v.includes("/") || /\.[\w-]+(?::\d+)?$/.test(v)) &&
                `${text.fix}${item.blockedItems.filter((v) => v.includes("/") || /\.[\w-]+(?::\d+)?$/.test(v)).join(", ")}`}
              .
            </p>
          )}
          <div className="@container min-w-0">
            <div className="grid min-w-0 gap-4 @min-[40rem]:grid-cols-2">
              <LibraryTrace attempt={item} />
              <section className="min-w-0 space-y-2">
                <h4 className="font-semibold">
                  {locale === "vi" ? "Đã dùng từ Kiến thức" : "Used from Knowledge"}
                </h4>
                <p>
                  {locale === "vi"
                    ? "Bài học, tài liệu và quyết định của project."
                    : "This project’s lessons, documents and decisions."}
                </p>
                {item.knowledge.length === 0 && <p>{noData}</p>}
                {list(
                  item.knowledge.map((passage) => (
                    <li key={passage.sourceId}>
                      <Link
                        className="text-link underline"
                        href={`/knowledge?${new URLSearchParams({
                          source: passage.sourceId,
                          scope: passage.shared ? "shared" : "project",
                          project: projectId,
                        })}`}
                      >
                        {names[`${projectId}:${passage.shared}:${passage.sourceId}`] ??
                          `${locale === "vi" ? "Tài liệu" : "Document"} ${passage.sourceId.slice(0, 8)}`}
                      </Link>{" "}
                      ·{" "}
                      {kinds[`${projectId}:${passage.shared}:${passage.sourceId}`] ??
                        (passage.shared
                          ? locale === "vi"
                            ? "Chia sẻ"
                            : "Shared"
                          : locale === "vi"
                            ? "Project"
                            : "Project")}{" "}
                      · {text.version} {passage.version} · <code>{passage.digest.slice(0, 12)}</code> ·{" "}
                      {passage.skipped === null
                        ? text.used
                        : `${text.leftOut}: ${
                            Object.hasOwn(text.passage, passage.skipped)
                              ? text.passage[passage.skipped as keyof typeof text.passage]
                              : passage.skipped
                          }`}
                    </li>
                  )),
                )}
              </section>
            </div>
          </div>
          <details open={item.status === "blocked"}>
            <summary className="cursor-pointer font-semibold">
              {text.context} · {item.estimatedTokens ?? noData} {text.estimate} ·{" "}
              {item.inputTokens === null
                ? text.noActual
                : `${item.inputTokens} ${text.input} / ${item.outputTokens ?? noData} ${text.output}`}
            </summary>
            {item.parts.length > 0 && <h4 className="font-semibold">{text.parts}</h4>}
            {list(
              item.parts.map((part, i) => (
                <li key={i}>
                  {
                    (partNames[part.kind] ?? [
                      part.kind.replaceAll("_", " "),
                      part.kind.replaceAll("_", " "),
                    ])[locale === "vi" ? 1 : 0]
                  }
                  : {part.tokens} (
                  {item.estimatedTokens
                    ? `${Math.round((100 * part.tokens) / item.estimatedTokens)}%`
                    : noData}
                  )
                  <div className="h-1 rounded bg-muted">
                    <div
                      className="h-1 rounded bg-primary"
                      style={{
                        width: `${item.estimatedTokens ? Math.min(100, (100 * part.tokens) / item.estimatedTokens) : 0}%`,
                      }}
                    />
                  </div>
                </li>
              )),
            )}
            {item.rules.length > 0 && <h4 className="font-semibold">{text.rules}</h4>}
            {list(
              item.rules.map((rule, i) => (
                <li key={i}>
                  {rule.path}:{rule.start}–{rule.end} · {selectionReason(rule.reason, locale)}
                </li>
              )),
            )}
            {item.skills.length > 0 && <h4 className="font-semibold">{text.skills}</h4>}
            {list(
              item.skills.map((skill, i) => (
                <li key={i}>
                  {skill.id} · {selectionReason(skill.reason, locale)}
                </li>
              )),
            )}
            <SkillsDropped
              locale={locale}
              skills={item.skipped
                .filter((skill) => skill.kind === "skill")
                .map((skill) => ({ ...skill, stage: runId }))}
            />
            {item.skipped.length + item.dropped.length + item.missingSkills.length > 0 && (
              <h4 className="font-semibold">{text.omitted}</h4>
            )}
            {list([
              ...item.skipped.map((skip, i) => (
                <li key={`s${i}`}>
                  {skip.id} · {selectionReason(skip.reason, locale)}
                </li>
              )),
              ...item.dropped.map((drop, i) => (
                <li key={`d${i}`}>
                  {drop} · {text.dropped}
                </li>
              )),
              ...item.missingSkills.map((skill, i) => (
                <li key={`m${i}`}>
                  {skill} · {text.missing}
                </li>
              )),
            ])}
            <h4 className="font-semibold">{text.permissions}</h4>
            <p>
              {text.write}: {permission(item.write)}; {text.network}: {permission(item.network)};{" "}
              {text.commands}: {permission(item.commands)}
            </p>
            {item.outputs.length > 0 && <h4 className="font-semibold">{text.raw}</h4>}
            {list(
              item.outputs.map((output, i) => (
                <li key={output.sha256}>
                  <a
                    className="text-link underline"
                    href={client?.outputUrl(projectId, runId, number, output.sha256)}
                    download
                  >
                    {text.download} {i + 1} ({kilobytes(output.size, locale)} KB)
                  </a>
                </li>
              )),
            )}
          </details>
        </>
      )}
    </section>
  );
}
