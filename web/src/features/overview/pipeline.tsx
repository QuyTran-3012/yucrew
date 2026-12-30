"use client";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";

import { Select, SelectField } from "@/components/ui/select";
import Link from "next/link";
import {
  Activity,
  Bot,
  Bug,
  Check,
  ClipboardCheck,
  Code,
  Eye,
  FileText,
  GitPullRequest,
  Inbox,
  Layers,
  Lightbulb,
  MonitorCheck,
  OctagonAlert,
  Package,
  Shield,
  Terminal,
  UserCheck,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useWritable } from "@/components/async-state";
import { Elapsed, LiveDot } from "@/components/live";
import { formatTokens } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
import { registry, stageDefinition, stageLabel, workflowLabel } from "@/lib/registry";
import type { RequestView, StudioSnapshot } from "@/lib/studio-client";
import { useStudio } from "@/lib/studio-provider";
import { requestUsage, stepProgress, summarizeUsage } from "@/features/runs/usage";

const stageIcons: Record<string, LucideIcon> = {
  context_pack: Package,
  intake: Inbox,
  plan: FileText,
  gate_plan: ClipboardCheck,
  ui_design: Layers,
  ui_prototype: Layers,
  design_check: MonitorCheck,
  gate_design: ClipboardCheck,
  reproduce: Bug,
  implement: Code,
  verify: Terminal,
  browser_qa: MonitorCheck,
  security: Shield,
  review: Eye,
  open_pr: GitPullRequest,
  gate_pr: ClipboardCheck,
  learn: Lightbulb,
};

