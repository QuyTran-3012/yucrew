"use client";
import Link from "next/link";
import { ArrowRight, ChevronRight } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { AsyncState, useWritable, WritableScope } from "@/components/async-state";
import { PageHeader } from "@/components/page-header";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { quotaTime } from "@/features/requests/quota-wait";
import type { AccountResult } from "@/lib/accounts";
import type { AssignmentRow, AssignmentsView, AutomaticModel } from "@/lib/assignments";
import { isApiError } from "@/lib/api/errors";
import { useLocale, useT } from "@/lib/i18n/provider";
import { stageLabel } from "@/lib/registry";
import { routeReason } from "@/lib/route-codes";
import { useStudio } from "@/lib/studio-provider";
import { AssignmentDialog } from "./assignment-dialog";
import { AutomaticDialog } from "./automatic-dialog";
import { en, vi } from "./messages";
import { rowName } from "./row-name";

const roleOrder = ["analyst", "planner", "developer", "designer", "tester", "reviewer"];
const place = (role: string) => (roleOrder.includes(role) ? roleOrder.indexOf(role) : roleOrder.length);
const keyOf = (row: AssignmentRow) => `${row.scope}:${row.item}:${row.level}`;
const effortName = (effort: "low" | "medium" | "high", m: typeof en) =>
  effort === "low" ? m.effortLow : effort === "medium" ? m.effortMedium : m.effortHigh;

export function Assignments() {
  const { client, status, lastSyncedAt, refresh, snapshot } = useStudio();
  const { locale } = useLocale();
  const t = useT();
  const m = locale === "vi" ? vi : en;
  const [data, setData] = useState<AssignmentsView | null>(null);
  const [error, setError] = useState<"owner" | "roles" | "error" | null>(null);
  const load = useCallback(
    () =>
      client?.assignments().then(
        (value) => {
          setData(value);
          setError(null);
        },
        (reason: unknown) =>
          setError(
            isApiError(reason, "missing")
              ? "owner"
              : isApiError(reason, "roles_unavailable")
                ? "roles"
                : "error",
          ),
      ),
    [client],
  );
  useEffect(() => {
    void load();
  }, [load, snapshot?.streamSeq]);
  const state =
    status === "loading" || !client
      ? status
      : error === "error"
        ? data
          ? "stale"
          : "error"
        : !data
          ? "loading"
          : status === "stale" || status === "offline"
            ? status
            : "ready";
  if (error === "owner" || error === "roles")
    return (
      <div className="space-y-6">
        <PageHeader title={t("assignments.title")} description={m.intro} />
        <p role="status">
          {error === "owner" ? m.owner : m.problem}{" "}
          {error === "roles" && (
            <Link className="text-link underline" href="/workspace/agents">
              {locale === "vi" ? "Kho agent." : "Agent Registry."}
            </Link>
          )}
        </p>
      </div>
    );
  return (
    <div className="space-y-6">
      {!data && <PageHeader title={t("assignments.title")} description={m.intro} />}
      <AsyncState
        status={state}
        onRetry={() => {
          void load();
          void refresh();
        }}
        lastSyncedAt={lastSyncedAt}
      >
        {data && (
          <WritableScope writable={state === "ready"}>
            <Page data={data} onReload={load} />
          </WritableScope>
        )}
      </AsyncState>
    </div>
  );
}

