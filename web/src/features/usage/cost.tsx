"use client";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";

import { Button } from "@/components/ui/button";
import { Select, SelectField } from "@/components/ui/select";
import Link from "next/link";
import { Reconciliation } from "./reconciliation";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { CostCalls } from "./cost-calls";
import { AsyncState, WritableScope } from "@/components/async-state";
import { PageTabs } from "@/components/page-tabs";
import { PageHeader } from "@/components/page-header";
import { TokenMeter } from "@/components/token-meter";
import { useStudio } from "@/lib/studio-provider";
import { isApiError } from "@/lib/api/errors";
import { useLocale, useT } from "@/lib/i18n/provider";
import { stageLabel } from "@/lib/registry";
import type { UsageGroup, UsageSummary, UsageBudget } from "@/lib/studio-client";
import { DailyLimits } from "./daily-limits";

type Range = "today" | "week" | "month" | "all";
const projectGroups: UsageGroup[] = ["stage", "task", "request", "model", "day", "cli", "provider"];
// Giống danh sách mà API nhận cho màn toàn cục.
const allGroups: UsageGroup[] = ["project", "model", "day", "cli", "provider"];
const ranges: Range[] = ["today", "week", "month", "all"];
function query() {
  const q = new URLSearchParams(window.location.search);
  const scope: "all" | "project" = q.get("scope") === "all" ? "all" : "project";
  const by = q.get("by") as UsageGroup;
  const range = q.get("range") as Range;
  const groups = scope === "all" ? allGroups : projectGroups;
  return {
    scope,
    by: groups.includes(by) ? by : groups[0],
    range: ranges.includes(range) ? range : ("week" as const),
  };
}
function dates(range: Range, clock?: string, timezone = Intl.DateTimeFormat().resolvedOptions().timeZone) {
  if (range === "all") return {};
  const now = clock ? new Date(clock) : new Date();
  const localDay = new Intl.DateTimeFormat("en-CA", {
    timeZone: timezone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(now);
  const date = new Date(`${localDay}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() - (range === "week" ? 6 : range === "month" ? 29 : 0));
  return { from: date.toISOString().slice(0, 10), to: localDay };
}
function MergedCost({
  merged,
  number,
}: {
  merged: UsageSummary["merged"];
  number: (value: number | null) => string;
}) {
  const t = useT();
  const value = number(merged.perRequest);
  return (
    <section className="rounded-xl border border-border bg-card p-5">
      <h2>{t("cost.merged")}</h2>
      {merged.requests === 0 ? (
        <p className="text-muted-foreground">{t("cost.mergedNone")}</p>
      ) : (
        <>
          <p className="text-3xl font-semibold">
            {merged.perRequest !== null && merged.missingCalls > 0
              ? t("cost.mergedAtLeast", { value })
              : value}
          </p>
          <p>
            {t("cost.mergedCount", { count: merged.requests })}
            {merged.missingCalls > 0 && <> {t("cost.missingCount", { count: merged.missingCalls })}.</>}
          </p>
        </>
      )}
    </section>
  );
}

export function Cost() {
  const { client, projectId, projects, setProject, snapshot, status, lastSyncedAt, refresh } = useStudio();
  const { locale } = useLocale();
  const t = useT();
  const [selection, setSelection] = useState<{ by: UsageGroup; range: Range; scope: "project" | "all" }>({
    by: "stage",
    range: "week",
    scope: "project",
  });
  const [opened, setOpened] = useState<{ key: string; selectionKey: string; projectId: string } | null>(null);
  const [loaded, setResult] = useState<{
    projectId: string;
    selectionKey: string;
    summary: UsageSummary;
    today: UsageSummary;
    budget: UsageBudget;
  } | null>(null);
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const countKey = `${projectId}:${selection.scope}`;
  const [countResult, setCountResult] = useState<{ key: string; count: number | null } | null>(null);
  const setOpenCount = useCallback(
    (count: number | null) => setCountResult({ key: countKey, count }),
    [countKey],
  );
  const openCount = countResult?.key === countKey ? countResult.count : null;
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const [allScopeDenied, setAllScopeDenied] = useState(false);
  const [timezone, setTimezone] = useState<{ projectId: string; value: string } | null>(null);
  const answerTimezone = timezone?.projectId === projectId ? timezone.value : undefined;
  const selectionKey = `${selection.scope}:${selection.by}:${selection.range}`;
  const openedKey =
    opened?.projectId === projectId && opened.selectionKey === selectionKey ? opened.key : null;
  useEffect(() => {
    const update = () => {
      const next = query();
      setOpened(null);
      const params = new URLSearchParams(window.location.search);
      if (params.get("by") !== next.by) {
        params.set("by", next.by);
        window.history.replaceState(null, "", `${window.location.pathname}?${params}${window.location.hash}`);
      }
      setSelection(next);
    };
    update();
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  useEffect(() => {
    if (!client || !projectId) return;
    let live = true;
    const timer = setTimeout(() => {
      const summaryCall =
        selection.scope === "all"
          ? client.allUsageSummary({
              by: selection.by,
              ...(answerTimezone ? dates(selection.range, client.now?.(), answerTimezone) : {}),
            })
          : client.usageSummary(projectId, {
              by: selection.by,
              ...(answerTimezone ? dates(selection.range, client.now?.(), answerTimezone) : {}),
            });
      void summaryCall
        .then(async (summary) => {
          if (!answerTimezone && selection.range !== "all") {
            if (live) setTimezone({ projectId, value: summary.timezone });
            return;
          }
          const [today, budget] = await Promise.all([
            client.usageSummary(projectId, {
              by: "day",
              ...dates("today", client.now?.(), summary.timezone),
            }),
            client.budget(projectId),
          ]);
          if (live) {
            setResult({ projectId, selectionKey, summary, today, budget });
            setFailed(false);
          }
        })
        .catch((error: unknown) => {
          if (!live) return;
          if (selection.scope === "all" && isApiError(error, "all_projects_unavailable")) {
            setAllScopeDenied(true);
            setSelection((current) => ({
              ...current,
              scope: "project",
              by: current.by === "project" ? "stage" : current.by,
            }));
            const params = new URLSearchParams(window.location.search);
            params.set("scope", "project");
            if (params.get("by") === "project") params.set("by", "stage");
            window.history.replaceState(
              null,
              "",
              `${window.location.pathname}?${params}${window.location.hash}`,
            );
          } else setFailed(true);
        });
    }, 0);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [answerTimezone, client, projectId, selection, selectionKey, retry]);
  useEffect(() => {
    if (!snapshot) return;
    if (refreshTimer.current !== null) return;
    refreshTimer.current = setTimeout(() => {
      refreshTimer.current = null;
      setRetry((n) => n + 1);
    }, 5000);
  }, [snapshot]);
  useEffect(
    () => () => {
      if (refreshTimer.current !== null) clearTimeout(refreshTimer.current);
    },
    [],
  );
  const change = (name: "by" | "range" | "scope", value: string) => {
    const params = new URLSearchParams(window.location.search);
    params.set(name, value);
    window.history.pushState(null, "", `${window.location.pathname}?${params}${window.location.hash}`);
    const next = query();
    setOpened(null);
    if (params.get("by") !== null && params.get("by") !== next.by) {
      params.set("by", next.by);
      window.history.replaceState(null, "", `${window.location.pathname}?${params}${window.location.hash}`);
    }
    setSelection(next);
  };
  const number = (n: number | null) =>
    n == null ? t("cost.unknown") : new Intl.NumberFormat(locale).format(n);
  const result = loaded?.projectId === projectId && loaded.selectionKey === selectionKey ? loaded : null;
  const state =
    status === "loading" || !client
      ? status
      : failed
        ? result
          ? "stale"
          : "error"
        : !result
          ? "loading"
          : status === "stale" || status === "offline"
            ? status
            : result.summary.items.length
              ? "ready"
              : "empty";
  const retryNow = () => {
    setRetry((n) => n + 1);
    void refresh();
  };
  const groups = selection.scope === "all" ? allGroups : projectGroups;
  const rows = result ? [...result.summary.items, result.summary.total] : [];
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader title={t("cost")} />
      <PageTabs
        label={t("cost")}
        tabs={[
          {
            id: "usage",
            label: locale === "vi" ? "Ngân sách và sử dụng" : "Budget and usage",
            content: (
              <AsyncState
                status={state === "empty" ? "ready" : state}
                onRetry={retryNow}
                lastSyncedAt={lastSyncedAt}
              >
                {result && (
                  <div className="space-y-6">
                    {allScopeDenied && <p role="status">{t("cost.ownerAllProjects")}</p>}
                    <section className="rounded-xl border border-border bg-card p-5">
                      <h2>{t("cost.known")}</h2>
                      <p className="text-3xl font-semibold">{number(result.today.total.spent)}</p>
                      <p>
                        {t("cost.coverage", {
                          missing: result.today.total.missingCalls,
                          calls: result.today.total.calls,
                        })}
                      </p>
                      {result.budget.funds
                        .filter((f) => f.scope === "project_day" || f.scope === "global_day")
                        .map((f) => (
                          <div key={f.scope} className="mt-4">
                            <h3>{t(f.scope === "project_day" ? "cost.projectFund" : "cost.globalFund")}</h3>
                            {f.limit === null ? (
                              <p>
                                {number(f.spent)} / {t("cost.unknown")} · {t("held")}:{" "}
                                {number(f.held - f.pending)} · {t("awaiting")}: {number(f.pending)}
                              </p>
                            ) : (
                              <TokenMeter
                                used={f.spent}
                                limit={f.limit}
                                held={f.held - f.pending}
                                awaiting={f.pending}
                                scope={f.period ?? t("cost.unknown")}
                              />
                            )}
                          </div>
                        ))}
                    </section>
                    <DailyLimits
                      projectId={projectId}
                      refreshKey={retry}
                      onChanged={() => setRetry((n) => n + 1)}
                    />
                    <div className="flex flex-wrap gap-4">
                      <SelectField label={t("cost.scope")} layout="inline">
                        <Select
                          aria-label={t("cost.scope")}
                          value={selection.scope}
                          onChange={(e) => change("scope", e.target.value)}
                        >
                          <option value="project">{t("cost.thisProject")}</option>
                          <option value="all">{t("cost.allProjects")}</option>
                        </Select>
                      </SelectField>
                      <SelectField label={t("cost.group")} layout="inline">
                        <Select value={selection.by} onChange={(e) => change("by", e.target.value)}>
                          {groups.map((g) => (
                            <option key={g} value={g}>
                              {t(`cost.${g}`)}
                            </option>
                          ))}
                        </Select>
                      </SelectField>
                      <SelectField label={t("cost.range")} layout="inline">
                        <Select value={selection.range} onChange={(e) => change("range", e.target.value)}>
                          {ranges.map((r) => (
                            <option key={r} value={r}>
                              {t(`cost.${r}`)}
                            </option>
                          ))}
                        </Select>
                      </SelectField>
                    </div>
                    <MergedCost merged={result.summary.merged} number={number} />
                    {state === "empty" ? (
                      <AsyncState status="empty" />
                    ) : (
                      <div className="relative max-w-full overflow-x-auto rounded-xl border border-border bg-card">
                        <Table stacked className="w-full text-left text-sm">
                          <thead role="rowgroup">
                            <TableRow className="h-auto border-b-0">
                              {[
                                selection.by,
                                "calls",
                                "tokens",
                                "input",
                                "cache",
                                "output",
                                "failed",
                                "repair",
                                "estimate",
                                "missing",
                              ].map((k) => (
                                <TableHead
                                  className={`p-3 text-xs font-normal text-muted-foreground ${k === selection.by ? "" : "text-right"}`}
                                  key={k}
                                >
                                  {t(`cost.${k}` as Parameters<typeof t>[0])}
                                </TableHead>
                              ))}
                            </TableRow>
                          </thead>
                          <tbody role="rowgroup">
                            {rows.map((row, i) => {
                              const total = i === rows.length - 1;
                              const request = snapshot?.requests.find((r) => r.data.request_id === row.key);
                              const askManager = row.key === "ask-manager" || row.label === "Ask Manager";
                              const name = total
                                ? t("cost.total")
                                : askManager
                                  ? "Ask Manager"
                                  : row.key === "manager"
                                    ? locale === "vi"
                                      ? "Manager xử lý lỗi"
                                      : "Manager fixing errors"
                                    : selection.by === "stage"
                                      ? row.key
                                        ? stageLabel(row.key, locale)
                                        : t("cost.unknown")
                                      : (row.label ?? t("cost.unknown"));
                              const project =
                                selection.scope === "all" && row.key
                                  ? projects.find((p) => p.projectId === row.key)
                                  : undefined;
                              const canOpen = !total && selection.scope === "project";
                              const callKey = row.key ?? "";
                              const expanded = canOpen && openedKey === callKey;
                              return (
                                <Fragment key={`${row.key ?? "unknown"}-${i}`}>
                                  <TableRow
                                    key={i}
                                    className={`h-auto border-b-0 border-t border-border ${total ? "bg-muted font-semibold" : ""}`}
                                  >
                                    <TableHead scope="row" className="p-3 text-left">
                                      <span className="line-clamp-2 max-w-48" title={name}>
                                        {selection.scope === "all" &&
                                        selection.by === "project" &&
                                        project ? (
                                          <Button
                                            variant="link"
                                            type="button"
                                            onClick={() => {
                                              setOpened(null);
                                              setProject(project.projectId);
                                              const params = new URLSearchParams(window.location.search);
                                              params.set("scope", "project");
                                              params.set("by", "stage");
                                              window.history.pushState(
                                                null,
                                                "",
                                                `${window.location.pathname}?${params}${window.location.hash}`,
                                              );
                                              setSelection({ ...selection, scope: "project", by: "stage" });
                                            }}
                                            className="underline"
                                          >
                                            {name}
                                          </Button>
                                        ) : selection.by === "request" && request && !total ? (
                                          <span className="inline-flex gap-2">
                                            <Button
                                              variant="link"
                                              type="button"
                                              className="underline"
                                              aria-expanded={expanded}
                                              onClick={() =>
                                                setOpened(
                                                  expanded ? null : { key: callKey, selectionKey, projectId },
                                                )
                                              }
                                            >
                                              {name}
                                            </Button>
                                            <Link
                                              href={`/runs/${encodeURIComponent(request.data.key)}`}
                                              className="underline"
                                            >
                                              {t("cost.openRun")}
                                            </Link>
                                          </span>
                                        ) : canOpen ? (
                                          <Button
                                            variant="link"
                                            type="button"
                                            aria-expanded={expanded}
                                            onClick={() =>
                                              setOpened(
                                                expanded ? null : { key: callKey, selectionKey, projectId },
                                              )
                                            }
                                            className="max-w-48 justify-start whitespace-normal text-left underline decoration-dotted underline-offset-4"
                                          >
                                            {name}
                                          </Button>
                                        ) : (
                                          name
                                        )}
                                      </span>
                                    </TableHead>
                                    <TableCell
                                      label={t("cost.calls")}
                                      className="p-3 text-right tabular-nums"
                                    >
                                      {number(row.calls)}
                                    </TableCell>
                                    <TableCell
                                      label={t("cost.tokens")}
                                      className="relative p-3 text-right tabular-nums"
                                    >
                                      {number(row.spent)}
                                      {!total && (
                                        <span
                                          aria-hidden
                                          className="absolute right-3 bottom-2 flex h-0.5 w-16 justify-end"
                                        >
                                          <span
                                            className="bg-brand"
                                            style={{
                                              width: `${result.summary.total.spent && row.spent != null ? Math.min(100, (row.spent / result.summary.total.spent) * 100) : 0}%`,
                                            }}
                                          />
                                        </span>
                                      )}
                                    </TableCell>
                                    {[
                                      row.input,
                                      row.cacheRead,
                                      row.output,
                                      row.failedTokens,
                                      row.repairTokens,
                                    ].map((v, j) => (
                                      <TableCell
                                        key={j}
                                        label={t(
                                          (
                                            [
                                              "cost.input",
                                              "cost.cache",
                                              "cost.output",
                                              "cost.failed",
                                              "cost.repair",
                                            ] as const
                                          )[j],
                                        )}
                                        className="p-3 text-right tabular-nums"
                                      >
                                        {number(v)}
                                      </TableCell>
                                    ))}
                                    <TableCell
                                      label={t("cost.estimate")}
                                      className="p-3 text-right tabular-nums"
                                    >
                                      {Object.entries(row.cost).map(([currency, amount]) => (
                                        <div key={currency}>
                                          {amount} {currency}
                                        </div>
                                      ))}
                                      {row.unpricedCalls > 0
                                        ? Object.keys(row.cost).length
                                          ? t("cost.unpricedCount", { count: row.unpricedCalls })
                                          : t("cost.noPrice")
                                        : null}
                                    </TableCell>
                                    <TableCell
                                      label={t("cost.missing")}
                                      className="p-3 text-right tabular-nums"
                                    >
                                      {row.missingCalls > 0 && (
                                        <>
                                          <span aria-hidden="true">⚠ </span>
                                          <span className="sr-only">
                                            {t("cost.missingCount", { count: row.missingCalls })}:{" "}
                                          </span>
                                        </>
                                      )}
                                      {number(row.missingCalls)}
                                    </TableCell>
                                  </TableRow>
                                  {expanded && selection.scope === "project" && (
                                    <TableRow className="h-auto border-b-0">
                                      <TableCell colSpan={10} className="p-3">
                                        <div className="sticky left-3 max-w-[calc(100vw-9rem)]">
                                          {client && (
                                            <CostCalls
                                              key={`${projectId}:${selection.by}:${selection.range}:${callKey}`}
                                              client={client}
                                              projectId={projectId}
                                              by={selection.by}
                                              keyValue={callKey}
                                              {...dates(
                                                selection.range,
                                                client.now?.(),
                                                result.summary.timezone,
                                              )}
                                              timezone={result.summary.timezone}
                                            />
                                          )}
                                        </div>
                                      </TableCell>
                                    </TableRow>
                                  )}
                                </Fragment>
                              );
                            })}
                          </tbody>
                        </Table>
                      </div>
                    )}
                  </div>
                )}
              </AsyncState>
            ),
          },
          {
            id: "reconciliation",
            label: locale === "vi" ? "Đối soát" : "Reconciliation",
            attention:
              result && openCount
                ? {
                    count: openCount,
                    label: locale === "vi" ? "khoản chờ đối soát" : "waiting for reconciliation",
                  }
                : undefined,
            content: result ? (
              <WritableScope writable={state === "ready" || state === "empty"}>
                {openCount === 0 && (
                  <p>
                    {locale === "vi"
                      ? "Không có khoản nào chờ đối soát."
                      : "Nothing is waiting for reconciliation."}
                  </p>
                )}
                <Reconciliation
                  key={projectId}
                  snapshot={snapshot}
                  refreshKey={retry}
                  all={selection.scope === "all"}
                  onOpenCount={setOpenCount}
                  onChanged={() => setRetry((n) => n + 1)}
                />
              </WritableScope>
            ) : (
              <AsyncState
                status={state === "empty" ? "ready" : state}
                onRetry={retryNow}
                lastSyncedAt={lastSyncedAt}
              />
            ),
          },
        ]}
      />
    </div>
  );
}
