"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import type { RepositoryBinding } from "@/generated/contracts";
import { useLocale, useT } from "@/lib/i18n/provider";
import { formatDateTime, formatRelativeTime, shortSha } from "@/lib/format";
import { useStudio } from "@/lib/studio-provider";
import { AsyncState, WritableScope } from "@/components/async-state";
import { PageHeader } from "@/components/page-header";
import { StatusBadge } from "@/components/status-badge";
import { Card } from "@/components/ui/card";
import { Button, buttonVariants } from "@/components/ui/button";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { AddRepository } from "./add-repository";

type ProjectResult = {
  projectId: string;
  name: string;
  items: RepositoryBinding[];
  runningRequests: number;
  failed: boolean;
};

export function RepositoryList() {
  const { client, projects, status, lastSyncedAt } = useStudio();
  const t = useT();
  const { locale } = useLocale();
  const [rows, setRows] = useState<ProjectResult[] | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    const subscriptions: (() => void)[] = [];
    if (!client) return;
    void Promise.all(
      projects.map(async (project): Promise<ProjectResult> => {
        try {
          const [{ items }, snapshot] = await Promise.all([
            client.listRepositories(project.projectId),
            client.snapshot(project.projectId),
          ]);
          return {
            ...project,
            items,
            runningRequests: snapshot.requests.filter((request) => request.data.status === "running").length,
            failed: false,
          };
        } catch {
          return { ...project, items: [], runningRequests: 0, failed: true };
        }
      }),
    ).then((values) => {
      if (live) setRows(values);
    });
    for (const project of projects)
      void client.snapshot(project.projectId).then(
        (snapshot) => {
          if (!live) return;
          subscriptions.push(
            client.subscribe(project.projectId, snapshot.streamSeq, () => {
              void Promise.all([
                client.listRepositories(project.projectId),
                client.snapshot(project.projectId),
              ]).then(
                ([{ items }, latest]) => {
                  if (live)
                    setRows(
                      (current) =>
                        current?.map((row) =>
                          row.projectId === project.projectId
                            ? {
                                ...row,
                                items,
                                runningRequests: latest.requests.filter(
                                  (request) => request.data.status === "running",
                                ).length,
                                failed: false,
                              }
                            : row,
                        ) ?? null,
                    );
                },
                () => {
                  if (live)
                    setRows(
                      (current) =>
                        current?.map((row) =>
                          row.projectId === project.projectId ? { ...row, failed: true } : row,
                        ) ?? null,
                    );
                },
              );
            }),
          );
        },
        () => {},
      );
    return () => {
      live = false;
      subscriptions.forEach((unsubscribe) => unsubscribe());
    };
  }, [client, projects, attempt]);

  const refresh = () => setAttempt((value) => value + 1);
  const state =
    status === "loading" || (!client && status === "error") || status === "offline" || status === "stale"
      ? status
      : rows === null
        ? "loading"
        : "ready";
  const loadedRows = rows?.filter((project) => !project.failed) ?? [];
  const registered = loadedRows.reduce((total, project) => total + project.items.length, 0);
  const ready = loadedRows.reduce(
    (total, project) => total + project.items.filter((repository) => repository.status === "ready").length,
    0,
  );
  const running = loadedRows.reduce((total, project) => total + project.runningRequests, 0);
  const failedCount = rows?.filter((project) => project.failed).length ?? 0;
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader
        title={t("repositories.title")}
        description={t("repositories.description")}
        actions={
          <WritableScope writable={state === "ready"}>
            <Link href="/projects/new" className={buttonVariants({ variant: "outline" })}>
              {t("repositories.newProject")}
            </Link>
            <AddRepository
              projects={loadedRows.filter((project) => !project.items.length)}
              onAdded={refresh}
            />
          </WritableScope>
        }
      />
      <AsyncState status={state} onRetry={refresh} lastSyncedAt={lastSyncedAt}>
        <Card className="min-w-0 space-y-2 rounded-[14px] p-5">
          <h2 className="text-base font-semibold">{t("repositories.scope")}</h2>
          <p className="text-sm leading-6 text-muted-foreground">{t("repositories.scopeHelp")}</p>
        </Card>
        <div className="grid min-w-0 gap-4 sm:grid-cols-3">
          <SummaryCard
            label={t("repositories.registered")}
            value={registered}
            note={failedCount ? t("repositories.loadedWithFailures", { count: failedCount }) : undefined}
          />
          <SummaryCard
            label={t("repositories.clonesReady")}
            value={ready}
            note={failedCount ? t("repositories.loadedWithFailures", { count: failedCount }) : undefined}
          />
          <SummaryCard
            label={t("repositories.requestsRunning")}
            value={running}
            note={failedCount ? t("repositories.loadedWithFailures", { count: failedCount }) : undefined}
          />
        </div>
        <Card className="min-w-0 space-y-4 rounded-[14px] p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-base font-semibold">{t("repositories.workspaceTable")}</h2>
            <span className="text-xs text-muted-foreground">{t("repositories.tableNote")}</span>
          </div>
          {!rows?.length && <p>{t("repositories.noProjects")}</p>}
          {rows?.some((project) => project.failed) && (
            <ul className="space-y-2">
              {rows
                .filter((project) => project.failed)
                .map((project) => (
                  <li
                    key={project.projectId}
                    className="rounded border border-warning bg-warning-surface p-3 text-sm"
                  >
                    <p role="status">{t("repositories.loadError", { project: project.name })}</p>
                    <Button variant="outline" onClick={refresh} className="mt-3">
                      {t("repositories.retry")}
                    </Button>
                  </li>
                ))}
            </ul>
          )}
          <div
            role="region"
            aria-label={t("repositories.title")}
            tabIndex={0}
            className="min-w-0 overflow-x-auto [&>div]:overflow-visible focus-visible:outline-3 focus-visible:outline-ring"
          >
            <Table stacked className="min-w-[780px] text-left">
              <thead role="rowgroup">
                <TableRow className="h-11">
                  <TableHead className="p-3 text-xs font-normal text-muted-foreground">
                    {t("repositories.project")}
                  </TableHead>
                  <TableHead className="p-3 text-xs font-normal text-muted-foreground">
                    {t("repositories.branch")}
                  </TableHead>
                  <TableHead className="p-3 text-xs font-normal text-muted-foreground">
                    {t("repositories.permissions")}
                  </TableHead>
                  <TableHead className="p-3 text-xs font-normal text-muted-foreground">
                    {t("repositories.status")}
                  </TableHead>
                  <TableHead className="p-3 text-xs font-normal text-muted-foreground">
                    <span className="sr-only">{t("repositories.manage")}</span>
                  </TableHead>
                </TableRow>
              </thead>
              <tbody role="rowgroup">
                {loadedRows.map((project) =>
                  project.items.length ? (
                    project.items.map((repository) => (
                      <RepositoryRow
                        key={repository.repository_id}
                        project={project}
                        repository={repository}
                        locale={locale}
                      />
                    ))
                  ) : (
                    <TableRow key={project.projectId} className="h-16">
                      <TableCell className="p-3 font-semibold">{project.name}</TableCell>
                      <TableCell
                        label={t("repositories.branch")}
                        colSpan={3}
                        className="p-3 text-muted-foreground"
                      >
                        {t("repositories.noBinding")}
                      </TableCell>
                      <TableCell label={t("repositories.manage")} className="p-3">
                        {t("noData")}
                      </TableCell>
                    </TableRow>
                  ),
                )}
              </tbody>
            </Table>
          </div>
        </Card>
      </AsyncState>
    </div>
  );
}