function Page({ data, onReload }: { data: AssignmentsView; onReload(): Promise<void> | undefined }) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const t = useT();
  const writable = useWritable();
  const m = locale === "vi" ? vi : en;
  const [editing, setEditing] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"automatic" | "reset" | null>(null);
  const [opened, setOpened] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; bad?: boolean } | null>(null);

  async function send(calls: ((key: string) => Promise<AccountResult<unknown>>)[], done: string) {
    if (busy) return;
    setBusy(true);
    let text = done;
    let bad = false;
    try {
      for (const call of calls) {
        const result = await call(crypto.randomUUID());
        if (result.kind === "recorded") continue;
        bad = true;
        text =
          result.kind === "stale"
            ? m.stale
            : result.kind === "refused"
              ? (m.codes[result.code] ?? `${m.failed} ${routeReason(result.code, locale)}`)
              : m.uncertain;
        break;
      }
    } catch {
      bad = true;
      text = m.uncertain;
    }
    await onReload();
    setNotice({ text, bad });
    setEditing(null);
    setDialog(null);
    setBusy(false);
  }

  const nameOf = (row: AssignmentRow) => rowName(row, locale);
  const roles = data.rows
    .filter((row) => row.scope === "role")
    .sort(
      (a, b) => place(a.role) - place(b.role) || (a.level === "hard" ? 1 : 0) - (b.level === "hard" ? 1 : 0),
    );
  const stored = data.rows.filter((row) => row.revision > 0);
  const current = data.rows.find((row) => keyOf(row) === editing);

  const line = (row: AssignmentRow, hint: string, extra?: React.ReactNode) => (
    <div className="grid gap-3 py-4 md:grid-cols-[minmax(0,1.1fr)_minmax(0,1.7fr)_minmax(0,1.2fr)_auto] md:items-start">
      <div className="min-w-0">
        <h3 className="font-semibold">{nameOf(row)}</h3>
        {hint && hint !== nameOf(row) && <p className="text-sm text-muted-foreground">{hint}</p>}
        {extra}
      </div>
      <div className="min-w-0">
        <p className="text-xs text-muted-foreground md:sr-only">{m.order}</p>
        <ol className="flex flex-wrap items-center gap-1.5 text-sm">
          {row.choices.map((choice, index) => (
            <li key={`${choice.accountId}:${choice.model}`} className="flex max-w-full items-center gap-1.5">
              {index > 0 && (
                <ArrowRight size={14} aria-hidden="true" className="shrink-0 text-muted-foreground" />
              )}
              <span
                className={`min-w-0 rounded-md border border-border px-2 py-1 ${choice.code ? "text-muted-foreground" : ""}`}
              >
                <span className="break-words">{choice.accountLabel ?? m.removed}</span>{" "}
                <code className="break-all">
                  {choice.model}
                  {choice.effort && ` · ${effortName(choice.effort, m)}`}
                </code>
              </span>
            </li>
          ))}
          {!row.choices.length && <li className="text-muted-foreground">{m.noModel}</li>}
        </ol>
        <p className="mt-1 text-sm text-muted-foreground">
          {row.revision > 0 ? m.own : row.scope === "stage" && row.source === "role" ? m.byRole : m.automatic}
        </p>
      </div>
      <div className="min-w-0 text-sm">
        <p className="text-xs text-muted-foreground md:sr-only">{m.next}</p>
        {row.now.account && row.now.model ? (
          <>
            <strong className="break-words">{row.now.account.label}</strong>{" "}
            <code className="break-all">{row.now.model}</code>
            {row.now.effort && <span> · {effortName(row.now.effort, m)}</span>}
          </>
        ) : (
          <>
            <Badge className="bg-warning-surface text-warning">
              {row.now.nextTryAt ? m.waits : m.cannot}
            </Badge>
            <p className="text-muted-foreground">
              {row.now.nextTryAt
                ? `${m.returns}: ${quotaTime(row.now.nextTryAt, locale)}`
                : routeReason(row.now.reason, locale)}
            </p>
          </>
        )}
        {row.now.skipped.length > 0 && (
          <p className="text-muted-foreground">
            {m.because}{" "}
            {row.now.skipped
              .map(
                (s) =>
                  `${s.account?.label ?? (s.cli === "claude" ? "Claude" : "Codex")}: ${routeReason(s.code, locale).toLowerCase()}`,
              )
              .join("; ")}
          </p>
        )}
      </div>
      <div>
        <Button
          variant="outline"
          size="sm"
          disabled={!writable || busy}
          aria-label={`${m.edit}: ${nameOf(row)}`}
          onClick={() => setEditing(keyOf(row))}
        >
          {m.edit}
        </Button>
      </div>
    </div>
  );

  return (
    <div className="min-w-0 space-y-6">
      <PageHeader
        title={t("assignments.title")}
        description={m.intro}
        actions={
          <Button variant="outline" disabled={!writable} onClick={() => setDialog("reset")}>
            {m.reset}
          </Button>
        }
      />
      <Card className="space-y-2 p-5">
        <h2 className="font-semibold">{m.managerTitle}</h2>
        <p className="text-sm">
          <strong>{m.manager}</strong>
          {m.managerText}
          <strong>{m.ask}</strong>
          {m.askText}
        </p>
      </Card>
      {notice && (
        <p role="status" className={notice.bad ? "text-danger" : "text-success"}>
          {notice.text}
        </p>
      )}
      {!data.options.some((o) => o.models.length) && !stored.length ? (
        <Card className="space-y-3 p-5">
          <h2 className="font-semibold">{m.emptyTitle}</h2>
          <p className="text-muted-foreground">{m.emptyText}</p>
          <Link className={buttonVariants()} href="/workspace/runtime">
            {m.toAccounts}
          </Link>
        </Card>
      ) : (
        <>
          {data.sameModel && (
            <Alert className="border-warning bg-warning-surface">
              <p className="font-semibold">{m.sameTitle}</p>
              <p className="text-sm">{m.sameText}</p>
            </Alert>
          )}
          <Card className="p-5">
            <h2 className="font-semibold">{m.stages}</h2>
            <p className="text-sm text-muted-foreground">{m.stagesText}</p>
            <div
              aria-hidden="true"
              className="mt-4 hidden grid-cols-[minmax(0,1.1fr)_minmax(0,1.7fr)_minmax(0,1.2fr)_auto] gap-3 text-xs font-semibold text-muted-foreground md:grid"
            >
              <span>{m.work}</span>
              <span>{m.order}</span>
              <span>{m.next}</span>
              <span className="w-14" />
            </div>
            <div className="divide-y divide-border">
              {roles.map((row) => {
                const children = data.rows.filter(
                  (r) => r.scope === "stage" && r.role === row.role && r.level === row.level,
                );
                const key = keyOf(row);
                // Stage đã đặt riêng thì luôn hiện, để không có luật nào nằm khuất.
                const open = opened.includes(key) || children.some((r) => r.revision > 0);
                const hint = row.level
                  ? row.level === "hard"
                    ? m.hardText
                    : m.normalText
                  : children.map((r) => stageLabel(r.item, locale)).join(", ");
                return (
                  <section key={key} aria-label={nameOf(row)}>
                    {line(
                      row,
                      hint,
                      children.length > 1 && (
                        <button
                          type="button"
                          aria-expanded={open}
                          className="mt-1 flex items-center gap-1 rounded-md text-sm text-link focus-visible:outline-3 focus-visible:outline-ring"
                          onClick={() =>
                            setOpened((old) => (open ? old.filter((k) => k !== key) : [...old, key]))
                          }
                        >
                          <ChevronRight
                            size={14}
                            aria-hidden="true"
                            className={`transition-transform motion-reduce:transition-none ${open ? "rotate-90" : ""}`}
                          />
                          {m.perStage(children.length)}
                        </button>
                      ),
                    )}
                    {children.length > 1 && open && (
                      <div className="mb-4 divide-y divide-border rounded-md bg-sunken px-4">
                        {children.map((child) => (
                          <div key={keyOf(child)}>{line(child, "")}</div>
                        ))}
                      </div>
                    )}
                  </section>
                );
              })}
            </div>
          </Card>
          <Card className="p-5">
            <h2 className="font-semibold">{m.otherWork}</h2>
            <div className="divide-y divide-border">
              {data.rows
                .filter((row) => row.scope === "work")
                .map((row) => (
                  <section key={keyOf(row)}>{line(row, m.workHints[row.item] ?? "")}</section>
                ))}
            </div>
          </Card>
          <Card className="space-y-4 p-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="font-semibold">{m.autoTitle}</h2>
                <p className="text-sm text-muted-foreground">{m.autoText}</p>
              </div>
              <Button
                variant="outline"
                size="sm"
                disabled={!writable || busy}
                aria-label={`${m.edit}: ${m.autoTitle}`}
                onClick={() => setDialog("automatic")}
              >
                {m.edit}
              </Button>
            </div>
            <dl className="divide-y divide-border text-sm">
              {data.automatic.map((item) => (
                <div
                  key={`${item.cli}:${item.tier}`}
                  className="flex flex-wrap items-baseline justify-between gap-x-4 py-2"
                >
                  <dt>
                    {item.cli === "claude" ? "Claude" : "Codex"},{" "}
                    {(item.tier === "cheap" ? m.light : m.hardWork).toLowerCase()}
                  </dt>
                  <dd className="min-w-0">
                    {item.model ? <code className="break-all">{item.model}</code> : m.notSet}
                    {item.model && (
                      <span className={item.accounts ? "text-muted-foreground" : "text-warning"}>
                        {" "}
                        · {item.accounts ? m.on(item.accounts) : m.nowhere}
                      </span>
                    )}
                  </dd>
                </div>
              ))}
            </dl>
          </Card>
          <Card className="space-y-3 p-5">
            <h2 className="font-semibold">{m.howTitle}</h2>
            <ul className="list-disc space-y-2 pl-5 text-sm">
              {m.how.map((rule) => (
                <li key={rule}>{rule}</li>
              ))}
            </ul>
          </Card>
        </>
      )}
      {current && client && (
        <AssignmentDialog
          row={current}
          name={nameOf(current)}
          options={data.options}
          busy={busy}
          onClose={() => setEditing(null)}
          onSave={(choices) => {
            const { scope, item, level, revision, etag } = current;
            void send(
              [(key) => client.setAssignment({ scope, item, level, revision, etag, choices }, key)],
              m.saved,
            );
          }}
        />
      )}
      {dialog === "automatic" && client && (
        <AutomaticDialog
          models={data.automatic}
          options={data.options}
          busy={busy}
          onClose={() => setDialog(null)}
          onSave={(changes: AutomaticModel[]) =>
            changes.length
              ? void send(
                  changes.map(
                    ({ cli, tier, model, revision, etag }) =>
                      (key: string) =>
                        client.setAutomaticModel({ cli, tier, model, revision, etag }, key),
                  ),
                  m.saved,
                )
              : setDialog(null)
          }
        />
      )}
      {dialog === "reset" && client && (
        <Dialog open onOpenChange={(open) => !open && !busy && setDialog(null)}>
          <DialogContent className="space-y-4">
            <DialogTitle className="text-xl font-semibold">{m.resetTitle}</DialogTitle>
            <DialogDescription>{m.resetText(stored.length)}</DialogDescription>
            <div className="flex justify-end gap-2">
              <Button variant="outline" disabled={busy} onClick={() => setDialog(null)}>
                {m.cancel}
              </Button>
              <Button
                disabled={busy}
                onClick={() =>
                  void send(
                    [
                      (key) =>
                        client.resetAssignments(
                          {
                            etag: data.etag,
                            rows: stored.map(({ scope, item, level, revision }) => ({
                              scope,
                              item,
                              level,
                              revision,
                            })),
                          },
                          key,
                        ),
                    ],
                    m.resetDone,
                  )
                }
              >
                {m.reset}
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
