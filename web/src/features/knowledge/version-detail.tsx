"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useStudio } from "@/lib/studio-provider";
import { CommandDialog, type Send, type Verb } from "./command-dialog";
import { DraftForm, shownTags } from "./draft-form";
import { HunkDiff } from "./hunk-diff";
import { Address, Card, Pending, short, Status, useLoad, useMessages, visible, type Go } from "./parts";

export function VersionDetail({
  scope,
  sourceId,
  versionId,
  owner,
  command,
  changed,
  go,
  recorded,
  onSaved,
}: {
  scope: string | null;
  sourceId: string;
  versionId: string;
  owner: boolean;
  command: Send;
  changed: () => void;
  go: Go;
  recorded: boolean;
  onSaved: (versionId: string) => void;
}) {
  const { client } = useStudio();
  const { m, fill } = useMessages();
  const sourceLoad = useLoad(client ? `source:${scope}:${sourceId}` : null, () =>
    client!.knowledgeSource(scope, sourceId),
  );
  const versionLoad = useLoad(client ? `version:${scope}:${versionId}` : null, () =>
    client!.knowledgeVersion(scope, versionId),
  );
  const [open, setOpen] = useState<Verb | null>(null);
  const [editing, setEditing] = useState(false);
  const [done, setDone] = useState(recorded);
  const where = scope === null ? "shared" : "project";
  const version = versionLoad.data;
  const detail = sourceLoad.data;
  const reload = () => {
    versionLoad.reload();
    sourceLoad.reload();
    changed();
  };
  if (!version || !detail || version.sourceId !== detail.source.sourceId)
    return <Pending error={versionLoad.error ?? sourceLoad.error} reload={reload} />;
  const { source } = detail;
  const newest = source.newest.versionId === version.versionId;
  const alive = !source.revokedReason && version.status !== "revoked";
  const rightsRevoked = detail.decisions.some(
    (d) => d.versionId === versionId && d.revokeReason === "rights",
  );
  const next = ({ draft: "submit", pending: "approve", approved: "publish" } as const)[
    version.status as "draft" | "pending" | "approved"
  ];
  const labels = { submit: m.submit, approve: m.approve, publish: m.publish };
  const held = version.holdReason && /^rule_conflict: (\S+) (.+):(\d+)$/.exec(version.holdReason);
  const title = visible(version.title);
  const tags = shownTags(version.tags);
  const wish = version.tags.includes("aegis:scope-global");
  const verdict = version.measurement.verdict === "passed" ? m.verdictPassed : m.verdictFailed;
  // Bản đang phục vụ cũng là bản cha thì một phép so là đủ.
  const served =
    source.served && ![version.versionId, version.parentId].includes(source.served.versionId)
      ? version.servedDiff
      : null;
  const press = (verb: Verb) => {
    setDone(false);
    setOpen(verb);
  };
  return (
    <div className="space-y-4 [overflow-wrap:anywhere]">
      <Address go={go} values={{ source: sourceId, scope: where }}>
        {m.backSource}
      </Address>
      {done && <p role="status">{m.done}</p>}
      {(versionLoad.error || sourceLoad.error) && <p role="alert">{m.loadError}</p>}
      <Card title={title}>
        <p className="flex flex-wrap items-center gap-3">
          <span>{fill(m.version, { number: version.number })}</span>
          <Status value={version.status} />
          <code>{short(version.digest)}</code>
        </p>
        {version.holdReason && (
          <p>
            {held
              ? fill(m.held, { key: held[1], file: held[2], line: held[3] })
              : fill(m.heldOther, { code: version.holdReason })}
          </p>
        )}
        <p>{version.measurement.state === "measured" ? fill(m.measured, { verdict }) : m.notMeasured}</p>
        <p>
          {m.tags}: {tags.length ? tags.map(visible).join(", ") : m.noTags}
        </p>
        {owner && (
          <div className="flex flex-wrap items-center gap-2">
            {alive && next && <Button onClick={() => press(next)}>{labels[next]}</Button>}
            {!source.revokedReason && newest && !editing && (
              <Button variant="outline" onClick={() => (setDone(false), setEditing(true))}>
                {m.edit}
              </Button>
            )}
            {alive && scope !== null && (
              <Button variant="outline" onClick={() => press("share")}>
                {m.share}
              </Button>
            )}
            {!rightsRevoked && source.revokedReason !== "rights" && (
              <Button variant="outline" onClick={() => press("revoke_version")}>
                {m.revokeVersion}
              </Button>
            )}
          </div>
        )}
        {wish && scope !== null && <p>{m.globalWish}</p>}
      </Card>
      {editing && (
        <DraftForm
          base={version}
          number={source.newest.number}
          seen={{
            scope,
            id: sourceId,
            revision: source.revision,
            digest: source.newest.digest,
            etag: detail.etag,
          }}
          command={command}
          reload={reload}
          cancel={() => setEditing(false)}
          done={(created) => {
            setEditing(false);
            onSaved(created);
          }}
        />
      )}
      <Card title={m.body}>
        <pre className="whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{visible(version.body)}</pre>
      </Card>
      {version.parentDiff && (
        <HunkDiff title={m.diffParent} label={m.labelParent} hunks={version.parentDiff} />
      )}
      {served && <HunkDiff title={m.diffServed} label={m.labelServed} hunks={served} />}
      {open && (
        <CommandDialog
          verb={open}
          name={{ title: version.title, number: version.number }}
          seen={{
            scope,
            id: versionId,
            revision: version.revision,
            digest: version.digest,
            etag: version.etag,
          }}
          sourceRevision={source.revision}
          measured={version.measurement.state === "measured"}
          noStack={!source.stacks.length}
          command={command}
          reload={reload}
          close={(recorded) => {
            setOpen(null);
            setDone(recorded);
          }}
        />
      )}
    </div>
  );
}