function SummaryCard({ label, value, note }: { label: string; value: number; note?: string }) {
  return (
    <Card className="min-w-0 space-y-2 rounded-[14px] p-5">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="text-2xl font-semibold tabular-nums">{value}</p>
      {note && <p className="text-xs text-warning">{note}</p>}
    </Card>
  );
}

function RepositoryRow({
  project,
  repository,
  locale,
}: {
  project: ProjectResult;
  repository: RepositoryBinding;
  locale: "en" | "vi";
}) {
  const t = useT();
  const permissions = [
    ["repositories.readShort", repository.permissions.can_read, "read"],
    ["repositories.pushShort", repository.permissions.can_push, "push"],
    ["repositories.prShort", repository.permissions.can_open_pr, "pr"],
  ] as const;
  const checkedAt = formatRelativeTime(repository.checked_at ?? null, locale);
  const absolute = formatDateTime(
    repository.checked_at ?? null,
    locale,
    Intl.DateTimeFormat().resolvedOptions().timeZone,
  );
  return (
    <TableRow className="h-16">
      <TableCell className="max-w-80 p-3 align-middle">
        <p className="font-semibold">{project.name}</p>
        <p className="mt-1 wrap-anywhere text-xs text-muted-foreground">{repository.url}</p>
      </TableCell>
      <TableCell label={t("repositories.branch")} className="p-3 align-middle">
        <p>{repository.default_branch}</p>
        <p className="mt-1 font-mono text-xs text-muted-foreground">
          {repository.remote_sha ? shortSha(repository.remote_sha) : t("repositories.notFetched")}
        </p>
      </TableCell>
      <TableCell label={t("repositories.permissions")} className="p-3 align-middle">
        <div className="text-sm [overflow-wrap:anywhere]">
          {permissions.map(([label, value, key], index) => (
            <span key={key}>
              <span
                aria-label={`${t(label)}: ${value === true ? t("repositories.yes") : value === false ? t("repositories.no") : t("repositories.notChecked")}`}
              >
                {t(label)} {value === true ? "✓" : value === false ? "—" : t("repositories.notChecked")}
              </span>
              {index < permissions.length - 1 ? " · " : ""}
            </span>
          ))}
        </div>
        <time
          className="mt-1 block text-xs text-muted-foreground"
          dateTime={repository.checked_at ?? undefined}
          title={absolute}
        >
          {checkedAt}
        </time>
      </TableCell>
      <TableCell label={t("repositories.status")} className="p-3 align-middle">
        <StatusBadge code={repository.status} />
        <p className="mt-1 text-xs text-muted-foreground">
          {t("repositories.requestCount", { count: project.runningRequests })}
        </p>
      </TableCell>
      <TableCell label={t("repositories.manage")} className="p-3 text-right align-middle">
        <Link
          href={`/workspace/repositories/${encodeURIComponent(repository.repository_id)}?project=${encodeURIComponent(project.projectId)}`}
          aria-label={t("repositories.manageNamed", { project: project.name })}
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          {t("repositories.manage")}
        </Link>
      </TableCell>
    </TableRow>
  );
}