function Steps({ request, snapshot }: { request: RequestView; snapshot: StudioSnapshot }) {
  const t = useT();
  const { locale } = useLocale();
  const live = useWritable();
  const rows = request.steps.map((step, index) => ({ step, index })).filter(({ step }) => !step.skipped);
  const current = rows.findIndex(({ index }) => index >= request.cursor);
  const position = current < 0 ? rows.length - 1 : current;
  const start = Math.max(0, Math.min(position - 2, rows.length - 6));
  return (
    <div role="region" aria-label={t("overview.pipeline")} tabIndex={0} className="overflow-x-auto py-6">
      <ol className="grid min-w-[480px] grid-flow-col auto-cols-fr">
        {rows.slice(start, start + 6).map(({ step, index }, i) => {
          const task = snapshot.tasks.find(
            (item) => item.data.request_id === request.data.request_id && item.data.key === step.taskKey,
          );
          const run = snapshot.stageRuns
            .filter(
              (item) =>
                item.data.request_id === request.data.request_id &&
                item.data.stage_id === step.stageId &&
                item.data.scope === step.scope &&
                (step.scope === "request" || item.data.task_id === task?.data.task_id),
            )
            .at(-1);
          const status = run?.data.status ?? "queued";
          const startedAt = snapshot.attempts.findLast(
            (item) => item.data.stage_run_id === run?.data.stage_run_id && item.endedAt === null,
          )?.startedAt;
          const isCurrent = index === request.cursor;
          const Icon =
            status === "succeeded"
              ? Check
              : status === "waiting_approval"
                ? UserCheck
                : status === "failed"
                  ? OctagonAlert
                  : (stageIcons[step.stageId] ?? Bot);
          const tone =
            status === "failed"
              ? "border-danger bg-danger-surface text-danger"
              : status === "waiting_approval"
                ? "border-warning bg-warning-surface text-warning"
                : isCurrent
                  ? "border-primary bg-primary text-primary-foreground ring-4 ring-selected"
                  : status === "succeeded"
                    ? "border-success bg-success-surface text-success"
                    : "border-border bg-muted text-muted-foreground";
          return (
            <li
              key={index}
              aria-current={isCurrent ? "step" : undefined}
              aria-label={`${stageLabel(step.stageId, locale)} · ${step.taskKey ?? t("overview.request")}`}
              className="relative min-w-0 px-1 text-center"
            >
              {i > 0 && (
                <span
                  aria-hidden="true"
                  className={`absolute right-1/2 top-[18px] h-0.5 w-full ${status === "running" && live ? "flow-line" : index <= request.cursor ? "bg-success/50" : "bg-border"}`}
                />
              )}
              <span
                className={`relative z-10 mx-auto flex h-[38px] w-[38px] items-center justify-center rounded-full border ${tone}`}
              >
                {status === "running" && live && (
                  <span
                    aria-hidden="true"
                    data-running
                    className="absolute -inset-[5px] animate-spin rounded-full border-2 border-transparent border-t-info border-r-info [animation-duration:1.4s]"
                  />
                )}
                <Icon
                  aria-hidden="true"
                  size={18}
                  className={status === "running" && live ? "animate-pulse" : undefined}
                />
              </span>
              <span className="mt-3 block break-words text-sm font-semibold">
                {stageLabel(step.stageId, locale)}
              </span>
              <span className="mt-1 block break-words text-xs text-muted-foreground">
                {t(status)} · {step.taskKey ?? t("overview.request")}
              </span>
              {status === "running" && startedAt && (
                <span className="block text-xs text-info">
                  <Elapsed since={startedAt} />
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
export function Pipeline({ snapshot }: { snapshot: StudioSnapshot }) {
  const t = useT();
  const { locale } = useLocale();
  const live = useWritable();
  const { refresh } = useStudio();
  const [selected, setSelected] = useState("");
  const active = snapshot.requests
    .filter((r) => r.data.status === "running")
    .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
  const request = active.find((r) => r.data.key === selected) ?? active[0];
  // Nhật ký lệnh không phát sự kiện (sẽ quá dày), nên khi có việc chạy thì trang tự đọc lại.
  const running = active.length > 0;
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => {
      if (!document.hidden) void refresh();
    }, 5000);
    return () => clearInterval(timer);
  }, [running, refresh]);
  const runs = snapshot.stageRuns.filter((run) => run.data.request_id === request?.data.request_id);
  const attempts = snapshot.attempts.filter((a) =>
    runs.some((run) => run.data.stage_run_id === a.data.stage_run_id),
  );
  const models = attempts
    .filter((a) => {
      const run = runs.find((r) => r.data.stage_run_id === a.data.stage_run_id);
      return run && stageDefinition(run.data.stage_id).kind === "llm";
    })
    .sort((a, b) => b.startedAt.localeCompare(a.startedAt));
  const model = models.find((a) => a.endedAt === null) ?? models[0];
  const modelRun = runs.find((r) => r.data.stage_run_id === model?.data.stage_run_id);
  const usage = model ? summarizeUsage([model.usage]) : null;
  const total = request ? requestUsage(snapshot, request.data.request_id) : null;
  const limit = request ? (registry.workflows[request.workflow].budget?.max_tokens ?? null) : null;
  const commands = attempts
    .flatMap((a) =>
      a.commands.map((command, index) => ({
        ...command,
        at: command.startedAt ?? a.startedAt,
        ended: a.endedAt,
        index,
      })),
    )
    .sort((a, b) => b.at.localeCompare(a.at) || b.index - a.index)
    .slice(0, 6);
  const amount = (value: number | null, partial = false) => (
    <>
      {partial && value !== null && <>{t("overview.partial")} </>}
      {formatTokens(value, locale)}
    </>
  );
  return (
    <section className="min-w-0 rounded-[14px] border border-border bg-card p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">{t("overview.pipeline")}</h2>
        {active.length > 1 && (
          <SelectField label={<span className="sr-only">{t("overview.select")}</span>} layout="inline">
            <Select size="sm" value={request?.data.key ?? ""} onChange={(e) => setSelected(e.target.value)}>
              {active.map((r) => (
                <option key={r.data.key} value={r.data.key}>
                  {r.data.key} · {r.title}
                </option>
              ))}
            </Select>
          </SelectField>
        )}
      </div>
      {request ? (
        <>
          <p className="mt-4 break-words text-base font-semibold">{request.title}</p>
          <p className="mt-1 break-words text-xs text-muted-foreground">
            {request.data.key} ·{" "}
            {request.steps[request.cursor]?.taskKey && <>{request.steps[request.cursor].taskKey} · </>}
            {workflowLabel(request.workflow)} · {t("overview.stepOf", stepProgress(request))}
          </p>
          <Steps request={request} snapshot={snapshot} />
          <div
            role="region"
            tabIndex={0}
            aria-label={t("overview.commands")}
            className="overflow-x-auto rounded-[10px] border border-border bg-sunken p-3 font-mono text-xs"
          >
            {commands.length ? (
              <Table stacked className="w-full text-left text-xs">
                <thead role="rowgroup" className="sr-only">
                  <TableRow className="h-auto border-b-0">
                    <TableHead scope="col">{t("overview.time")}</TableHead>
                    <TableHead scope="col">{t("overview.command")}</TableHead>
                    <TableHead scope="col">{t("overview.result")}</TableHead>
                  </TableRow>
                </thead>
                <tbody role="rowgroup">
                  {commands.map((c, i) => (
                    <TableRow key={i} className="h-auto border-b-0">
                      <TableCell className="whitespace-nowrap py-1 pr-3 text-muted-foreground">
                        <time dateTime={c.at} title={c.at}>
                          {new Intl.DateTimeFormat(locale, {
                            hour: "2-digit",
                            minute: "2-digit",
                            second: "2-digit",
                            hour12: false,
                          }).format(new Date(c.at))}
                        </time>
                      </TableCell>
                      <TableCell
                        label={t("overview.command")}
                        className="min-w-32 py-1 [overflow-wrap:anywhere]"
                      >
                        {c.command}
                      </TableCell>
                      <TableCell
                        label={t("overview.result")}
                        title={c.result ?? undefined}
                        className={`whitespace-nowrap py-1 pl-3 text-right ${c.exitCode === 0 ? "text-success" : c.exitCode !== null ? "text-danger" : "text-info"}`}
                      >
                        {c.result && <span className="sr-only">{c.result} · </span>}
                        {c.exitCode !== null ? (
                          t("overview.exitCode", { code: c.exitCode })
                        ) : c.ended === null ? (
                          <span className="inline-flex items-center gap-2">
                            <LiveDot />
                            {t("overview.stillRunning")}
                          </span>
                        ) : (
                          t("overview.noResult")
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </tbody>
              </Table>
            ) : (
              <p className="flex items-center gap-2 text-info">
                {live && <LiveDot />}
                {t("overview.noCommands")}
              </p>
            )}
          </div>
          <div className="mt-4 flex items-end justify-between gap-4 text-xs text-muted-foreground">
            <p className="min-w-0 break-words">
              {modelRun ? stageLabel(modelRun.data.stage_id, locale) : t("overview.model")} ·{" "}
              {amount(usage?.used ?? null, usage?.partial)} / {amount(model?.budget?.max_tokens ?? null)} ·{" "}
              {request.data.key} · {amount(total?.used ?? null, total?.partial)} {t("overview.tokenUnit")} ·{" "}
              {limit === null ? t("overview.noLimit") : amount(limit)}
              {model?.reservedTokens != null && (
                <>
                  {" "}
                  · {t("held")}: {amount(model.reservedTokens)}
                </>
              )}
              {model?.pendingTokens != null && (
                <>
                  {" "}
                  · {t("awaiting")}: {amount(model.pendingTokens)}
                </>
              )}
              {total?.held != null && (
                <>
                  {" "}
                  · {t("overview.request")} {t("held")}: {amount(total.held)}
                </>
              )}
              {total?.awaiting != null && (
                <>
                  {" "}
                  · {t("overview.request")} {t("awaiting")}: {amount(total.awaiting)}
                </>
              )}
            </p>
            <Link
              className="inline-flex shrink-0 items-center gap-2 text-link"
              href={`/runs/${encodeURIComponent(request.data.key)}`}
            >
              <Activity size={16} aria-hidden="true" />
              {t("overview.trace")}
            </Link>
          </div>
        </>
      ) : (
        <p className="mt-4 text-sm">{t("overview.none")}</p>
      )}
    </section>
  );
}
