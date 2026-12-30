"use client";
import { useCallback, useRef, useState } from "react";
import { useWritable } from "@/components/async-state";
import { SimulatedAction } from "@/components/simulated-badge";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { useLocale, useT } from "@/lib/i18n/provider";
import { registry } from "@/lib/registry";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { CommandResult, RequestView, StudioSnapshot, TaskView, Versioned } from "@/lib/studio-client";
import { CommandResultMessage } from "./command-result";

function TaskRow({
  task,
  request,
  snapshot,
}: {
  task: TaskView;
  request: RequestView;
  snapshot: StudioSnapshot;
}) {
  const t = useT();
  const { locale } = useLocale();
  const splitFrom = request.plans
    .at(-1)
    ?.refinement?.pieces.find((piece) => piece.taskKey === task.data.key)?.splitFrom;
  const writable = useWritable();
  const { client, projectId } = useStudio();
  const [result, setResult] = useState<
    CommandResult<{ requestId: string; revision: number }> | "unknown" | null
  >(null);
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const send = useCallback(
    (input: Versioned & { taskId: string }) => (client ? client.retry(input) : Promise.reject()),
    [client],
  );
  const retry = useCommandIntent<Versioned & { taskId: string }, { requestId: string; revision: number }>(
    send,
  );
  const limit = task.retryKind === "fix" ? 2 : 1;
  const total = snapshot.tasks
    .filter((item) => item.data.request_id === request.data.request_id)
    .reduce((sum, item) => sum + item.retryCount, 0);
  const remaining = Math.max(
    0,
    Math.min(
      limit - task.retryCounts[task.retryKind],
      registry.workflows[request.workflow].max_extra_attempts_per_request - total,
    ),
  );
  const outstanding = snapshot.attempts.some(
    (a) =>
      a.pendingTokens !== null &&
      snapshot.stageRuns.some(
        (run) =>
          run.data.stage_run_id === a.data.stage_run_id && run.data.request_id === request.data.request_id,
      ),
  );
  const eligible = task.data.status === "failed" || task.data.status === "blocked";
  const reason =
    request.data.status === "paused" ||
    request.data.status === "merged" ||
    request.data.status === "cancelled"
      ? "not_applicable"
      : !task.reconciled || task.pendingTokens !== null || outstanding
        ? "reconciliation_required"
        : remaining === 0
          ? "retry_limit"
          : task.reservedTokens !== null
            ? "budget_exhausted"
            : null;
  const locked = pending || (result !== null && result !== "unknown" && result.kind === "pending");
  async function run() {
    if (!writable || busy.current || reason || locked) return;
    busy.current = true;
    setPending(true);
    try {
      setResult(
        await retry({ projectId, taskId: task.data.task_id, revision: task.revision, etag: task.etag }),
      );
    } catch {
      setResult("unknown");
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  async function follow() {
    if (!client || !result || result === "unknown" || result.kind !== "pending" || busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      const next = await client.getCommandStatus(result.statusUrl);
      if (next.kind !== "recorded") setResult(next);
      else if ("requestId" in next.value) setResult({ kind: "recorded", value: next.value });
    } catch {
      setResult("unknown");
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return (
    <li className="border-t border-border py-3 break-words">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0 flex-1 break-words">
          {task.data.key} · {task.title}
        </span>
        <StatusBadge code={task.data.status} live={writable} />
      </div>
      {splitFrom && (
        <p className="text-xs text-muted-foreground">
          {locale === "vi" ? `Tách từ ${splitFrom}` : `Split from ${splitFrom}`}
        </p>
      )}
      {eligible && (
        <>
          <p>
            {t("requests.retriesLeft")}: {remaining}
          </p>
          {reason ? (
            <p>{t(`runs.block.${reason}`)}</p>
          ) : (
            <div className="flex items-center gap-2">
              <SimulatedAction />
              <Button variant="outline" disabled={!writable || locked} onClick={() => void run()}>
                {t("requests.retry")}
              </Button>
            </div>
          )}
          <CommandResultMessage result={result} pending={pending} follow={() => void follow()} />
        </>
      )}
    </li>
  );
}
export function RequestTasks({ request, snapshot }: { request: RequestView; snapshot: StudioSnapshot }) {
  const t = useT();
  const tasks = snapshot.tasks.filter(
    (task) =>
      task.data.request_id === request.data.request_id &&
      !request.plans.at(-1)?.refinement?.pieces.some((piece) => piece.splitFrom === task.data.key),
  );
  return (
    <section className="rounded-xl border border-border bg-card p-5">
      <h2 className="mb-3 text-base font-semibold">{t("requests.tasksHeading")}</h2>
      {tasks.length ? (
        <ul>
          {tasks.map((task) => (
            <TaskRow key={task.data.key} task={task} request={request} snapshot={snapshot} />
          ))}
        </ul>
      ) : (
        <p>{t("requests.noTasks")}</p>
      )}
    </section>
  );
}
