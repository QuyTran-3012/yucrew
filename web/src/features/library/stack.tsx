"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { notFound } from "next/navigation";
import type { components } from "@/generated/api";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { useStudio } from "@/lib/studio-provider";
import { useLoad } from "@/features/evaluations/parts";
import { useDisplayRelease } from "./use-display-release";
import { useLocale } from "@/lib/i18n/provider";
import { useParsedEntries } from "./parsed-entries";
import { Content } from "./detail";
import { messages, stackName } from "./messages";

type Kind = components["schemas"]["ItemView"]["kind"];
type Tab = "overview" | "rules" | "samples" | "checks";
export const kinds: Record<Kind, Tab> = {
  rule: "rules",
  review: "rules",
  syntax: "rules",
  structure: "overview",
  file_template: "samples",
  test_template: "samples",
  check: "checks",
  case: "checks",
};
const tabs: Tab[] = ["overview", "rules", "samples", "checks"];
export function LibraryStack({ stack }: { stack: string }) {
  const { locale } = useLocale();
  const m = messages[locale];
  const [tab, setTab] = useState<Tab>("overview");
  useEffect(() => {
    const read = () => {
      const value = new URLSearchParams(window.location.search).get("tab") as Tab;
      setTab(tabs.includes(value) ? value : "overview");
    };
    read();
    window.addEventListener("popstate", read);
    return () => window.removeEventListener("popstate", read);
  }, []);
  const { client } = useStudio();
  const usage = useLoad(client ? "library-usage" : null, async () => {
    const result = await client!.libraryUsage();
    if (result.kind !== "done") throw Error("load");
    return result.value;
  });
  const projects = usage.data?.items.find((item) => item.stackId === stack)?.projects ?? [];
  const display = useDisplayRelease();
  const detail = display.detail;
  const parsed = useParsedEntries(detail?.items);
  const entries = useMemo(
    () =>
      (detail?.items ?? [])
        .filter((item) => (item.stack ?? "foundation") === stack)
        .map((item) => ({
          item,
          title: item.state === "revoked_rights" ? m.rights : (parsed.get(item.id)?.title ?? item.id),
          parts: parsed.get(item.id)?.parts ?? [],
        })),
    [detail, stack, m, parsed],
  );
  useEffect(() => {
    if (!detail || !window.location.hash) return;
    const id = decodeURIComponent(window.location.hash.slice(1));
    document.getElementById(id)?.scrollIntoView?.();
  }, [detail, tab]);
  if (display.denied) notFound();
  if (
    detail &&
    (stack === "foundation"
      ? !detail.items.some((item) => item.stack === null)
      : !detail.stacks.some((s) => s.id === stack))
  )
    notFound();
  const labels = { overview: m.overview, rules: m.tabRules, samples: m.samples, checks: m.checksCases };
  const supports = detail?.stacks.find((s) => s.id === stack)?.supports;
  return (
    <div className="min-w-0 space-y-6">
      <Link className="underline" href="/library">
        {m.title}
      </Link>
      <div className="min-w-0 [&_h1]:wrap-anywhere">
        <PageHeader title={stack === "foundation" ? m.sharedRules : stackName(stack)} />
      </div>
      {detail && !display.inUse && (
        <p>
          <span>{m.notInUse}</span>{" "}
          <Link className="underline" href="/workspace/agents">
            {m.agentRegistry}
          </Link>
          .
        </p>
      )}
      {!detail ? (
        display.failed ? (
          <div role="alert" className="space-y-2">
            <p>{m.error}</p>
            <Button variant="outline" onClick={display.reload}>
              {m.retry}
            </Button>
          </div>
        ) : (
          <p role="status">{display.empty ? m.empty : m.loading}</p>
        )
      ) : (
        <Tabs
          value={tab}
          onValueChange={(value) => {
            const next = value as Tab;
            setTab(next);
            const url = new URL(window.location.href);
            url.searchParams.set("tab", next);
            window.history.pushState(null, "", url);
          }}
        >
          <TabsList aria-label={m.title} className="flex flex-wrap gap-1">
            {tabs.map((t) => (
              <TabsTrigger
                key={t}
                value={t}
                className="h-auto min-h-[var(--control-height)] whitespace-normal text-left"
              >
                {labels[t]}
              </TabsTrigger>
            ))}
          </TabsList>
          {tabs
            .filter((value) => value !== tab)
            .map((value) => (
              <TabsContent key={value} value={value} />
            ))}
          <TabsContent value={tab} className="space-y-4 pt-4">
            {tab === "overview" && (
              <div className="space-y-2 rounded-xl border border-border bg-card p-4">
                <p>{m.stackPurpose}</p>
                {usage.error ? (
                  <p role="status">{m.usageError}</p>
                ) : (
                  usage.data &&
                  (projects.length ? (
                    <div>
                      <p>{m.usedBy}:</p>
                      <ul>
                        {projects.map((project) => (
                          <li className="wrap-anywhere" key={project.projectId}>
                            <Link
                              className="underline"
                              href={`/workspace/repositories?project=${encodeURIComponent(project.projectId)}`}
                            >
                              {project.name}
                            </Link>{" "}
                            · {project.paths.join(", ")}
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : (
                    <p>{m.noUsage}</p>
                  ))
                )}
                <p>
                  {m.versions}:{" "}
                  {supports
                    ? Object.entries(supports)
                        .map(([name, version]) => `${stackName(name)} ${version}`)
                        .join(" · ")
                    : m.noData}{" "}
                </p>
                <p>
                  {m.tabRules}: {entries.filter(({ item }) => item.kind === "rule").length}
                </p>
                <p>
                  {m.samples}: {entries.filter(({ item }) => kinds[item.kind] === "samples").length}
                </p>
                <p>
                  {m.checksCases}: {entries.filter(({ item }) => kinds[item.kind] === "checks").length}
                </p>
              </div>
            )}
            {entries
              .filter(({ item }) => kinds[item.kind] === tab)
              .map(({ item, title, parts }) => (
                <article
                  id={item.id}
                  key={item.id}
                  className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4"
                >
                  <h2 className="font-semibold break-words">{title}</h2>
                  <p>{m[item.state]}</p>
                  {item.state !== "revoked_rights" && (
                    <>
                      <Content parts={parts} m={m} />
                      <details>
                        <summary className="cursor-pointer">{m.details}</summary>
                        <p className="break-all">
                          {m.digest}: {item.digest}
                        </p>
                        <p className="break-all">
                          {m.receipt}: {item.receiptDigest ?? m.noData}
                        </p>
                        {item.sources?.map((source, i) => (
                          <p className="break-all" key={i}>
                            {source.repository} · {source.path} · {source.license} · {source.digest}
                          </p>
                        ))}
                      </details>
                    </>
                  )}
                </article>
              ))}
          </TabsContent>
        </Tabs>
      )}
    </div>
  );
}
