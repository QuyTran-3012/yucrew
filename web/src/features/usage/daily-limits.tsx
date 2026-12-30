"use client";

import { Select, SelectField } from "@/components/ui/select";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { useWritable } from "@/components/async-state";
import { useLocale, useT } from "@/lib/i18n/provider";
import { ApiClientError } from "@/lib/api/errors";
import type { DailyLimitView } from "@/lib/studio-client";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";

type Scope = string | null;
type ChangeInput = {
  projectId: Scope;
  etag: string;
  revision: number;
  dayTokens: number;
  alertPercent: number;
  reason: string;
};
type Confirmation = { limit: number; spent: number; held: number };

/** Keeps the pages already loaded and puts newer entries on top. */
function merged(current: DailyLimitView | null, value: DailyLimitView): DailyLimitView {
  const newest = current?.history[0]?.revision ?? 0;
  if (!current || !value.history.some((item) => item.revision <= newest)) return value;
  const added = value.history.filter((item) => item.revision > newest);
  return { ...value, history: [...added, ...current.history], nextCursor: current.nextCursor };
}

export function DailyLimits({
  projectId,
  refreshKey = 0,
  onChanged,
}: {
  projectId: string | null;
  refreshKey?: number;
  onChanged?: () => void;
}) {
  const { client } = useStudio();
  const t = useT();
  const [allProjects, setAllProjects] = useState(projectId === null);
  const scope: Scope = allProjects ? null : projectId;
  return (
    <section className="min-w-0 rounded-xl border border-border bg-card p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">{t("daily.title")}</h2>
        <SelectField label={t("daily.scope")} layout="inline" className="flex-wrap">
          <Select
            size="sm"
            aria-label={t("daily.scope")}

            value={scope ?? "all"}
            onChange={(event) => setAllProjects(event.target.value === "all")}
          >
            {projectId && <option value={projectId}>{t("project")}</option>}
            <option value="all">{t("daily.allProjects")}</option>
          </Select>
        </SelectField>
      </div>
      {client && (
        <LimitScope
          key={scope ?? "all"}
          client={client}
          scope={scope}
          refreshKey={refreshKey}
          onChanged={onChanged}
        />
      )}
    </section>
  );
}

