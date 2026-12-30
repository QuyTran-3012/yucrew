"use client";
import { useId, useState } from "react";
import Link from "next/link";
import { Check, ChevronRight, Clock, LoaderCircle, Minus, Play, X } from "lucide-react";
import { useWritable } from "@/components/async-state";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { formatDateTime, formatDuration } from "@/lib/format";
import { useLocale, useT } from "@/lib/i18n/provider";
import { stageDefinition, stageLabel } from "@/lib/registry";
import type { RequestView, StudioSnapshot } from "@/lib/studio-client";
import { attemptReference, stageAnchor } from "./trace-route";
export type TraceRow = {
  step: RequestView["steps"][number];
  runs: StudioSnapshot["stageRuns"];
  attempts: StudioSnapshot["attempts"];
  index: number;
};
type Section = { taskKey: string | null; groups: TraceRow[][] };

/** Các bước liền nhau của cùng một task thành một mục; bước của request đứng riêng. */
function sections(groups: TraceRow[][]): Section[] {
  const result: Section[] = [];
  for (const group of groups) {
    const key = group[0].step.taskKey;
    const taskKey = group.every((row) => row.step.taskKey === key) ? key : null;
    const previous = result.at(-1);
    if (taskKey !== null && previous?.taskKey === taskKey) previous.groups.push(group);
    else result.push({ taskKey, groups: [group] });
  }
  return result;
}
const statusOf = ({ step, runs }: TraceRow) =>
  step.skipped ? "skipped" : (runs.at(-1)?.data.status ?? "queued");
const finished = (status: string) => status === "succeeded" || status === "skipped";

function sectionStatus(statuses: string[], isCurrent: boolean, request: RequestView) {
  if (statuses.includes("running")) return "running";
  if (statuses.includes("failed")) return "failed";
  if (statuses.every(finished)) return "succeeded";
  // Giữa hai bước chưa có lượt nào chạy, nhưng task vẫn đang được làm.
  return isCurrent && request.data.status === "running" ? "running" : "queued";
}

