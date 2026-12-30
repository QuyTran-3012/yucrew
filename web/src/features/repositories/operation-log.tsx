"use client";
import type { RepositoryOperationView } from "@/lib/studio-client";
import { useLocale, useT } from "@/lib/i18n/provider";
import { codeLabel } from "@/lib/code-labels";
import { formatDateTime } from "@/lib/format";
import { StatusBadge } from "@/components/status-badge";
import { Card } from "@/components/ui/card";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
export function OperationLog({ operations }: { operations: RepositoryOperationView[] }) {
  const t = useT();
  const { locale } = useLocale();
  return (
    <Card className="min-w-0 space-y-4 rounded-[14px] p-5">
      <h2 className="text-base font-semibold">{t("repositories.operationLog")}</h2>
      {!operations.length ? (
        <p className="text-sm text-muted-foreground">{t("repositories.noOperations")}</p>
      ) : (
        <div
          role="region"
          aria-label={t("repositories.operationLog")}
          tabIndex={0}
          className="overflow-x-auto [&>div]:overflow-visible focus-visible:outline-3 focus-visible:outline-ring"
        >
          <Table stacked className="min-w-[560px] text-left">
            <thead role="rowgroup">
              <TableRow>
                <TableHead className="p-3">{t("repositories.actions")}</TableHead>
                <TableHead className="p-3">{t("repositories.started")}</TableHead>
                <TableHead className="p-3">{t("repositories.result")}</TableHead>
              </TableRow>
            </thead>
            <tbody role="rowgroup">
              {operations.map((operation) => (
                <TableRow key={operation.data.operation_id}>
                  <TableCell className="p-3 align-top">
                    {t(
                      operation.data.action === "check-access"
                        ? "repositories.check"
                        : operation.data.action === "clone"
                          ? "repositories.clone"
                          : operation.data.action === "sync"
                            ? "repositories.sync"
                            : operation.data.action === "disable"
                              ? "repositories.disable"
                              : operation.data.action === "enable"
                                ? "repositories.enable"
                                : "repositories.archive",
                    )}
                  </TableCell>
                  <TableCell label={t("repositories.started")} className="p-3 align-top text-xs">
                    <time dateTime={operation.startedAt}>
                      {formatDateTime(
                        operation.startedAt,
                        locale,
                        Intl.DateTimeFormat().resolvedOptions().timeZone,
                      )}
                    </time>
                    <p className="mt-2 text-muted-foreground">
                      {t("repositories.finished")}:{" "}
                      {formatDateTime(
                        operation.finishedAt,
                        locale,
                        Intl.DateTimeFormat().resolvedOptions().timeZone,
                      )}
                    </p>
                  </TableCell>
                  <TableCell label={t("repositories.result")} className="space-y-2 p-3 align-top">
                    <StatusBadge code={operation.data.status} />
                    <p className="text-xs">
                      {t(
                        operation.retryEligible
                          ? "repositories.retryEligible"
                          : "repositories.notRetryEligible",
                      )}
                    </p>
                    {operation.data.error_code === "network_failed" ? (
                      <p className="text-xs text-danger">{t("repositories.networkFailed")}</p>
                    ) : (
                      operation.data.error_code && (
                        <p className="text-xs text-danger">{codeLabel(operation.data.error_code, locale)}</p>
                      )
                    )}
                    <p className="text-xs text-muted-foreground">
                      {t(operation.data.trace_id ? "repositories.trace" : "repositories.traceMissing")}
                    </p>
                  </TableCell>
                </TableRow>
              ))}
            </tbody>
          </Table>
        </div>
      )}
    </Card>
  );
}
