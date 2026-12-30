"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useStudio } from "@/lib/studio-provider";
import { CommandDialog, type Send } from "./command-dialog";
import { Address, Card, Pending, short, Status, useLoad, useMessages, visible, type Go } from "./parts";

export function SourceDetail({
  scope,
  sourceId,
  owner,
  command,
  changed,
  go,
}: {
  scope: string | null;
  sourceId: string;
  owner: boolean;
  command: Send;
  changed: () => void;
  go: Go;
}) {
  const { client } = useStudio();
  const { m, fill, time } = useMessages();
  const loaded = useLoad(client ? `source:${scope}:${sourceId}` : null, () =>
    client!.knowledgeSource(scope, sourceId),
  );
  const [open, setOpen] = useState(false);
  const [done, setDone] = useState(false);
  const data = loaded.data;
  const where = scope === null ? "shared" : "project";
  if (!data) return <Pending error={loaded.error} reload={loaded.reload} />;
  const { source } = data;
  const newest = source.newest;
  const number = (versionId: string) => data.versions.find((v) => v.versionId === versionId)?.number ?? 0;
  const actions = { approve: m.actApprove, publish: m.actPublish, revoke: m.actRevoke };
  return (
    <div className="space-y-4 [overflow-wrap:anywhere]">
      <Address go={go} values={{ tab: scope === null ? "shared" : "project" }}>
        {m.back}
      </Address>
      {done && <p role="status">{m.done}</p>}
      {loaded.error && <p role="alert">{m.loadError}</p>}
      <Card title={visible(newest.title)}>
        <p>
          {m[source.kind]} · {source.stacks.length ? source.stacks.join(", ") : m.noStack}
          {source.versionRange &&
            ` · ${fill(m.range, { low: source.versionRange[0], high: source.versionRange[1] })}`}
        </p>
        <p>
          {m.served}:{" "}
          {source.served ? (
            <>
              {fill(m.version, { number: source.served.number })} · <code>{short(source.served.digest)}</code>
            </>
          ) : (
            m.nothingServed
          )}
        </p>
        {source.revokedReason && (
          <p>{source.revokedReason === "rights" ? m.revokedRights : m.revokedOutdated}</p>
        )}
        {owner && source.revokedReason !== "rights" && (
          <Button variant="outline" onClick={() => (setDone(false), setOpen(true))}>
            {m.revokeSource}
          </Button>
        )}
      </Card>
      <Card title={m.versions}>
        <ul className="divide-y divide-border">
          {data.versions.map((version) => (
            <li key={version.versionId} className="flex flex-wrap items-center gap-3 py-2">
              <Address go={go} values={{ source: sourceId, version: version.versionId, scope: where }}>
                {fill(m.version, { number: version.number })}
              </Address>
              <Status value={version.status} />
              <code>{short(version.digest)}</code>
              <span className="text-muted-foreground">{time(version.createdAt)}</span>
            </li>
          ))}
        </ul>
      </Card>
      <Card title={m.origins}>
        {!data.origins.length ? (
          <p>{m.noOrigins}</p>
        ) : (
          <ul className="space-y-1">
            {data.origins.map((origin, index) => (
              <li key={index}>
                {origin.anotherProject
                  ? fill(m.originOther, { number: number(origin.versionId) })
                  : origin.path
                    ? fill(m.originFile, { number: number(origin.versionId), path: visible(origin.path) })
                    : fill(m.originLine, {
                        number: number(origin.versionId),
                        request: origin.requestKey ?? "—",
                        sha: origin.mergeSha?.slice(0, 12) ?? "—",
                      })}
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card title={m.decisions}>
        {!data.decisions.length ? (
          <p>{m.noDecisions}</p>
        ) : (
          <ul className="space-y-1">
            {data.decisions.map((item, index) => (
              <li key={index}>
                {fill(m.decisionLine, {
                  number: number(item.versionId),
                  action: actions[item.action],
                  name: item.actorName,
                })}{" "}
                · <code>{short(item.digest)}</code> · {time(item.time)}
                {item.revokeReason && ` · ${item.revokeReason === "rights" ? m.rights : m.outdated}`}
                {item.acceptedUnmeasured && ` · ${m.unmeasuredAccepted}`}
              </li>
            ))}
          </ul>
        )}
      </Card>
      {open && (
        <CommandDialog
          verb="revoke_source"
          name={{ title: newest.title, number: newest.number }}
          seen={{ scope, id: sourceId, revision: source.revision, digest: newest.digest, etag: data.etag }}
          sourceRevision={source.revision}
          measured
          noStack={!source.stacks.length}
          command={command}
          reload={() => {
            loaded.reload();
            changed();
          }}
          close={(recorded) => {
            setOpen(false);
            setDone(recorded);
          }}
        />
      )}
    </div>
  );
}
