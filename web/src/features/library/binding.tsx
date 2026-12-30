"use client";
import { useEffect, useRef, useState } from "react";
import type { components } from "@/generated/api";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useLocale } from "@/lib/i18n/provider";
import { Badge } from "@/components/ui/badge";
import Link from "next/link";
import { notFound } from "next/navigation";
import { setLeaveGuard } from "@/lib/leave-guard";
import { useStudio } from "@/lib/studio-provider";
import { checkBindings, type BindingIssue, type Scope } from "./binding-checks";
import { stackName } from "./names";
import { bindingMessages } from "./binding-messages";
import { BindingRows } from "./binding-rows";

type View = components["schemas"]["BindingView"];
type Read = { value: View; etag: string | null };
const keyOf = (row: Scope) => `${row.path}\0${row.stack_id}`;
const clean = (rows: Scope[]) =>
  rows.map((row) => ({
    ...row,
    versions: Object.fromEntries(Object.entries(row.versions).filter(([, value]) => value !== "")),
  }));
const scopes = (
  rows: { path: string; stack_id: string | null; versions: Record<string, unknown> }[],
): Scope[] =>
  rows
    .filter((row) => row.stack_id !== null)
    .map((row) => ({
      path: row.path,
      stack_id: row.stack_id!,
      versions: Object.fromEntries(
        Object.entries(row.versions).filter(
          (entry): entry is [string, string] => typeof entry[1] === "string",
        ),
      ),
    }));
const same = (a: Scope | undefined, b: Scope | undefined) =>
  JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

export function Binding({ projectId }: { projectId: string }) {
  return <BindingEditor key={projectId} projectId={projectId} />;
}

