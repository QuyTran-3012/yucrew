"use client";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { useStudio } from "@/lib/studio-provider";
import type { KnowledgeQuery } from "@/lib/studio-client";
import { Address, Card, More, Pending, short, Status, useList, useMessages, visible, type Go } from "./parts";

export function SourceList({
  title,
  scope,
  query,
  round,
  empty,
  go,
}: {
  title: string;
  scope: string | null;
  query: KnowledgeQuery;
  round: number;
  empty: string;
  go: Go;
}) {
  const { client } = useStudio();
  const { m, fill } = useMessages();
  const key = client ? `${scope}:${round}:${JSON.stringify(query)}` : null;
  const list = useList(key, (cursor) => client!.knowledgeSources(scope, { ...query, cursor }));
  const items = list.pages.flatMap((page) => page.items);
  if (!list.pages.length) return <Pending error={list.error} reload={list.reload} />;
  return (
    <Card title={title}>
      {!items.length ? (
        <p>{empty}</p>
      ) : (
        <Table stacked aria-label={title} className="text-left">
          <thead role="rowgroup">
            <TableRow>
              {[m.name, m.status, m.served].map((head) => (
                <TableHead key={head} className="p-2">
                  {head}
                </TableHead>
              ))}
            </TableRow>
          </thead>
          <tbody role="rowgroup">
            {items.map((item) => (
              <TableRow key={item.sourceId} className="align-top">
                <TableCell className="p-2 [overflow-wrap:anywhere]">
                  <Address
                    go={go}
                    values={{ source: item.sourceId, scope: scope === null ? "shared" : "project" }}
                  >
                    {visible(item.newest.title)}
                  </Address>
                  <span className="block text-muted-foreground">
                    {m[item.kind]} · {item.stacks.length ? item.stacks.join(", ") : m.noStack}
                  </span>
                </TableCell>
                <TableCell label={m.status} className="p-2">
                  <Status value={item.newest.status} />
                </TableCell>
                <TableCell label={m.served} className="p-2">
                  {item.served
                    ? fill(m.servedValue, { number: item.served.number, digest: short(item.served.digest) })
                    : m.nothingServed}
                </TableCell>
              </TableRow>
            ))}
          </tbody>
        </Table>
      )}
      <More list={list} />
    </Card>
  );
}
