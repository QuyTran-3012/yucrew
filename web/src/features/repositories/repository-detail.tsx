"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import type { RepositoryOperationView, RepositoryView } from "@/lib/studio-client";
import { useStudio } from "@/lib/studio-provider";
import { useT } from "@/lib/i18n/provider";
import { AsyncState, useWritable } from "@/components/async-state";
import { PageHeader } from "@/components/page-header";
import { StatusBadge } from "@/components/status-badge";
import { Sha } from "@/components/sha";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { PermissionResult } from "./permission-result";
import { OperationLog } from "./operation-log";
import { RepositoryActions } from "./repository-actions";
import { BindingLink } from "@/features/library/binding-link";
import { CodeGraph } from "./code-graph";
import { RecordCurrentState } from "./record-current-state";
import { RepositoryProfile } from "./repository-profile";
type Loaded = { view: RepositoryView; operations: RepositoryOperationView[] };
export function RepositoryDetail({
  id,
  projectId,
  operationId,
}: {
  id: string;
  projectId?: string;
  operationId?: string;
}) {
  const studio = useStudio();
  const t = useT();
  const selected = projectId ?? studio.projectId;
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    const client = studio.client;
    if (!client) return;
    if (!studio.projects.some((p) => p.projectId === selected)) {
      void Promise.resolve().then(() => {
        if (live) setNotFound(true);
      });
      return;
    }
    void Promise.all([
      client.getRepositoryView(selected, id),
      client.listRepositoryOperations(selected, id),
    ]).then(
      ([view, operations]) => {
        if (live) {
          setLoaded({ view, operations });
          setFailed(false);
          setNotFound(Boolean(operationId && !operations.some((o) => o.data.operation_id === operationId)));
        }
      },
      (error: unknown) => {
        if (live) {
          if (
            error instanceof Error &&
            ["repository_not_found", "project_unavailable"].includes(error.message)
          )
            setNotFound(true);
          else setFailed(true);
        }
      },
    );
    return () => {
      live = false;
    };
  }, [studio.client, studio.projects, studio.snapshot?.streamSeq, selected, id, operationId, attempt]);
  const refresh = () => setAttempt((n) => n + 1);
  useEffect(() => {
    if (!["queued", "building"].includes(loaded?.view.codeMap.state ?? "") && !loaded?.view.codeMap.behind)
      return;
    const timer = window.setInterval(() => setAttempt((n) => n + 1), 5000);
    return () => window.clearInterval(timer);
  }, [loaded?.view.codeMap.state, loaded?.view.codeMap.behind]);
  const state =
    studio.status === "loading" || studio.status === "offline" || studio.status === "stale"
      ? studio.status
      : failed || studio.status === "error"
        ? "error"
        : loaded || notFound
          ? "ready"
          : "loading";
  const view = loaded?.view;
  const valid = view?.data.project_id === selected && view.data.repository_id === id;
  return (
    <div className="min-w-0 space-y-6">
      <Link className="text-sm text-muted-foreground hover:text-foreground" href="/workspace/repositories">
        {t("repositories.back")}
      </Link>
      <PageHeader
        title={
          valid && !notFound ? view.data.url.replace("https://github.com/", "") : t("repositories.title")
        }
      />
      <AsyncState status={state} onRetry={refresh} lastSyncedAt={studio.lastSyncedAt}>
        {notFound ? (
          <p role="status">{t("repositories.notFound")}</p>
        ) : (
          valid &&
          loaded && (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <StatusBadge code={view.data.status} />
                <p className="min-w-0 break-words text-sm text-muted-foreground">
                  {studio.projects.find((p) => p.projectId === selected)?.name}
                </p>
              </div>
              <div className="grid min-w-0 gap-6 min-[1280px]:grid-cols-[minmax(0,1.65fr)_minmax(320px,1fr)]">
                <div className="min-w-0 space-y-6">
                  <Card className="space-y-4 rounded-[14px] p-5">
                    <h2 className="text-base font-semibold">{t("repositories.details")}</h2>
                    <dl className="grid gap-4 text-sm sm:grid-cols-2">
                      <div className="sm:col-span-2">
                        <dt className="text-muted-foreground">{t("repositories.url")}</dt>
                        <dd className="mt-1 font-mono wrap-anywhere">{view.data.url}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground">{t("repositories.branch")}</dt>
                        <dd className="mt-1 wrap-anywhere">{view.data.default_branch}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground">{t("repositories.remote")}</dt>
                        <dd className="mt-1">
                          {view.data.remote_sha ? <Sha value={view.data.remote_sha} /> : t("noData")}
                        </dd>
                      </div>
                      <div className="sm:col-span-2">
                        <dt className="text-muted-foreground">{t("repositories.clonePath")}</dt>
                        <dd className="mt-1 rounded bg-sunken p-3 font-mono wrap-anywhere">
                          {view.clonePath ?? t("noData")}
                        </dd>
                      </div>
                    </dl>
                    <BindingLink projectId={selected} />
                    {view.data.error_code && (
                      <div className="flex flex-wrap items-center gap-2 text-sm">
                        <span>{t("repositories.errorCode")}</span>
                        <StatusBadge code={view.data.error_code} />
                      </div>
                    )}
                  </Card>
                  <RecordCurrentState key={`${selected}:${id}`} repository={view} />
                  <CodeGraph repository={view} onChange={refresh} />
                  <RepositoryActions repository={view} onChange={refresh} />
                  <OperationProgress
                    projectId={selected}
                    operations={loaded.operations}
                    operationId={operationId}
                    onChange={refresh}
                  />
                  <OperationLog operations={loaded.operations} />
                </div>
                <aside aria-label={t("repositories.permissions")} className="min-w-0 space-y-6">
                  <Card className="space-y-4 rounded-[14px] p-5">
                    <h2 className="text-base font-semibold">{t("repositories.permissions")}</h2>
                    <PermissionResult
                      permissions={view.data.permissions}
                      checkedAt={view.data.checked_at}
                      source={view.data.check_source}
                    />
                    <p className="text-xs text-muted-foreground">
                      {t("repositories.permissionRevision")}: {view.data.permission_revision}
                    </p>
                    <RepositoryProfile repository={view} onChange={refresh} />
                  </Card>
                  <Card className="space-y-4">
                    <h2 className="text-base font-semibold">{t("repositories.context")}</h2>
                    <dl className="space-y-3 text-sm">
                      <div>
                        <dt className="text-muted-foreground">{t("repositories.a1")}</dt>
                        <dd>
                          {!view.clonePath
                            ? t("noData")
                            : t(view.contextStale ? "repositories.outdated" : "repositories.current")}
                        </dd>
                      </div>
                    </dl>
                    <h3 className="text-sm font-semibold">{t("repositories.running")}</h3>
                    {view.activeRequestKeys.length ? (
                      <ul className="flex flex-wrap gap-3 text-sm">
                        {view.activeRequestKeys.map((key) => (
                          <li key={key}>
                            <Link
                              className="text-link underline"
                              href={`/requests/${encodeURIComponent(key)}`}
                            >
                              {key}
                            </Link>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="text-sm text-muted-foreground">{t("repositories.noneRunning")}</p>
                    )}
                  </Card>
                </aside>
              </div>
            </>
          )
        )}
      </AsyncState>
    </div>
  );
}
function OperationProgress({
  projectId,
  operations,
  operationId,
  onChange,
}: {
  projectId: string;
  operations: RepositoryOperationView[];
  operationId?: string;
  onChange: () => void;
}) {
  const { client } = useStudio();
  const writable = useWritable();
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const target =
    operations.find((o) => o.data.operation_id === operationId) ??
    operations.find((o) => o.data.status === "running");
  if (!target || target.data.status !== "running") return null;
  async function look() {
    if (!client || !target || busy) return;
    setBusy(true);
    setUnknown(false);
    try {
      await client.getOperation(projectId, target.data.operation_id);
      onChange();
    } catch {
      setUnknown(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="space-y-3 rounded border border-info bg-info-surface p-4 text-sm">
      <p role="status">{t(unknown ? "repositories.unknown" : "repositories.pending")}</p>
      <Button variant="outline" disabled={busy || !writable} onClick={() => void look()}>
        {t(busy ? "repositories.busy" : "repositories.inspect")}
      </Button>
    </div>
  );
}