function LimitScope({
  client,
  scope,
  refreshKey,
  onChanged,
}: {
  client: NonNullable<ReturnType<typeof useStudio>["client"]>;
  scope: Scope;
  refreshKey: number;
  onChanged?: () => void;
}) {
  const writable = useWritable();
  const t = useT();
  const { locale } = useLocale();
  const [policy, setPolicy] = useState<DailyLimitView | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [open, setOpen] = useState(false);
  const [limit, setLimit] = useState("");
  const [percent, setPercent] = useState("");
  const [reason, setReason] = useState("");
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [busy, setBusy] = useState(false);
  const [cursorBusy, setCursorBusy] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const send = useCallback(
    (input: ChangeInput & { idempotencyKey: string }) => client.changeDailyLimit(input),
    [client],
  );
  const changeCommand = useCommandIntent<ChangeInput, { revision: number }>(send);
  const number = (value: number | null) =>
    value === null ? t("noData") : new Intl.NumberFormat(locale).format(value);
  const load = useCallback(() => {
    let active = true;
    void client
      .dailyLimit(scope)
      .then((value) => {
        if (!active) return;
        setPolicy((current) => merged(current, value));
        setLoadError(false);
      })
      .catch((cause: unknown) => {
        if (!active) return;
        if (cause instanceof ApiClientError && cause.code === "project_unavailable") {
          setPolicy(null);
          setLoadError(false);
        } else setLoadError(true);
      });
    return () => {
      active = false;
    };
  }, [client, scope]);
  useEffect(() => load(), [load, refreshKey]);
  async function showMore() {
    if (!policy?.nextCursor || cursorBusy) return;
    setCursorBusy(true);
    try {
      const page = await client.dailyLimit(scope, policy.nextCursor);
      setPolicy((current) =>
        current
          ? { ...current, history: [...current.history, ...page.history], nextCursor: page.nextCursor }
          : page,
      );
    } catch {
      setLoadError(true);
    } finally {
      setCursorBusy(false);
    }
  }
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!policy || !writable || busy) return;
    const nextLimit = Number(limit);
    const nextPercent = Number(percent);
    if (
      !Number.isSafeInteger(nextLimit) ||
      nextLimit < 1 ||
      !Number.isInteger(nextPercent) ||
      nextPercent < 1 ||
      nextPercent > 100
    ) {
      setError(t("daily.invalid"));
      return;
    }
    if (!reason.trim()) {
      setError(t("daily.reasonRequired"));
      return;
    }
    const confirmed =
      confirmation?.limit === nextLimit &&
      confirmation.spent === policy.spent &&
      confirmation.held === policy.held;
    if (nextLimit < policy.spent + policy.held && !confirmed) {
      setError(t("daily.confirmRequired"));
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await changeCommand({
        projectId: scope,
        etag: policy.etag,
        revision: policy.revision,
        dayTokens: nextLimit,
        alertPercent: nextPercent,
        reason: reason.trim(),
      });
      if (result.kind === "recorded") {
        setOpen(false);
        setNotice(t("daily.saved"));
        setConfirmation(null);
        onChanged?.();
      } else if (result.kind === "stale") {
        setNotice(t("daily.stale"));
        setConfirmation(null);
        load();
      } else if (result.kind === "conflict") setError(t("daily.conflict"));
      else setError(t("daily.rejected"));
    } catch (cause) {
      setError(
        cause instanceof ApiClientError && cause.code !== "response_lost"
          ? t("daily.rejected")
          : t("daily.network"),
      );
    } finally {
      setBusy(false);
    }
  }
  if (loadError && !policy)
    return (
      <div className="mt-3">
        <p role="alert" className="text-sm">
          {t("daily.loadError")}
        </p>
        <Button variant="link" onClick={load}>
          {t("retry")}
        </Button>
      </div>
    );
  if (!policy) return null;
  const history = policy.history;
  return (
    <>
      <div className="mt-3 grid gap-2 text-sm sm:grid-cols-2">
        <p>
          {t("daily.limit")}: {number(policy.dayTokens)}{" "}
          {policy.dayTokensSource === "settings" && <span>· {t("daily.fromSettings")}</span>}
        </p>
        <p>
          {t("used")}: {number(policy.spent)}
        </p>
        <p>
          {t("held")}: {number(policy.held - policy.pending)}
        </p>
        <p>
          {t("awaiting")}: {number(policy.pending)}
        </p>
        <p>
          {t("daily.alertPercent")}: {number(policy.alertPercent)}%
        </p>
        <p>
          {t("daily.timezone")}: {policy.timezone}
        </p>
      </div>
      <Button
        className="mt-3"
        disabled={!writable}
        onClick={() => {
          setLimit(String(policy.dayTokens));
          setPercent(String(policy.alertPercent));
          setReason("");
          setConfirmation(null);
          setError("");
          setOpen(true);
        }}
      >
        {t("daily.change")}
      </Button>
      {open && (
        <form onSubmit={(event) => void submit(event)} className="mt-4 space-y-3 border-t border-border pt-4">
          <label className="block" htmlFor="daily-limit">
            {t("daily.newLimit")}
          </label>
          <Input
            id="daily-limit"
            type="number"
            min="1"
            step="1"
            value={limit}
            onChange={(event) => setLimit(event.target.value)}
          />
          <label className="block" htmlFor="daily-percent">
            {t("daily.alertPercent")}
          </label>
          <Input
            id="daily-percent"
            type="number"
            min="1"
            max="100"
            step="1"
            value={percent}
            onChange={(event) => setPercent(event.target.value)}
          />
          <label className="block" htmlFor="daily-reason">
            {t("daily.reason")}
          </label>
          <Input id="daily-reason" value={reason} onChange={(event) => setReason(event.target.value)} />
          {Number(limit) < policy.spent + policy.held && (
            <div className="space-y-2 rounded border border-warning p-3 text-sm">
              <p>
                {t("daily.lowerWarning", {
                  spent: number(policy.spent),
                  held: number(policy.held),
                  total: number(policy.spent + policy.held),
                })}
              </p>
              <label className="flex items-start gap-2">
                <Checkbox
                  className="mt-0.5 shrink-0"
                  checked={
                    confirmation?.limit === Number(limit) &&
                    confirmation.spent === policy.spent &&
                    confirmation.held === policy.held
                  }
                  onChange={(event) =>
                    setConfirmation(
                      event.target.checked
                        ? { limit: Number(limit), spent: policy.spent, held: policy.held }
                        : null,
                    )
                  }
                />
                {t("daily.confirmLower")}
              </label>
            </div>
          )}
          <p className="text-sm">{t("daily.manualRetry")}</p>
          {error && (
            <p role="alert" className="text-sm">
              {error}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={!writable || busy}>
              {t("daily.save")}
            </Button>
            <Button type="button" variant="secondary" onClick={() => setOpen(false)}>
              {t("daily.cancel")}
            </Button>
          </div>
        </form>
      )}
      {error && !open && (
        <p role="alert" className="mt-3 text-sm">
          {error}
        </p>
      )}
      {loadError && (
        <div className="mt-3">
          <p role="alert" className="text-sm">
            {t("daily.loadError")}
          </p>
          <Button variant="link" onClick={load}>
            {t("retry")}
          </Button>
        </div>
      )}
      {notice && (
        <p role="status" aria-live="polite" className="mt-3 text-sm">
          {notice}
        </p>
      )}
      <div className="mt-5 min-w-0">
        <h3 className="font-medium">{t("daily.history")}</h3>
        {history.length === 0 ? (
          <p className="mt-2 text-sm">{t("noData")}</p>
        ) : (
          <ul className="mt-2 space-y-2 text-sm">
            {history.map((item, index) => {
              const before = history[index + 1]?.dayTokens;
              const beforeLabel =
                before == null ? (
                  policy.nextCursor ? (
                    <span aria-label={t("daily.olderEntry")}>…</span>
                  ) : (
                    t("daily.fromSettings")
                  )
                ) : (
                  number(before)
                );
              const when = new Intl.DateTimeFormat(locale, {
                dateStyle: "medium",
                timeStyle: "short",
                timeZone: policy.timezone,
              }).format(new Date(item.time));
              return (
                <li
                  key={`${item.revision}-${item.time}`}
                  className="break-words rounded border border-border p-3"
                >
                  {when} · {beforeLabel} → {number(item.dayTokens)} · {number(item.alertPercent)}% ·{" "}
                  {item.actorName} · {item.reason}
                </li>
              );
            })}
          </ul>
        )}
        {policy.nextCursor && (
          <Button variant="link" disabled={cursorBusy} onClick={() => void showMore()}>
            {t("daily.showMore")}
          </Button>
        )}
      </div>
    </>
  );
}
