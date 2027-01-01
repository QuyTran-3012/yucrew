import type { NewRequest, RequestView, StudioSnapshot } from "../studio-client";
import { registry, resolveStages } from "../registry";
import { sha, etag } from "./state";
import { finishStage } from "./progression";
import { enterStage, type Context } from "./stage-entry";
export function createSimulatedRequest(
  s: StudioSnapshot,
  input: NewRequest,
  ctx: Context,
  alias?: string,
  number?: number,
  currentState?: RequestView["fixtureCurrentState"],
): RequestView {
  const keyNumber = number ?? Math.max(0, ...s.requests.map((r) => Number(r.data.key.slice(4)))) + 1;
  const key = `REQ-${String(keyNumber).padStart(3, "0")}`;
  const id = `${ctx.id}-request`;
  const taskNumber = Math.max(411, ...s.tasks.map((t) => Number(t.data.key.slice(5)))) + 1;
  const taskKey = `TASK-${taskNumber}`;
  const flags = {
    touches_ui: input.touchesUi,
    touches_backend: input.touchesBackend ?? !input.touchesUi,
    has_approved_baseline: input.hasApprovedBaseline ?? false,
    ...(input.designChoice
      ? {
          design_choice: input.designChoice,
          design:
            s.repositoryHasCode === false
              ? ("full" as const)
              : input.designChoice === "always"
                ? ("delta" as const)
                : ("none" as const),
          design_large: false,
        }
      : {}),
  };
  const request: RequestView = {
    data: { project_id: s.projectId, request_id: id, revision: 1, status: "planning", key },
    revision: 1,
    etag: etag(id, 1),
    title: input.title.trim(),
    ...(currentState ? { fixtureCurrentState: currentState } : {}),
    description: input.description?.trim() || null,
    workflow: input.workflow,
    flags,
    createdAt: ctx.at,
    updatedAt: ctx.at,
    draft: input.draft ?? false,
    currentStageId: null,
    cursor: 0,
    steps: resolveStages(input.workflow, flags, [taskKey]),
    plans: [],
    designFeedback: null,
    designReview: { state: "not_needed", findings: [], leftAfterRepair: false, sameCli: null },
    designs: [],
    carryovers: [],
    headSha: sha({ project: s.projectId, title: input.title, workflow: input.workflow, key }),
    baseSha: currentState?.baseSha ?? sha(1),
    previousStatus: null,
    blockedFund: null,
    quotaWait: null,
    merge: null,
  };
  s.requests.push(request);
  if (!request.draft) submitDraft(s, request, ctx, alias);
  return request;
}
export function submitDraft(s: StudioSnapshot, r: RequestView, ctx: Context, alias?: string) {
  r.draft = false;
  const planning = registry.workflows[r.workflow].planning;
  while (r.cursor < planning.length) {
    enterStage(s, r, ctx, alias);
    if (r.currentStageId && registry.stages[r.currentStageId].kind === "gate") break;
    finishStage(s, r, ctx);
    r.cursor++;
  }
}