export function Timeline({
  groups,
  request,
  snapshot,
  unknownSelection,
  currentRef,
  select,
  stageRequest,
  waitingTaskKey,
}: {
  groups: TraceRow[][];
  request: RequestView;
  snapshot: StudioSnapshot;
  unknownSelection: boolean;
  currentRef: string | undefined;
  select(ref: string): void;
  stageRequest?: { taskKey: string | null; serial: number };
  waitingTaskKey?: string | null;
}) {
  const t = useT();
  // Mất kết nối thì không xoay: khi đó không biết bước còn chạy hay không.
  const live = useWritable();
  const { locale } = useLocale();
  const id = useId();
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const [seenStageRequest, setSeenStageRequest] = useState(stageRequest?.serial);
  if (stageRequest && stageRequest.serial !== seenStageRequest) {
    setSeenStageRequest(stageRequest.serial);
    if (stageRequest.taskKey !== null) setToggled((value) => ({ ...value, [stageRequest.taskKey!]: true }));
  }
  const parts = sections(groups).map((part) => {
    const rows = part.groups.flat();
    const statuses = rows.map(statusOf);
    const isCurrent = rows.some((row) => row.index === request.cursor);
    const status = sectionStatus(statuses, isCurrent, request);
    const auto = isCurrent || status === "running" || status === "failed";
    return {
      ...part,
      status,
      isCurrent,
      done: statuses.filter(finished).length,
      total: rows.length,
      open: part.taskKey === null || (toggled[part.taskKey] ?? auto),
    };
  });
  const tasks = parts.filter((part) => part.taskKey !== null);
  const allOpen = tasks.every((part) => part.open);
  const title = (key: string) =>
    snapshot.tasks.find((task) => task.data.request_id === request.data.request_id && task.data.key === key)
      ?.title;
  const row = (group: TraceRow[], inTask: boolean) => {
    const { step, runs, attempts, index } = group[0];
    const last = attempts.at(-1);
    const status = statusOf(group[0]);
    const def = stageDefinition(step.stageId);
    const reason =
      step.reason ??
      (status === "skipped" && def.outputs.some((output) => output.name === "lessons")
        ? "nothing_to_learn"
        : null);
    const rowGate = snapshot.gates.findLast((g) => runs.some((r) => r.data.stage_run_id === g.gateRunId));
    const multipleClis = new Set(attempts.map((attempt) => attempt.data.cli).filter(Boolean)).size > 1;
    const isCurrent = group.some((v) => v.index === request.cursor);
    return (
      <li
        key={index}
        id={stageAnchor(index)}
        tabIndex={-1}
        aria-current={isCurrent ? "step" : undefined}
        className={`flex min-h-12 flex-wrap items-center gap-x-3 gap-y-1 border-t border-border py-2 text-sm ${isCurrent ? "border-l-4 border-l-brand bg-selected pl-2" : ""} ${status === "queued" ? "text-muted-foreground" : ""}`}
      >
        <span
          aria-hidden="true"
          className={`flex size-8 shrink-0 items-center justify-center rounded-full border ${status === "succeeded" ? "border-success bg-success-surface text-success" : status === "failed" ? "border-danger bg-danger-surface text-danger" : isCurrent ? "border-brand bg-selected text-link" : "border-border bg-secondary text-muted-foreground"}`}
        >
          {status === "succeeded" ? (
            <Check size={16} />
          ) : status === "skipped" ? (
            <Minus size={16} />
          ) : status === "failed" ? (
            <X size={16} />
          ) : isCurrent ? (
            <Play size={16} />
          ) : (
            <Clock size={16} />
          )}
        </span>
        <div className="min-w-0 basis-24 flex-1 break-words">
          <span className={`font-semibold ${status === "running" && live ? "shimmer-text" : ""}`}>
            {group.map((v) => stageLabel(v.step.stageId, locale)).join(", ")}
          </span>{" "}
          {!inTask && <span className="text-muted-foreground">· {step.taskKey ?? t("runs.request")}</span>}
          {reason && status === "skipped" && <p className="text-xs">{t(`runs.reason.${reason}`)}</p>}
          {def.kind === "gate" && (
            <p className="text-xs">
              {t("runs.decision")}{" "}
              {rowGate?.state === "pending" ? (
                <Link
                  className="text-link underline"
                  href={`/approvals/${encodeURIComponent(rowGate.gateRunId)}`}
                >
                  {t("runs.gate")}
                </Link>
              ) : rowGate?.state === "decided" ? (
                <>
                  · {rowGate.decision === "approve" ? t("runs.approved") : t("runs.changesRequested")} ·{" "}
                  {formatDateTime(
                    rowGate.decidedAt,
                    locale,
                    Intl.DateTimeFormat().resolvedOptions().timeZone,
                  )}
                </>
              ) : null}
            </p>
          )}
        </div>
        <StatusBadge code={status} live={live} />
        {last && (
          <>
            <span className="text-xs text-muted-foreground">
              {formatDuration(
                last.endedAt ? Date.parse(last.endedAt) - Date.parse(last.startedAt) : null,
                locale,
              )}
            </span>
            <span className="text-xs text-muted-foreground">
              {def.kind === "deterministic" ? t("runs.worker") : (last.data.model ?? t("noData"))}
            </span>
          </>
        )}
        {attempts.map((attempt, i) => {
          const ref = attemptReference(step.stageId, step.taskKey, i + 1);
          return (
            <button
              key={ref}
              className={`min-h-8 rounded-full border border-border px-2 text-xs text-link no-underline focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring ${currentRef === ref ? "bg-selected font-semibold" : ""}`}
              onClick={() => select(ref)}
              aria-label={`${stageLabel(step.stageId, locale)} · ${step.taskKey ?? t("runs.request")} · ${t("runs.attempt")} ${i + 1}${multipleClis ? ` · ${attempt.data.cli ?? t("noData")}` : ""}${i < attempts.length - 1 ? ` · ${t("runs.earlier")}` : ""}`}
              aria-pressed={currentRef === ref}
            >
              {i + 1}
              {multipleClis && ` · ${attempt.data.cli ?? t("noData")}`}
              {i < attempts.length - 1 ? ` · ${t("runs.earlier")}` : ""}
            </button>
          );
        })}
      </li>
    );
  };
  return (
    <section className="min-w-0 rounded-xl border border-border bg-card p-5">
      <div className="flex min-h-8 flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">{t("runs.timeline")}</h2>
        {tasks.length > 1 && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setToggled(Object.fromEntries(tasks.map((part) => [part.taskKey, !allOpen])))}
          >
            {t(allOpen ? "runs.collapseAll" : "runs.expandAll")}
          </Button>
        )}
      </div>
      {unknownSelection && <p>{t("runs.unknown")}</p>}
      <ol aria-label={t("runs.timeline")} className="mt-3">
        {parts.map((part) => {
          if (part.taskKey === null) return part.groups.map((group) => row(group, false));
          const { taskKey, status, open } = part;
          const running = status === "running" && live;
          const panel = `${id}-${taskKey}`;
          const name = title(taskKey);
          const pieces = request.plans?.at(-1)?.refinement?.pieces ?? [];
          const source = pieces.find((piece) => piece.taskKey === taskKey)?.splitFrom;
          const retired = pieces.some((piece) => piece.splitFrom === taskKey);
          return (
            <li key={`task-${part.groups[0][0].index}`} className="border-t border-border text-sm">
              <button
                type="button"
                aria-expanded={open}
                aria-controls={panel}
                onClick={() => setToggled((value) => ({ ...value, [taskKey]: !open }))}
                className="flex min-h-12 w-full cursor-pointer flex-wrap items-center gap-x-3 gap-y-1 rounded-md py-2 text-left hover:bg-accent focus-visible:outline-3 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <span
                  aria-hidden="true"
                  className={`flex size-8 shrink-0 items-center justify-center rounded-full border ${status === "succeeded" ? "border-success bg-success-surface text-success" : status === "failed" ? "border-danger bg-danger-surface text-danger" : status === "running" ? "border-info bg-info-surface text-info" : "border-border bg-secondary text-muted-foreground"}`}
                >
                  {status === "succeeded" ? (
                    <Check size={16} />
                  ) : status === "failed" ? (
                    <X size={16} />
                  ) : status === "running" ? (
                    <LoaderCircle size={16} className={running ? "animate-spin" : ""} />
                  ) : (
                    <Clock size={16} />
                  )}
                </span>
                <span className="min-w-0 basis-36 flex-1 break-words">
                  <span className={`font-semibold ${running ? "shimmer-text" : ""}`}>
                    {taskKey}
                    {name && name !== taskKey ? ` · ${name}` : ""}
                  </span>
                  {source && (
                    <span className="block text-xs text-muted-foreground">
                      {locale === "vi" ? `Tách từ ${source}` : `Split from ${source}`}
                    </span>
                  )}
                  {retired && (
                    <span className="block text-xs text-muted-foreground">
                      {locale === "vi" ? "Đã chia nhỏ" : "Split"}
                    </span>
                  )}
                </span>
                <span className="text-xs text-muted-foreground">
                  {t("runs.taskSteps", { done: part.done, total: part.total })}
                </span>
                <StatusBadge code={waitingTaskKey === taskKey ? "waiting_answer" : status} />
                <ChevronRight
                  aria-hidden="true"
                  size={16}
                  className={`shrink-0 text-muted-foreground transition-transform ${open ? "rotate-90" : ""}`}
                />
              </button>
              <ol
                id={panel}
                hidden={!open}
                aria-label={taskKey}
                className="ml-1 border-l border-border pl-2 sm:ml-4 sm:pl-4"
              >
                {part.groups.map((group) => row(group, true))}
              </ol>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
