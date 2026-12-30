"use client";
import { CopyButton } from "@/components/copy-button";
import { useStudio } from "@/lib/studio-provider";
import { Card, More, Pending, useList, useMessages, visible } from "./parts";

export function Proposals({ projectId }: { projectId: string }) {
  const { client } = useStudio();
  const { m, time } = useMessages();
  const list = useList(client ? `proposals:${projectId}` : null, (cursor) =>
    client!.knowledgeProposals(projectId, cursor),
  );
  const items = list.pages.flatMap((page) => page.items);
  if (!list.pages.length) return <Pending error={list.error} reload={list.reload} />;
  return (
    <Card title={m.proposals}>
      <p>{m.neverApplies}</p>
      {!items.length ? (
        <p>{m.emptyProposals}</p>
      ) : (
        <ul className="divide-y divide-border">
          {items.map((item, index) => (
            <li key={index} className="space-y-2 py-3 [overflow-wrap:anywhere]">
              <p>
                {m.target}: <code>{visible(item.target)}</code>
              </p>
              <p className="text-muted-foreground">
                {m.request}: {item.requestKey} · {time(item.time)}
              </p>
              <div className="flex items-start gap-2">
                <pre className="min-w-0 flex-1 whitespace-pre-wrap rounded bg-sunken p-3 text-sm">
                  {visible(item.change)}
                </pre>
                <CopyButton value={item.change} />
              </div>
            </li>
          ))}
        </ul>
      )}
      <More list={list} />
    </Card>
  );
}