function BindingEditor({ projectId }: { projectId: string }) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = bindingMessages[locale];
  const [attempt, setAttempt] = useState(0);
  const [missing, setMissing] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [data, setData] = useState<Read | null>(null);
  const [owner, setOwner] = useState(false);
  const [rows, setRows] = useState<Scope[]>([]);
  const [baseline, setBaseline] = useState<Scope[]>([]);
  const [newer, setNewer] = useState<Read | null>(null);
  const [decided, setDecided] = useState<string[]>([]);
  const [issues, setIssues] = useState<(BindingIssue | null)[]>([]);
  const [refused, setRefused] = useState<{ folder: string; text: string } | null>(null);
  const [message, setMessage] = useState<"error" | "failed" | "saved" | null>(null);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<(() => void) | null>(null);
  const generation = useRef(0);
  const intent = useRef<{ body: string; key: string } | null>(null);
  const dirty = JSON.stringify(rows) !== JSON.stringify(baseline);
  const dirtyRef = useRef(false);
  const entry = useRef({ url: "", state: null as unknown });
  const bypass = useRef(false);

  useEffect(() => {
    const current = ++generation.current;
    if (!client) return;
    void client.viewerKind().then(
      (value) => {
        if (generation.current === current) setOwner(value === "owner");
      },
      () => undefined,
    );
    void client.projectLibrary(projectId).then(
      (result) => {
        if (generation.current !== current) return;
        if (result.kind !== "done") {
          if (result.kind === "not_found" || result.kind === "not_allowed") setMissing(true);
          else setMessage("error");
          return;
        }
        const initial = scopes(
          result.value.value.binding?.scopes ?? result.value.value.proposal?.entries ?? [],
        );
        setMessage(null);
        setMissing(false);
        setData(result.value);
        setRows(initial);
        setBaseline(initial);
      },
      () => {
        if (generation.current === current) setMessage("error");
      },
    );
    return () => {
      if (generation.current === current) generation.current = current + 1;
    };
  }, [client, projectId, attempt]);

  useEffect(() => {
    dirtyRef.current = dirty;
    if (dirty) entry.current = { url: window.location.href, state: window.history.state };
  }, [dirty]);
  useEffect(() => {
    const before = (event: BeforeUnloadEvent) => {
      if (dirtyRef.current) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    const pop = (event: PopStateEvent) => {
      if (bypass.current) {
        bypass.current = false;
        return;
      }
      if (!dirtyRef.current) return;
      event.stopImmediatePropagation();
      window.history.pushState(entry.current.state, "", entry.current.url);
      setPending(() => () => {
        bypass.current = true;
        window.history.back();
      });
    };
    const click = (event: MouseEvent) => {
      if (
        !dirtyRef.current ||
        bypass.current ||
        event.defaultPrevented ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      )
        return;
      const link = (event.target as Element).closest("a[href]") as HTMLAnchorElement | null;
      if (
        !link ||
        link.target ||
        link.origin !== window.location.origin ||
        link.href === window.location.href
      )
        return;
      event.preventDefault();
      event.stopPropagation();
      setPending(() => () => {
        bypass.current = true;
        link.click();
        bypass.current = false;
      });
    };
    const release = setLeaveGuard(pop);
    window.addEventListener("beforeunload", before);
    document.addEventListener("click", click, true);
    return () => {
      release();
      window.removeEventListener("beforeunload", before);
      document.removeEventListener("click", click, true);
    };
  }, []);
  const update = (index: number, row: Scope) => {
    setRows((old) => old.map((value, i) => (i === index ? row : value)));
    setIssues([]);
    setDecided([]);
    setRefused(null);
    setFailure(null);
    setMessage(null);
  };
  async function save() {
    if (!client || !data || busy) return;
    const checked = checkBindings(rows, data.value.stacks);
    setIssues(checked);
    setRefused(null);
    setFailure(null);
    if (checked.some(Boolean)) return;
    const active = newer ?? data;
    if (!active.etag) {
      setMessage("failed");
      return;
    }
    const body = {
      projectId,
      revision: active.value.binding?.revision ?? 0,
      etag: active.etag,
      scopes: clean(rows),
    };
    const serialized = JSON.stringify(body);
    if (!intent.current || intent.current.body !== serialized)
      intent.current = { body: serialized, key: crypto.randomUUID() };
    const current = generation.current;
    setBusy(true);
    setMessage(null);
    try {
      const result = await client.libraryConfirm({ ...body, key: intent.current.key });
      if (generation.current !== current) return;
      if (result.kind === "stale") {
        const latest = await client.projectLibrary(projectId);
        if (generation.current !== current) return;
        if (latest.kind === "done") {
          setNewer(latest.value);
          setDecided([]);
        } else setMessage("failed");
      } else if (result.kind === "done") {
        const value = {
          ...active.value,
          binding: result.value,
          proposalDiffers: active.value.proposalDiffers,
        };
        setData({ value, etag: active.etag });
        setBaseline(rows);
        setNewer(null);
        setMessage("saved");
        intent.current = null;
        const refreshed = await client.projectLibrary(projectId);
        if (generation.current === current && refreshed.kind === "done") setData(refreshed.value);
      } else if (result.kind === "refused") {
        const text = m[`refusal_${result.code}`];
        if ("folder" in result && result.folder !== null) setRefused({ folder: result.folder, text });
        else setFailure(text);
      } else setMessage("failed");
    } catch {
      if (generation.current === current) setMessage("failed");
    } finally {
      if (generation.current === current) setBusy(false);
    }
  }
  const serverRows = newer ? scopes(newer.value.binding?.scopes ?? []) : [];
  const conflictKeys = newer ? Array.from(new Set([...rows.map(keyOf), ...serverRows.map(keyOf)])) : [];
  const unresolved = conflictKeys.filter(
    (key) =>
      !same(
        rows.find((r) => keyOf(r) === key),
        serverRows.find((r) => keyOf(r) === key),
      ) && !decided.includes(key),
  );
  const choose = (key: string, take: boolean) => {
    if (take) {
      const row = serverRows.find((r) => keyOf(r) === key);
      setRows((old) => [...old.filter((r) => keyOf(r) !== key), ...(row ? [row] : [])]);
    }
    setDecided((old) => [...old, key]);
  };
  if (missing) notFound();
  const view = data?.value;
  const proposed = scopes(view?.proposal?.entries ?? []);
  const confirmed = scopes(view?.binding?.scopes ?? []);
  const differenceCount = Array.from(new Set([...proposed.map(keyOf), ...confirmed.map(keyOf)])).filter(
    (key) =>
      !same(
        proposed.find((row) => keyOf(row) === key),
        confirmed.find((row) => keyOf(row) === key),
      ),
  ).length;
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader title={m.title} description={m.help} />
      <Dialog
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open) setPending(null);
        }}
      >
        <DialogContent>
          <DialogTitle>{m.leaveTitle}</DialogTitle>
          <DialogDescription>{m.leaveHelp}</DialogDescription>
          <Button
            onClick={() => {
              dirtyRef.current = false;
              pending?.();
              setPending(null);
            }}
          >
            {m.discard}
          </Button>
          <Button variant="outline" onClick={() => setPending(null)}>
            {m.stay}
          </Button>
        </DialogContent>
      </Dialog>
      {!data &&
        (message ? (
          <div role="alert">
            <p>{m.error}</p>
            <Button variant="outline" onClick={() => setAttempt((n) => n + 1)}>
              {m.retry}
            </Button>
          </div>
        ) : (
          <p role="status">{m.loading}</p>
        ))}
      {view && (
        <>
          {!owner && <p>{m.readOnly}</p>}
          <div className="flex flex-wrap items-center gap-3">
            <Badge>{view.binding ? m.statusConfirmed : m.unconfirmed}</Badge>
            {view.binding && (
              <span className="text-sm text-muted-foreground">
                {m.when}: {new Date(view.binding.confirmed_at).toLocaleString(locale)} · {m.revision}:{" "}
                {view.binding.revision}
              </span>
            )}
            {view.binding && view.proposalDiffers && (
              <>
                <span>
                  {differenceCount} {m.difference}
                </span>
                {owner && (
                  <Button size="sm" variant="outline" onClick={() => setRows(proposed)}>
                    {m.takeAll}
                  </Button>
                )}
              </>
            )}
          </div>
          {newer && (
            <Card className="space-y-3 p-4">
              <h2 className="font-semibold">{m.newer}</h2>
              <p role="alert">{m.conflict}</p>
              {conflictKeys.map((key) => {
                const local = rows.find((r) => keyOf(r) === key);
                const remote = serverRows.find((r) => keyOf(r) === key);
                if (same(local, remote)) return null;
                return (
                  <div key={key} className="space-y-2 border-t border-border pt-2">
                    <p>
                      {local?.path ?? remote?.path} · {stackName(local?.stack_id ?? remote?.stack_id ?? "")}
                    </p>
                    <p>
                      {m.newer}:{" "}
                      {remote
                        ? Object.entries(remote.versions)
                            .map(([name, version]) => `${name}: ${version}`)
                            .join(", ") || m.noData
                        : m.removed}
                    </p>
                    {owner && !decided.includes(key) && (
                      <div className="flex flex-wrap gap-2">
                        <Button size="sm" onClick={() => choose(key, true)}>
                          {remote ? m.take : m.takeRemoval}
                        </Button>
                        <Button size="sm" variant="outline" onClick={() => choose(key, false)}>
                          {m.keep}
                        </Button>
                      </div>
                    )}
                  </div>
                );
              })}
            </Card>
          )}
          <Card className="space-y-4 p-4">
            <h2 className="font-semibold">{m.proposal}</h2>
            {view.proposal && (
              <p className="text-xs text-muted-foreground">
                {m.lastScan}: {new Date(view.proposal.scannedAt).toLocaleString(locale)},{" "}
                {view.proposal.omitted} {m.leftOut}
              </p>
            )}
            {view.stacks.length === 0 ? (
              <p>
                {m.noLibraryHelp}{" "}
                <Link className="underline" href="/library">
                  {m.libraryLink}
                </Link>
              </p>
            ) : (
              <>
                {!view.proposal && <p>{m.noScanHelp}</p>}
                {view.proposal?.entries.length === 0 && rows.length === 0 && <p>{m.nothingHelp}</p>}
                <BindingRows
                  view={view}
                  rows={rows}
                  owner={owner}
                  locale={locale}
                  issues={issues}
                  refused={refused}
                  update={update}
                  remove={(index) => {
                    // Lỗi đang ghi theo số thứ tự dòng, bỏ một dòng thì phải kiểm lại từ đầu.
                    setIssues([]);
                    setRefused(null);
                    setRows((old) => old.filter((_, i) => i !== index));
                  }}
                  add={(row) => setRows((old) => [...old, row])}
                />
              </>
            )}
            {owner && view.stacks.length > 0 && (
              <div className="flex flex-wrap gap-2">
                <Button
                  variant="outline"
                  onClick={() => setRows((old) => [...old, { path: "", stack_id: "", versions: {} }])}
                >
                  {m.add}
                </Button>
                <Button
                  disabled={busy || unresolved.length > 0 || (!!view.binding && !dirty && !newer)}
                  onClick={() => void save()}
                >
                  {busy ? m.pending : m.save}
                </Button>
              </div>
            )}
            {failure && <p role="alert">{failure}</p>}
            {message && <p role={message === "saved" ? "status" : "alert"}>{m[message]}</p>}
          </Card>
        </>
      )}
    </div>
  );
}
