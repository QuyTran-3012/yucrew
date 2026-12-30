"use client";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { useStudio } from "@/lib/studio-provider";
import type { EvaluationVersion, SubjectView } from "@/lib/studio-client";
import { Compare } from "./compare";
import { Card, useMessages } from "./parts";

const parts = ["configuration", "prompts", "skills", "compiler", "extractor", "models"] as const;
export const short = (version: string) => version.slice(0, 12);

export function VersionsTab({ data, stale }: { data: EvaluationVersion; stale: boolean }) {
  const { client } = useStudio();
  const { m, fill, time } = useMessages();
  const [older, setOlder] = useState<{ etag: string; pages: EvaluationVersion[] }>({ etag: "", pages: [] });
  const [failed, setFailed] = useState(false);

  const { active, installed } = data;
  const pages = older.etag === data.etag ? older.pages : [];
  const history = [data, ...pages].flatMap((page) => page.history);
  const cursor = (pages.at(-1) ?? data).nextCursor;
  const known = [active, installed, ...data.known, ...history.map((item) => item.subject)]
    .filter((item): item is SubjectView => item !== null)
    .filter((item, index, all) => all.findIndex((other) => other.version === item.version) === index);
  async function more() {
    setFailed(false);
    try {
      const next = await client!.evaluationVersion(cursor!);
      setOlder({ etag: data.etag, pages: [...pages, next] });
    } catch {
      setFailed(true);
    }
  }
  const value = (subject: SubjectView, part: (typeof parts)[number]) =>
    part === "models"
      ? subject.models.map((x) => `${x.cli} ${x.tier}: ${x.model ?? m.defaultModel}`).join("; ")
      : subject[part].slice(0, 12);
  return (
    <div className="space-y-4">
      <p>
        {m.registryNotice}{" "}
        <Link className="underline" href="/workspace/agents">
          {m.registryLink}
        </Link>
        .
      </p>
      {stale && <p role="alert">{m.loadError}</p>}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title={m.inUse}>
          {active ? (
            <code className="[overflow-wrap:anywhere]">{short(active.version)}</code>
          ) : (
            <p>{m.noneActive}</p>
          )}
        </Card>
        <Card title={m.installed}>
          {installed ? (
            <>
              <code className="[overflow-wrap:anywhere]">{short(installed.version)}</code>
            </>
          ) : (
            <p>{m.noInstalled}</p>
          )}
        </Card>
      </div>
      {active && installed && (
        <Card title={m.differences}>
          {active.version === installed.version ? (
            <p>{m.same}</p>
          ) : (
            <Table stacked aria-label={m.differences} className="text-left [overflow-wrap:anywhere]">
              <thead role="rowgroup">
                <TableRow>
                  {[m.part, m.inUse, m.installed].map((title) => (
                    <TableHead key={title} className="p-2">
                      {title}
                    </TableHead>
                  ))}
                </TableRow>
              </thead>
              <tbody role="rowgroup">
                {parts.map((part) => (
                  <TableRow key={part} className="align-top">
                    <TableCell className="p-2">
                      {m[part]}
                      <div className="text-muted-foreground">
                        {JSON.stringify(active[part]) === JSON.stringify(installed[part])
                          ? m.unchanged
                          : m.differs}
                      </div>
                    </TableCell>
                    <TableCell label={m.inUse} className="p-2">
                      {value(active, part)}
                    </TableCell>
                    <TableCell label={m.installed} className="p-2">
                      {value(installed, part)}
                    </TableCell>
                  </TableRow>
                ))}
              </tbody>
            </Table>
          )}
        </Card>
      )}
      <Compare versions={known} />
      <Card title={m.history}>
        {history.length === 0 ? (
          <p>{m.noChanges}</p>
        ) : (
          <ol className="divide-y divide-border">
            {history.map((item) => (
              <li key={item.revision} className="space-y-1 py-3">
                <p className="flex flex-wrap items-center gap-3">
                  <span className="font-medium">{fill(m.revision, { revision: item.revision })}</span>
                  <span>{item.action === "activate" ? m.activated : m.rolledBack}</span>
                  <code>{short(item.subject.version)}</code>
                </p>
                <p className="[overflow-wrap:anywhere]">{item.reason}</p>
                <p className="text-muted-foreground">
                  {fill(m.by, { name: item.actorName })} · {time(item.time)} ·{" "}
                  {fill(m.receipts, { receipts: item.receiptIds.length, runs: item.runIds.length })}
                </p>
              </li>
            ))}
          </ol>
        )}
        {failed && <p role="alert">{m.loadError}</p>}
        {cursor && (
          <Button variant="outline" onClick={() => void more()}>
            {m.more}
          </Button>
        )}
      </Card>
    </div>
  );
}
