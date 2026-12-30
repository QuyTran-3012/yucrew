"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useWritable, WritableScope } from "@/components/async-state";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { formatDateTime } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
import { stageLabel } from "@/lib/registry";
import type { StudioSnapshot, WriteKey } from "@/lib/studio-client";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { components } from "@/generated/api";

type Row = components["schemas"]["ReservationView"];
type InputValue = WriteKey & { reservationId: string; actualTokens: number | null };

function Actions({
  row,
  remove,
  focus,
  ask = false,
}: {
  row: { id: string };
  remove: () => void;
  focus: () => void;
  ask?: boolean;
}) {
  const { client, projectId } = useStudio();
  const writable = useWritable();
  const t = useT();
  const [mode, setMode] = useState<"actual" | "whole" | null>(null);
  const [value, setValue] = useState("");
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  const [uncertain, setUncertain] = useState<"actual" | "whole" | null>(null);
  const [statusUrl, setStatusUrl] = useState<string | null>(null);
  const busyRef = useRef(false);
  const send = useCallback(
    (input: InputValue) =>
      ask
        ? client!.resolveAskCall({
            callId: input.reservationId,
            actualTokens: input.actualTokens,
            key: input.idempotencyKey,
          })
        : client!.resolveReservation(input),
    [client, ask],
  );
  const command = useCommandIntent<InputValue, unknown>(send);
  async function submit() {
    if (!client || !writable || busyRef.current || stale || !mode) return;
    const actual = mode === "whole" ? null : Number(value);
    if (mode === "actual" && (!value || !Number.isSafeInteger(actual) || actual! < 0)) {
      setError(t("reconcile.invalid"));
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const result = statusUrl
        ? await client.getCommandStatus(statusUrl)
        : await command({ projectId, reservationId: row.id, actualTokens: actual });
      if (result.kind === "recorded") {
        setMode(null);
        remove();
        focus();
      } else if (result.kind === "pending") {
        setUncertain(mode);
        setStatusUrl(result.statusUrl);
      } else if (result.kind === "stale" || result.kind === "precondition_required") {
        setStale(true);
        setError(t("raise.stale"));
      } else {
        setUncertain(null);
        setStatusUrl(null);
        setError(t("reconcile.rejected"));
      }
    } catch {
      setUncertain(mode);
      setError(t("raise.network"));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }
  return (
    <div className="flex flex-wrap gap-2">
      {(["actual", "whole"] as const).map((choice) => (
        <Dialog
          key={choice}
          open={mode === choice}
          onOpenChange={(open) => {
            setMode(open ? choice : null);
            if (open && !uncertain) {
              setError("");
              setValue("");
            }
          }}
        >
          <DialogTrigger asChild>
            <Button
              variant="outline"
              size="sm"
              disabled={!writable || stale || busy || (!!uncertain && uncertain !== choice)}
            >
              {t(choice === "actual" ? "reconcile.enter" : "reconcile.accept")}
            </Button>
          </DialogTrigger>
          <DialogContent>
            <DialogTitle>{t(choice === "actual" ? "reconcile.enter" : "reconcile.accept")}</DialogTitle>
            <DialogDescription>
              {t(choice === "actual" ? "reconcile.actualDescription" : "reconcile.confirmation")}
            </DialogDescription>
            <form
              className="mt-4 space-y-3"
              onSubmit={(event) => {
                event.preventDefault();
                void submit();
              }}
            >
              {choice === "actual" && (
                <>
                  <label htmlFor={`actual-${row.id}`}>{t("reconcile.field")}</label>
                  <Input
                    id={`actual-${row.id}`}
                    type="number"
                    min="0"
                    step="1"
                    value={value}
                    onChange={(event) => setValue(event.target.value)}
                    disabled={!writable || busy || stale || !!uncertain}
                  />
                </>
              )}
              {error && <p role="alert">{error}</p>}
              <Button type="submit" disabled={!writable || busy || stale}>
                {t(statusUrl ? "raise.follow" : choice === "actual" ? "reconcile.save" : "reconcile.confirm")}
              </Button>
            </form>
          </DialogContent>
        </Dialog>
      ))}
    </div>
  );
}

export function Reconciliation({
  snapshot,
  refreshKey,
  all,
  onChanged,
  onOpenCount,
}: {
  snapshot: StudioSnapshot | null;
  refreshKey: number;
  all: boolean;
  onChanged: () => void;
  onOpenCount?: (count: number | null) => void;
}) {
  const { client, projectId, projects } = useStudio();
  const writable = useWritable();
  const { locale } = useLocale();
  const t = useT();
  const [page, setPage] = useState<{ projectId: string; items: Row[]; next: string | null } | null>(null);
  const [error, setError] = useState(false);
  const [askCount, setAskCount] = useState<number | null>(null);
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const loadKey = `${projectId}:${refreshKey}:${retry}`;
  const heading = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!client || !projectId) return;
    let live = true;
    client
      .reservations(projectId, "pending")
      .then((result) => {
        if (live) {
          setPage({ projectId, items: result.items, next: result.nextCursor });
          setSettledKey(loadKey);
          setError(false);
        }
      })
      .catch(() => {
        if (live) {
          setError(true);
          setSettledKey(loadKey);
        }
      });
    return () => {
      live = false;
    };
  }, [client, projectId, refreshKey, retry, loadKey]);
  const current = page?.projectId === projectId ? page : null;
  useEffect(() => {
    onOpenCount?.(
      !current || error || loading || settledKey !== loadKey || askCount === null
        ? null
        : current.items.length + askCount,
    );
  }, [current, error, loading, settledKey, loadKey, askCount, onOpenCount]);
  async function more() {
    if (!client || !current?.next || loading) return;
    const cursor = current.next;
    setLoading(true);
    try {
      const result = await client.reservations(projectId, "pending", cursor);
      setPage((old) =>
        old?.projectId === projectId && old.next === cursor
          ? { ...old, items: [...old.items, ...result.items], next: result.nextCursor }
          : old,
      );
      setError(false);
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }
  return (
    <div ref={heading} tabIndex={-1} className="min-w-0 space-y-3">
      {(!!current?.items.length || !!current?.next || error) && (
        <section className="rounded-xl border border-border bg-card p-5">
          {!!current?.items.length && <h2 className="mb-3 font-semibold">{t("reconcile.title")}</h2>}
          {error && (
            <div role="alert">
              {t("reconcile.loadError")}{" "}
              <Button onClick={() => (current?.next ? void more() : setRetry((n) => n + 1))}>
                {t("retry")}
              </Button>
            </div>
          )}
          {current?.items.map((row) => {
            const request =
              snapshot?.projectId === projectId
                ? snapshot.requests.find((r) => r.data.request_id === row.requestId)
                : null;
            return (
              <div
                key={row.id}
                className="flex flex-wrap items-center justify-between gap-3 border-t border-border py-3"
              >
                <div className="min-w-0 flex-1 basis-80">
                  <p className="font-semibold break-words">
                    {request ? `${request.data.key} · ${request.title}` : t("noData")}
                  </p>
                  <p className="text-sm text-muted-foreground">
                    {row.stageId ? stageLabel(row.stageId, locale) : t("noData")} · {t("reconcile.held")}:{" "}
                    {new Intl.NumberFormat(locale).format(row.held)} · {t("reconcile.since")}:{" "}
                    {formatDateTime(
                      row.pendingSince,
                      locale,
                      Intl.DateTimeFormat().resolvedOptions().timeZone,
                    )}
                  </p>
                </div>
                <WritableScope writable={writable && !error}>
                  <Actions
                    row={row}
                    remove={() =>
                      setPage((old) =>
                        old?.projectId === projectId
                          ? { ...old, items: old.items.filter((item) => item.id !== row.id) }
                          : old,
                      )
                    }
                    focus={() => heading.current?.focus()}
                  />
                </WritableScope>
              </div>
            );
          })}
          {current?.next && (
            <Button disabled={loading} onClick={() => void more()}>
              {t("reconcile.more")}
            </Button>
          )}
        </section>
      )}
      <AskReconciliation
        client={client}
        projectId={projectId}
        projects={projects ?? []}
        all={all}
        refreshKey={refreshKey}
        onChanged={onChanged}
        focus={() => heading.current?.focus()}
        onOpenCount={setAskCount}
      />
    </div>
  );
}

