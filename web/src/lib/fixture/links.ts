import type { StudioSnapshot } from "../studio-client";
import { pendingGates } from "../studio-client";
import { isStageId, isWorkflow, registry, resolveStages } from "../registry";
import { canonical } from "./state";
import { orderedTasks } from "./tasks";
let linkError = "";
export function linkErrors(): string {
  return linkError;
}
function fail(rule: number): false {
  linkError = `invalid_links_rule_${rule}`;
  return false;
}
export function validLinks(s: StudioSnapshot): boolean {
  linkError = "";
  const requests = new Map(s.requests.map((r) => [r.data.request_id, r]));
  const tasks = new Map(s.tasks.map((t) => [t.data.task_id, t]));
  const runs = new Map(s.stageRuns.map((r) => [r.data.stage_run_id, r]));
  const attempts = new Map(s.attempts.map((a) => [a.data.attempt_id, a]));
  const artifacts = new Map(s.artifacts.map((a) => [a.data.id, a]));
  if (
    requests.size !== s.requests.length ||
    tasks.size !== s.tasks.length ||
    runs.size !== s.stageRuns.length ||
    attempts.size !== s.attempts.length ||
    artifacts.size !== s.artifacts.length ||
    new Set(s.gates.map((g) => g.gateRunId)).size !== s.gates.length ||
    new Set(s.tasks.map((t) => t.data.key)).size !== s.tasks.length
  )
    return fail(16);
  for (const r of s.requests) {
    if (
      r.data.project_id !== s.projectId ||
      r.data.revision !== r.revision ||
      !isWorkflow(r.workflow) ||
      (r.currentStageId !== null && !isStageId(r.currentStageId))
    )
      return fail(18);
    const plan = r.plans.at(-1)?.data;
    let keys: string[];
    try {
      keys = plan
        ? orderedTasks(plan).map((t) => t.key)
        : r.steps
            .flatMap((step) => (step.taskKey ? [step.taskKey] : []))
            .filter((k, i, all) => all.indexOf(k) === i);
      if (canonical(resolveStages(r.workflow, r.flags, keys)) !== canonical(r.steps)) return fail(22);
    } catch {
      return fail(23);
    }
    if (
      plan &&
      plan.tasks.some(
        (t) => !s.tasks.some((v) => v.data.request_id === r.data.request_id && v.data.key === t.key),
      )
    )
      return fail(24);
    for (const p of r.plans)
      if (
        artifacts.get(p.artifactId)?.content.kind !== "plan" ||
        p.revision !== p.data.version ||
        canonical(artifacts.get(p.artifactId)?.content.value) !== canonical(p.data)
      )
        return fail(25);
    for (const design of r.designs)
      if (design.artifactIds.some((id) => artifacts.get(id)?.data.request_id !== r.data.request_id))
        return fail(26);
    for (const c of r.carryovers)
      if (!s.gates.some((g) => g.decisionId === c.data.approval_id && g.requestId === r.data.request_id))
        return fail(27);
    const pending = pendingGates(s).filter((g) => g.requestId === r.data.request_id);
    if (
      pending.length > 1 ||
      (pending.length > 0 && !["waiting_approval", "pr_open", "paused"].includes(r.data.status))
    )
      return fail(29);
    if (r.data.status === "waiting_approval" && pending.length !== 1) return fail(30);
    if (r.data.status === "pr_open" && !r.merge && pending.length !== 1) return fail(31);
    if (r.data.status === "cancelled" && pending.length !== 0) return fail(32);
  }
  for (const t of s.tasks)
    if (
      t.data.project_id !== s.projectId ||
      !requests.has(t.data.request_id) ||
      t.revision !== t.data.revision
    )
      return fail(34);
  for (const run of s.stageRuns) {
    if (
      run.data.project_id !== s.projectId ||
      !requests.has(run.data.request_id) ||
      !isStageId(run.data.stage_id) ||
      run.revision !== run.data.revision ||
      (run.data.scope === "task"
        ? !run.data.task_id || tasks.get(run.data.task_id)?.data.request_id !== run.data.request_id
        : run.data.task_id != null)
    )
      return fail(36);
    if (registry.stages[run.data.stage_id].kind === "gate" && run.data.status !== "skipped") {
      if (!s.gates.some((g) => g.gateRunId === run.data.stage_run_id)) return fail(37);
    } else if (
      run.data.status !== "skipped" &&
      !s.attempts.some((a) => a.data.stage_run_id === run.data.stage_run_id)
    )
      return fail(38);
  }
  for (const a of s.attempts) {
    const run = runs.get(a.data.stage_run_id);
    if (!run) return fail(41);
    if (
      a.inputArtifactIds.some((id) => artifacts.get(id)?.data.request_id !== run.data.request_id) ||
      a.outputArtifactIds.some((id) => artifacts.get(id)?.data.attempt_id !== a.data.attempt_id)
    )
      return fail(42);
    if (
      registry.stages[run.data.stage_id].kind !== "llm" &&
      (a.data.model !== null || a.data.cli !== null || a.usage !== null)
    )
      return fail(43);
    if (
      a.usage?.some(
        (u) =>
          u.attempt_id !== a.data.attempt_id ||
          u.request_id !== run.data.request_id ||
          u.project_id !== s.projectId,
      )
    )
      return fail(44);
    if (
      a.checkpoint &&
      (a.checkpoint.stage_run_id !== run.data.stage_run_id ||
        a.checkpoint.request_id !== run.data.request_id ||
        a.checkpoint.project_id !== s.projectId)
    )
      return fail(45);
  }
  for (const a of s.artifacts) {
    const attempt = attempts.get(a.data.attempt_id);
    if (
      a.data.project_id !== s.projectId ||
      !requests.has(a.data.request_id) ||
      runs.get(a.data.stage_run_id)?.data.request_id !== a.data.request_id ||
      attempt?.data.stage_run_id !== a.data.stage_run_id ||
      !attempt.outputArtifactIds.includes(a.data.id)
    )
      return fail(49);
    if (a.content.kind === "evidence") {
      const e = a.content.value;
      for (const id of [
        e.verify_id,
        e.security_id,
        e.review_id,
        ...(e.browser_qa_id ? [e.browser_qa_id] : []),
        ...e.criteria.flatMap((c) => c.artifact_ids),
      ]) {
        const source = artifacts.get(id);
        if (!source || source.data.request_id !== a.data.request_id || source.data.head_sha !== e.head_sha)
          return fail(53);
      }
      const acceptance = s.artifacts.findLast(
        (v) => v.data.request_id === a.data.request_id && v.content.kind === "acceptance",
      );
      if (
        acceptance?.content.kind !== "acceptance" ||
        canonical(e.criteria.map((c) => c.id).sort()) !==
          canonical(acceptance.content.value.criteria.map((c) => c.id).sort())
      )
        return fail(56);
    }
  }
  for (const g of s.gates) {
    const run = runs.get(g.gateRunId);
    if (
      g.projectId !== s.projectId ||
      run?.data.request_id !== g.requestId ||
      (g.state === "closed" && !g.closedAt)
    )
      return fail(61);
    if (
      g.decision &&
      (g.approval.gate_run_id !== g.gateRunId ||
        g.approval.revision !== g.targetRevision ||
        g.approval.request_id !== g.requestId ||
        g.approval.project_id !== s.projectId)
    )
      return fail(62);
    if (g.state === "pending" && run.data.status !== "waiting_approval") return fail(63);
  }
  return s.events.every(
    (e, i) =>
      e.project_id === s.projectId &&
      e.stream_seq <= s.streamSeq &&
      (i === 0 || e.stream_seq > s.events[i - 1].stream_seq),
  );
}
