"use client";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";
import Link from "next/link";
import { Plus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Input } from "@/components/ui/input";
import { Select, SelectField } from "@/components/ui/select";
import { AsyncState, useWritable } from "@/components/async-state";
import { PageHeader } from "@/components/page-header";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { formatRelativeTime } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
import { isWorkflow, registry, stageLabel, workflowLabel } from "@/lib/registry";
import { useStudio } from "@/lib/studio-provider";
import { QuotaBadge } from "./quota-wait";
import { RequestForm } from "./request-form";
import { PauseAll } from "@/features/portfolio/pause-all";

function ListContent() {
  const { snapshot, projectId } = useStudio();
  const writable = useWritable();
  const t = useT();
  const { locale } = useLocale();
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [workflow, setWorkflow] = useState("");
  const [open, setOpen] = useState(false);
  const openButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const read = () => {
      const p = new URLSearchParams(window.location.search);
      setQuery(p.get("q") ?? "");
      setStatus(p.get("status") ?? "");
      setWorkflow(p.get("workflow") ?? "");
      setOpen(p.get("new") === "1");
    };
    read();
    window.addEventListener("popstate", read);
    return () => window.removeEventListener("popstate", read);
  }, []);
  function update(key: string, value: string) {
    const url = new URL(window.location.href);
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
    window.history.replaceState(null, "", url);
  }
  function changeOpen(value: boolean) {
    setOpen(value);
    update("new", value ? "1" : "");
  }
  const rows = (snapshot?.requests ?? [])
    .filter(
      (r) =>
        (!status || r.data.status === status) &&
        (!workflow || r.workflow === workflow) &&
        `${r.data.key} ${r.title}`.toLocaleLowerCase(locale).includes(query.toLocaleLowerCase(locale)),
    )
    .sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt));
  const statuses = [...new Set((snapshot?.requests ?? []).map((r) => r.data.status))];
  return (
    <div className="space-y-6">
      <PageHeader
        title={t("requests.title")}
        description={t("requests.description")}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <PauseAll projectId={projectId} />
            <Button ref={openButton} disabled={!writable} onClick={() => changeOpen(true)}>
              <Plus size={16} aria-hidden="true" /> {t("requests.new")}
            </Button>
          </div>
        }
      />
      <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
        <label className="inline-flex max-w-full items-center gap-2">
          {t("requests.search")}
          <Input
            className="min-w-0"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              update("q", e.target.value);
            }}
          />
        </label>
        <SelectField label={t("requests.status")} layout="inline">
          <Select
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
              update("status", e.target.value);
            }}
          >
            <option value="">{t("requests.all")}</option>
            {statuses.map((s) => (
              <option key={s} value={s}>
                {t(s)}
              </option>
            ))}
          </Select>
        </SelectField>
        <SelectField label={t("requests.workflow")} layout="inline">
          <Select
            value={workflow}
            onChange={(e) => {
              setWorkflow(e.target.value);
              update("workflow", e.target.value);
            }}
          >
            <option value="">{t("requests.all")}</option>
            {Object.keys(registry.workflows)
              .filter(isWorkflow)
              .map((name) => (
                <option key={name} value={name}>
                  {workflowLabel(name)}
                </option>
              ))}
          </Select>
        </SelectField>
        <p role="status" className="ml-auto text-xs">
          {t("requests.results")}: {rows.length}
        </p>
      </div>
      {(Boolean(query) || Boolean(status) || Boolean(workflow)) && (
        <Button
          variant="outline"
          onClick={() => {
            setQuery("");
            setStatus("");
            setWorkflow("");
            update("q", "");
            update("status", "");
            update("workflow", "");
          }}
        >
          {t("requests.clear")}
        </Button>
      )}
      <div
        role="region"
        aria-label={t("requests.title")}
        tabIndex={0}
        className="overflow-x-auto rounded-xl border border-border bg-card"
      >
        <Table stacked className="w-full text-left text-sm">
          <thead role="rowgroup">
            <TableRow>
              {(
                [
                  "requests.titleField",
                  "requests.status",
                  "requests.stage",
                  "requests.tasks",
                  "requests.updated",
                ] as const
              ).map((key) => (
                <TableHead
                  key={key}
                  scope="col"
                  className={`px-4 py-3 text-xs font-normal text-muted-foreground ${key === "requests.tasks" ? "text-right" : ""}`}
                >
                  {t(key)}
                </TableHead>
              ))}
            </TableRow>
          </thead>
          <tbody role="rowgroup">
            {!snapshot?.requests.length && (
              <TableRow className="border-t border-border">
                <TableCell colSpan={5} className="px-4 py-6 text-center text-muted-foreground">
                  {t("requests.none")}
                </TableCell>
              </TableRow>
            )}
            {rows.map((r) => {
              const tasks =
                snapshot?.tasks.filter((task) => task.data.request_id === r.data.request_id) ?? [];
              return (
                <TableRow key={r.data.key} className="border-t border-border">
                  <TableCell className="px-4 py-3">
                    <Link
                      href={`/requests/${encodeURIComponent(r.data.key)}`}
                      className="block font-semibold text-foreground no-underline hover:text-link"
                    >
                      {r.title}
                      <span className="block text-xs font-normal text-muted-foreground">
                        {r.data.key} · {workflowLabel(r.workflow)}
                      </span>
                    </Link>
                  </TableCell>
                  <TableCell label={t("requests.status")} className="px-4 py-3">
                    <StatusBadge code={r.data.status} live={writable} /> {r.quotaWait && <QuotaBadge />}
                  </TableCell>
                  <TableCell label={t("requests.stage")} className="whitespace-nowrap px-4 py-3">
                    {r.currentStageId ? stageLabel(r.currentStageId, locale) : t("noData")}
                  </TableCell>
                  <TableCell label={t("requests.tasks")} className="px-4 py-3 text-right tabular-nums">
                    {tasks.filter((task) => task.data.status === "completed").length} / {tasks.length}
                  </TableCell>
                  <TableCell
                    label={t("requests.updated")}
                    className="whitespace-nowrap px-4 py-3 text-muted-foreground"
                  >
                    <time dateTime={r.updatedAt} title={new Date(r.updatedAt).toLocaleString(locale)}>
                      {formatRelativeTime(r.updatedAt, locale)}
                    </time>
                  </TableCell>
                </TableRow>
              );
            })}
          </tbody>
        </Table>
      </div>
      <RequestForm open={open} setOpen={changeOpen} openButton={openButton} />
    </div>
  );
}
export function RequestList() {
  const { status, refresh, lastSyncedAt, snapshot } = useStudio();
  // Dự án mới chưa có yêu cầu nào vẫn cần nút tạo yêu cầu đầu tiên.
  return (
    <AsyncState
      status={status === "empty" && snapshot ? "ready" : status}
      onRetry={() => void refresh()}
      lastSyncedAt={lastSyncedAt}
    >
      <ListContent />
    </AsyncState>
  );
}