function AskReconciliation({
  client,
  projectId,
  projects,
  all,
  refreshKey,
  onChanged,
  focus,
  onOpenCount,
}: {
  client: ReturnType<typeof useStudio>["client"];
  projectId: string;
  projects: { projectId: string; name: string }[];
  all: boolean;
  refreshKey: number;
  onChanged: () => void;
  focus: () => void;
  onOpenCount: (count: number | null) => void;
}) {
  const t = useT();
  const { locale } = useLocale();
  const [page, setPage] = useState<components["schemas"]["AskCallPage"] | null>(null);
  const [owner, setOwner] = useState<boolean | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!client) return;
    let live = true;
    client
      .viewerKind()
      .then(async (kind) => {
        if (!live) return;
        setOwner(kind === "owner");
        if (kind !== "owner") return;
        const result = await client.askCalls({ status: "pending", cursor: null });
        if (live) {
          setPage(result);
          setError(false);
        }
      })
      .catch(() => {
        if (live) setError(true);
      });
    return () => {
      live = false;
    };
  }, [client, projectId, refreshKey, retry]);
  async function more() {
    if (!client || !page?.nextCursor || loading) return;
    setLoading(true);
    try {
      const next = await client.askCalls({ status: "pending", cursor: page.nextCursor });
      setPage({ items: [...page.items, ...next.items], nextCursor: next.nextCursor });
      setError(false);
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }
  const rows = page?.items.filter((row) => all || row.projectIds.includes(projectId)) ?? [];
  useEffect(() => {
    onOpenCount(error || loading || owner === null || (owner && !page) ? null : owner ? rows.length : 0);
  }, [error, loading, owner, page, rows.length, onOpenCount]);
  if (!owner) return null;
  if (!rows.length && !page?.nextCursor && !error) return null;
  return (
    <section className="rounded-xl border border-border bg-card p-5">
      <h2 className="mb-3 font-semibold">Ask Manager</h2>
      {error && (
        <div role="alert">
          {t("reconcile.loadError")}{" "}
          <Button onClick={() => (page?.nextCursor ? void more() : setRetry((n) => n + 1))}>
            {t("retry")}
          </Button>
        </div>
      )}
      {rows.map((row) => (
        <div
          key={row.id}
          className="flex flex-wrap items-center justify-between gap-3 border-t border-border py-3"
        >
          <div>
            <p className="font-semibold">{row.model}</p>
            <p>
              {row.projectIds
                .map((id) => projects.find((p) => p.projectId === id)?.name ?? t("noData"))
                .join(", ") || t("noData")}
            </p>
            <p className="text-sm text-muted-foreground">
              {t("reconcile.held")}: {new Intl.NumberFormat(locale).format(row.held)} ·{" "}
              {row.sentAt
                ? formatDateTime(row.sentAt, locale, Intl.DateTimeFormat().resolvedOptions().timeZone)
                : t("noData")}
            </p>
          </div>
          <Actions
            row={row}
            ask
            focus={focus}
            remove={() => {
              setPage((old) =>
                old ? { ...old, items: old.items.filter((item) => item.id !== row.id) } : old,
              );
              onChanged();
            }}
          />
        </div>
      ))}
      {page?.nextCursor && (
        <Button disabled={loading} onClick={() => void more()}>
          {t("reconcile.more")}
        </Button>
      )}
    </section>
  );
}
