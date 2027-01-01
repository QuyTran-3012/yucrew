import { newestCheck, objectsAt } from "./design-threads";
import { fixtureBudget } from "./usage";
import { syncTaskBudgets } from "./tasks";
import type {
  CommandResult,
  ControlResult,
  DecisionInput,
  DecisionResult,
  NewRequest,
  StudioSnapshot,
  Versioned,
  WriteKey,
} from "../studio-client";
import { pendingGates } from "../studio-client";
import { bumpChanged } from "./versions";
import { updateFleet } from "./fleet";
import { isRequestable, isWorkflow, registry } from "../registry";
import { createSimulatedRequest, submitDraft } from "./creation";
import { approvalBlockers, recordDecision } from "./decision-rules";
import { finishStage, goTo, touch } from "./progression";
import { enterStage, systemRecord, type Context } from "./stage-entry";
import { canonical, etag, receiptsOf, type AnyResult, type FixtureSnapshot } from "./state";
type Meta = Context;
export type CreateAction = Meta & {
  operation: "create";
  input: NewRequest & WriteKey;
  recordCurrentState?: boolean;
  currentState?: import("../studio-client").RequestView["fixtureCurrentState"];
};
export type DecideAction = Meta & { operation: "decide"; input: DecisionInput };
export type OtherAction = Meta &
  (
    | { operation: "open-design-thread"; input: import("../studio-client").OpenDesignThreadInput }
    | { operation: "close-design-thread"; input: import("../studio-client").CloseDesignThreadInput }
    | { operation: "recreate-library"; input: Versioned & { requestId: string } }
    | { operation: "close-pr"; input: Omit<DecisionInput, "decision"> & { gate: "pr" }; reason: string }
    | {
        operation: "control";
        input: Versioned & { requestId: string; action: "pause" | "resume" | "cancel" | "retry" };
      }
    | { operation: "retry"; input: Versioned & { taskId: string } }
    | { operation: "advance"; input: Versioned & { requestId: string } }
    | {
        operation: "raise-budget";
        input: Versioned & { requestId: string; limitTokens?: number; limitMinutes?: number };
      }
    | {
        operation: "resolve-reservation";
        input: WriteKey & { reservationId: string; actualTokens: number | null };
      }
  );
