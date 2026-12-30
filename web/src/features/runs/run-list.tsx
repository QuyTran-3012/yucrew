"use client";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";
import Link from "next/link";
import { AsyncState } from "@/components/async-state";
import { PageHeader } from "@/components/page-header";
import { LiveStatusBadge } from "@/components/live";
import { formatRelativeTime, formatTokens } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import { requestUsage, stepProgress } from "./usage";
import { useManagerQuestions } from "@/lib/use-manager-questions";

export function RunList() {
  const { snapshot, status, refresh, lastSyncedAt, projectId } = useStudio();
  const { locale } = useLocale();
  const t = useT();
  const questions = useManagerQuestions();
  return (
    <div className="space-y-6">
      <PageHeader title={t("runs.title")} description={t("runs.description")} />
      <AsyncState status={status} onRetry={() => void refresh()} lastSyncedAt={lastSyncedAt}>
        <div
          role="region"
          aria-label={t("runs.title")}
          tabIndex={0}
          className="overflow-x-auto rounded-xl border border-border bg-card"
        >
          <Table stacked className="w-full text-left text-sm">
            <thead role="rowgroup">
              <TableRow>
                {(
                  ["runs.request", "runs.progress", "runs.status", "runs.activity", "runs.tokens"] as const
                ).map((key) => (
                  <TableHead
                    scope="col"
                    className={`px-4 py-3 text-xs font-normal text-muted-foreground ${key === "runs.tokens" ? "text-right" : ""}`}
                    key={key}
                  >
                    {t(key)}
                  </TableHead>
                ))}
              </TableRow>
            </thead>
            <tbody role="rowgroup">
              {snapshot?.requests
                .filter((r) => snapshot.stageRuns.some((run) => run.data.request_id === r.data.request_id))
                .map((r) => {
                  const total = requestUsage(snapshot, r.data.request_id);
                  const step = stepProgress(r);
                  return (
                    <TableRow className="border-t border-border" key={r.data.key}>
                      <TableCell className="px-4 py-3">
                        <Link
                          className="block font-semibold text-foreground no-underline hover:text-link"
                          href={`/runs/${encodeURIComponent(r.data.key)}`}
                        >
                          {r.title}
                          <span className="block text-xs font-normal text-muted-foreground">
                            {r.data.key}
                          </span>
                        </Link>
                      </TableCell>
                      <TableCell label={t("runs.progress")} className="px-4 py-3">
                        {t("runs.step")} {step.current} {t("runs.of")} {step.total}
                        <div
                          aria-hidden="true"
                          className="mt-1 h-1 w-32 max-w-full overflow-hidden rounded-full bg-secondary"
                        >
                          <div
                            className="h-full rounded-full bg-brand"
                            style={{
                              width: `${(step.current / step.total) * 100}%`,
                            }}
                          />
                        </div>
                      </TableCell>
                      <TableCell label={t("runs.status")} className="px-4 py-3">
                        <LiveStatusBadge
                          code={
                            questions.some(
                              (item) => item.projectId === projectId && item.requestId === r.data.request_id,
                            )
                              ? "waiting_answer"
                              : r.data.status
                          }
                        />
                      </TableCell>
                      <TableCell
                        label={t("runs.activity")}
                        className="whitespace-nowrap px-4 py-3 text-muted-foreground"
                      >
                        <time dateTime={r.updatedAt} title={new Date(r.updatedAt).toLocaleString(locale)}>
                          {formatRelativeTime(r.updatedAt, locale)}
                        </time>
                      </TableCell>
                      <TableCell
                        label={t("runs.tokens")}
                        className="whitespace-nowrap px-4 py-3 text-right tabular-nums"
                      >
                        {total.partial && total.used !== null ? `${t("runs.atLeast")} ` : ""}
                        {formatTokens(total.used, locale)}
                      </TableCell>
                    </TableRow>
                  );
                })}
            </tbody>
          </Table>
        </div>
      </AsyncState>
    </div>
  );
}