export type Action = CreateAction | DecideAction | OtherAction;
type Reduced<T> = { next: FixtureSnapshot; result: T };
export function reduce(s: StudioSnapshot, a: CreateAction): Reduced<CommandResult<{ key: string }>>;
export function reduce(s: StudioSnapshot, a: DecideAction): Reduced<DecisionResult>;
export function reduce(s: StudioSnapshot, a: OtherAction): Reduced<ControlResult>;
export function reduce(s: StudioSnapshot, a: Action): Reduced<AnyResult>;
export function reduce(s: StudioSnapshot, a: Action): Reduced<AnyResult> {
  const original: FixtureSnapshot = { ...s, receipts: receiptsOf(s) };
  const unchanged = (result: AnyResult): Reduced<AnyResult> => ({ next: original, result });
  const blocked = (...reasons: import("../studio-client").BlockedReason[]) =>
    unchanged({ kind: "blocked", reasons });
  if (a.input.projectId !== s.projectId || a.actor !== "owner") return blocked("project_unavailable");
  const body = canonical(
    a.operation === "close-pr"
      ? { input: a.input, reason: a.reason }
      : a.operation === "create" && a.recordCurrentState
        ? {
            resource: "requests/current-state",
            input: { projectId: a.input.projectId, idempotencyKey: a.input.idempotencyKey },
          }
        : a.input,
  );
  const receipt = receiptsOf(s).find((r) => r.operation === a.operation && r.key === a.input.idempotencyKey);
  if (receipt)
    return unchanged(
      receipt.body === body ? receipt.result : { kind: "conflict", code: "idempotency_conflict" },
    );
  if (!a.input.idempotencyKey.trim()) return blocked("invalid_idempotency_key");
  const next: FixtureSnapshot = structuredClone(original);
  const record = (value: import("./state").RecordedValue): Reduced<AnyResult> => {
    syncTaskBudgets(next);
    updateFleet(next);
    bumpChanged(s, next);
    if ("requestId" in value)
      value.revision = next.requests.find((r) => r.data.request_id === value.requestId)!.revision;
    const result = { kind: "recorded", value } satisfies AnyResult;
    next.receipts.push({ operation: a.operation, key: a.input.idempotencyKey, body, result });
    next.streamSeq++;
    delete next.notice;
    next.events.push({
      project_id: s.projectId,
      stream_seq: next.streamSeq,
      schema_version: "1",
      type: a.operation,
      attempt_id: null,
      generation: null,
      policy_epoch: null,
      payload: { actor: a.actor, at: a.at },
    });
    next.commandLog.push({
      revision: 1,
      etag: etag(a.id, 1),
      operation: a.operation,
      at: a.at,
      actor: a.actor,
    });
    return { next, result };
  };
  if (a.operation === "create") {
    if (!a.input.title.trim()) return blocked("invalid_title");
    if (!isWorkflow(a.input.workflow)) return blocked("unknown_workflow");
    if (!isRequestable(a.input.workflow)) return blocked("workflow_not_allowed");
    if (a.input.workflow === "ui-feature" && !a.input.touchesUi) return blocked("missing_ui_task");
    const request = createSimulatedRequest(next, a.input, a, undefined, undefined, a.currentState);
    return record({ key: request.data.key });
  }
  if (a.operation === "resolve-reservation") {
    const attempt = next.attempts.find(
      (v) => v.data.attempt_id === a.input.reservationId && (v.pendingTokens ?? 0) > 0,
    );
    if (!attempt) return blocked("project_unavailable");
    const actual = a.input.actualTokens ?? attempt.pendingTokens!;
    if (!Number.isInteger(actual) || actual < 0) return blocked("not_applicable");
    attempt.fixtureSettledTokens = (attempt.fixtureSettledTokens ?? 0) + actual;
    attempt.reservedTokens = Math.max(0, (attempt.reservedTokens ?? 0) - attempt.pendingTokens!);
    attempt.pendingTokens = null;
    return record({ key: a.input.reservationId });
  }
  if (a.operation === "open-design-thread" || a.operation === "close-design-thread") {
    const request = next.requests.find((r) => r.data.request_id === a.input.requestId);
    if (!request) return blocked("project_unavailable");
    const threads = (next.designThreads ??= []);
    if (a.operation === "open-design-thread") {
      const input = a.input;
      if (
        !input.body.trim() ||
        [...input.body].length > 4000 ||
        input.body.includes("\0") ||
        input.targetId.includes("\0")
      )
        return blocked("invalid_comment");
      if (newestCheck(next, input.requestId)?.data.sha256 !== input.digest)
        return unchanged({ kind: "stale", currentRevision: request.revision });
      if (
        !objectsAt(next, input.requestId, input.digest)?.some(
          (v) => v.kind === input.targetKind && v.id === input.targetId,
        )
      )
        return blocked("design_target_invalid");
      if (
        next.gates.some(
          (g) =>
            g.requestId === input.requestId &&
            g.gate === "design" &&
            g.approval?.decision === "approved" &&
            g.approval.digest === input.digest,
        )
      )
        return blocked("not_applicable");
      threads.push({
        requestId: input.requestId,
        id: a.id,
        targetKind: input.targetKind,
        targetId: input.targetId,
        openedDigest: input.digest,
        body: input.body,
        createdAt: a.at,
        status: "open",
        revision: 1,
        closedAt: null,
        closeReason: null,
      });
      return record({ threadId: a.id, revision: 1 });
    }
    const thread = threads.find((t) => t.requestId === a.input.requestId && t.id === a.input.threadId);
    if (!thread) return blocked("project_unavailable");
    if (!a.input.etag) return unchanged({ kind: "precondition_required", reloadUrl: "/snapshot" });
    if (
      a.input.revision !== thread.revision ||
      a.input.etag !== etag(thread.id, thread.revision) ||
      thread.status !== "open"
    )
      return unchanged({ kind: "stale", currentRevision: thread.revision });
    if (!a.input.reason.trim()) return blocked("reason_required");
    if ([...a.input.reason].length > 4000 || a.input.reason.includes("\0")) return blocked("invalid_comment");
    thread.status = "closed";
    thread.closedAt = a.at;
    thread.closeReason = a.input.reason;
    thread.revision++;
    return record({ threadId: thread.id, revision: thread.revision });
  }
  if (!a.input.etag) return unchanged({ kind: "precondition_required", reloadUrl: "/snapshot" });
  const task =
    a.operation === "retry" ? next.tasks.find((t) => t.data.task_id === a.input.taskId) : undefined;
  const requestId = a.operation === "retry" ? task?.data.request_id : a.input.requestId;
  const r = next.requests.find((r) => r.data.request_id === requestId);
  if (!r) return blocked("project_unavailable");
  const gate =
    a.operation === "decide" || a.operation === "close-pr"
      ? next.gates.find(
          (g) => g.gateRunId === a.input.gateRunId && g.requestId === requestId && g.gate === a.input.gate,
        )
      : undefined;
  const target = a.operation === "decide" || a.operation === "close-pr" ? gate : (task ?? r);
  if (!target) return blocked("project_unavailable");
  if (
    a.input.revision !== target.revision ||
    a.input.etag !== target.etag ||
    (gate &&
      (gate.decision ||
        gate.closedAt ||
        ((a.operation === "decide" || a.operation === "close-pr") && gate.digest !== a.input.digest)))
  ) {
    return unchanged({ kind: "stale", currentRevision: target.revision });
  }
  if (a.operation === "recreate-library") {
    if (!r.canImportLibrary) return blocked("library_import_unavailable");
    if (r.data.status !== "cancelled" || r.outsideStackChoice?.choice !== "wait")
      return blocked("not_applicable");
    if (r.outsideStackChoice.recreated_key) return blocked("not_applicable");
    const recreated = createSimulatedRequest(
      next,
      {
        title: r.title,
        description: r.description ?? undefined,
        workflow: r.workflow,
        touchesUi: r.flags.touches_ui,
        touchesBackend: r.flags.touches_backend ?? undefined,
        hasApprovedBaseline: r.flags.has_approved_baseline ?? undefined,
        designChoice: "always",
      },
      a,
    );
    r.outsideStackChoice.recreated_key = recreated.data.key;
    touch(r, a.at);
    return record({ key: recreated.data.key });
  }
  if (a.operation === "raise-budget") {
    const fund = fixtureBudget(next, r.data.request_id, a.at).funds.find((f) => f.scope === "request")!;
    const tokens = a.input.limitTokens;
    const minutes = a.input.limitMinutes;
    const currentMinutes =
      r.fixtureLimitMinutes ?? registry.workflows[r.workflow].budget?.max_minutes ?? null;
    if (
      (tokens === undefined && minutes === undefined) ||
      (tokens !== undefined &&
        (!Number.isSafeInteger(tokens) ||
          tokens < 1 ||
          tokens < fund.spent + fund.held ||
          (fund.limit !== null && tokens <= fund.limit))) ||
      (minutes !== undefined &&
        (!Number.isInteger(minutes) ||
          minutes < 1 ||
          minutes > 2147483647 ||
          (currentMinutes !== null && minutes <= currentMinutes)))
    )
      return blocked("not_applicable");
    if (tokens !== undefined) r.fixtureLimitTokens = tokens;
    if (minutes !== undefined) r.fixtureLimitMinutes = minutes;
    return record({ requestId: r.data.request_id, revision: r.revision });
  }
  if (a.operation === "decide") {
    if (!gate) return blocked("project_unavailable");
    if (r.data.status === "paused" || r.data.status === "cancelled" || r.data.status === "merged")
      return blocked("not_applicable");
    if (
      gate.gate === "plan" &&
      gate.outsideStacks?.length &&
      a.input.decision === "approve" &&
      !a.input.outsideStackChoice
    )
      return blocked("outside_stack_choice_required");
    if (a.input.outsideStackChoice && (gate.gate !== "plan" || !gate.outsideStacks?.length))
      return blocked("not_applicable");
    if (a.input.outsideStackChoice === "wait" && !gate.canImportLibrary)
      return blocked("library_import_unavailable");
    if (a.input.outsideStackChoice === "change" && !a.input.stackReplacement?.trim())
      return blocked("stack_replacement_required");
    if (a.input.decision === "request_changes" && !a.input.outsideStackChoice && !a.input.comment?.trim())
      return blocked("comment_required");
    const reasons = a.input.decision === "approve" ? approvalBlockers(next, r, gate) : [];
    if (
      a.input.decision === "approve" &&
      gate.gate === "design" &&
      next.designThreads?.some((t) => t.requestId === requestId && t.status === "open")
    )
      reasons.push("design_threads_open");
    if (reasons.length) return blocked(...reasons);
    return record({ decisionId: recordDecision(next, r, gate, a.input, a) });
  }
  if (a.operation === "close-pr") {
    if (!a.reason.trim()) return blocked("reason_required");
    if (r.data.status !== "pr_open") return blocked("not_applicable");
    next.gates.forEach((g) => {
      if (g.requestId === r.data.request_id && g.gate === "pr" && g.decision) g.active = false;
    });
    r.data.status = "cancelled";
    r.currentStageId = null;
    r.merge = null;
    cancelRemaining(next, r.data.request_id, a.at, "pr_closed");
  } else if (a.operation === "control") {
    const terminal = r.data.status === "merged" || r.data.status === "cancelled";
    if (terminal) return blocked("not_applicable");
    if (a.input.action === "pause") {
      if (r.data.status === "paused" || r.draft) return blocked("not_applicable");
      r.previousStatus ??= r.data.status;
      r.data.status = "paused";
    } else if (a.input.action === "resume") {
      if (r.draft) submitDraft(next, r, a);
      else if (r.data.status === "paused" && r.previousStatus) {
        r.data.status = r.blockedReason ? "blocked" : r.previousStatus;
        if (!r.blockedReason) r.previousStatus = null;
      } else return blocked("not_applicable");
    } else if (a.input.action === "retry") {
      if (r.data.status !== "failed" && r.data.status !== "blocked") return blocked("not_applicable");
      if (
        r.blockedReason === "reconciliation_required" ||
        next.attempts.some(
          (attempt) =>
            attempt.pendingTokens !== null &&
            next.stageRuns.some(
              (run) =>
                run.data.stage_run_id === attempt.data.stage_run_id && run.data.request_id === requestId,
            ),
        )
      )
        return blocked("reconciliation_required");
      if (
        next.tasks.some((task) => task.data.request_id === requestId && task.data.status === "failed") ||
        next.stageRuns.some(
          (run) =>
            run.data.request_id === requestId &&
            (run.data.status === "running" ||
              run.data.status === "queued" ||
              run.data.status === "waiting_approval"),
        ) ||
        pendingGates(next).some((gate) => gate.requestId === requestId)
      )
        return blocked("not_applicable");
      const step = r.steps[r.cursor];
      r.data.status =
        step && registry.workflows[r.workflow].planning.includes(step.stageId) ? "planning" : "running";
      r.blockedReason = null;
      r.previousStatus = null;
    } else {
      r.data.status = "cancelled";
      r.currentStageId = null;
      r.merge = null;
      cancelRemaining(next, r.data.request_id, a.at, "request_cancelled");
    }
  } else if (a.operation === "retry") {
    if (
      !task ||
      (task.data.status !== "failed" && task.data.status !== "blocked") ||
      r.data.status === "paused" ||
      r.data.status === "cancelled" ||
      r.data.status === "merged"
    )
      return blocked("not_applicable");
    if (
      !task.reconciled ||
      task.pendingTokens !== null ||
      next.attempts.some(
        (a) =>
          a.pendingTokens !== null &&
          next.stageRuns.some(
            (run) => run.data.stage_run_id === a.data.stage_run_id && run.data.request_id === requestId,
          ),
      )
    )
      return blocked("reconciliation_required");
    const limit = task.retryKind === "temporary" || task.retryKind === "scope" ? 1 : 2;
    const total = next.tasks
      .filter((t) => t.data.request_id === requestId)
      .reduce((sum, t) => sum + t.retryCount, 0);
    if (
      task.retryCounts[task.retryKind] >= limit ||
      total >= registry.workflows[r.workflow].max_extra_attempts_per_request
    )
      return blocked("retry_limit");
    if (task.reservedTokens !== null) return blocked("budget_exhausted");
    task.retryCount++;
    task.retryCounts[task.retryKind]++;
    task.data.status = "queued";
    goTo(next, r, registry.workflows[r.workflow].per_task[0], a, task.data.key);
  } else {
    if (r.draft || r.data.status === "paused" || r.data.status === "cancelled" || !r.currentStageId)
      return blocked("not_applicable");
    const pending = pendingGates(next).find((g) => g.requestId === requestId);
    if (pending) return blocked("waiting_on_gate");
    if (r.merge?.state === "waiting_github") {
      const run = next.stageRuns.findLast(
        (run) => run.data.request_id === requestId && registry.stages[run.data.stage_id].kind === "gate",
      );
      if (!run) return blocked("not_applicable");
      const approved = next.gates.find((g) => g.gateRunId === run.data.stage_run_id);
      if (!approved) return blocked("not_applicable");
      const reasons = approvalBlockers(next, r, approved);
      if (reasons.length) return blocked(...reasons);
      r.merge = {
        state: "merged",
        sha: r.headSha,
        receipt: systemRecord(next, r, run.data.stage_run_id, a, "merge_receipt"),
      };
      r.data.status = "merged";
    } else finishStage(next, r, a);
    r.cursor++;
    enterStage(next, r, a);
  }
  touch(r, a.at);
  return record({ requestId: r.data.request_id, revision: r.revision });
}
function cancelRemaining(
  s: StudioSnapshot,
  requestId: string,
  at: string,
  reason: "request_cancelled" | "pr_closed",
) {
  for (const gate of pendingGates(s).filter((g) => g.requestId === requestId)) {
    gate.state = "closed";
    gate.closedAt = at;
    gate.closedReason = reason;
  }
  for (const gate of s.gates.filter((g) => g.requestId === requestId && g.decision)) {
    if (gate.decision) gate.active = false;
  }
  for (const attempt of s.attempts.filter(
    (a) =>
      a.endedAt === null &&
      s.stageRuns.some((r) => r.data.stage_run_id === a.data.stage_run_id && r.data.request_id === requestId),
  )) {
    attempt.endedAt = at;
    attempt.pendingTokens = attempt.reservedTokens;
    attempt.reservedTokens = null;
  }
  s.tasks
    .filter((t) => t.data.request_id === requestId && t.data.status !== "completed")
    .forEach((t) => {
      t.data.status = "cancelled";
    });
  s.stageRuns
    .filter(
      (r) =>
        r.data.request_id === requestId &&
        (r.data.status === "running" || r.data.status === "queued" || r.data.status === "waiting_approval"),
    )
    .forEach((r) => {
      r.data.status = "cancelled";
    });
}
