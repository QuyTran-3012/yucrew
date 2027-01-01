import type { ManagerClient, ManagerFix, ManagerQuestion, ManagerWork } from "../manager-work";
import type { StudioSnapshot } from "../studio-client";
import { fixtureManagerQuestion } from "./manager-question";
import type { FixtureOptions } from "./fixture-client";

const storageKey = "aegisflow-fixture-manager";
type Stored = {
  answers: Record<string, ManagerQuestion["answered"]>;
  commands: Record<string, { body: string; revision: number }>;
};
export function managerFixture(
  options: FixtureOptions,
  projectIds: readonly string[],
  snapshot: (id: string) => StudioSnapshot,
): ManagerClient {
  function read(): Stored {
    try {
      const raw = options.storage.getItem(storageKey);
      return raw ? (JSON.parse(raw) as Stored) : { answers: {}, commands: {} };
    } catch {
      return { answers: {}, commands: {} };
    }
  }
  function work(projectId: string, requestId: string): ManagerWork | null {
    const snap = snapshot(projectId);
    const request = snap.requests.find((r) => r.data.request_id === requestId);
    if (
      !request ||
      projectId !== "fixture-workspace" ||
      !["REQ-071", "REQ-072", "REQ-073", "REQ-078"].includes(request.data.key)
    )
      return null;
    const asking = request.data.key === "REQ-072" || request.data.key === "REQ-078";
    const fixing = request.data.key === "REQ-071";
    const answered = read().answers[`${projectId}:${requestId}`] ?? null;
    const tasks = snap.tasks.filter((task) => task.data.request_id === requestId);
    const baseQuestion = fixtureManagerQuestion(projectId, request.data.key, "en");
    const question = baseQuestion
      ? {
          ...baseQuestion,
          taskKey: request.steps.find((step) => step.taskKey !== null)?.taskKey ?? null,
          stillRunning: tasks.filter((task) => task.data.status === "running").map((task) => task.data.key),
          answered,
          revision: answered ? baseQuestion.revision + 1 : baseQuestion.revision,
          etag: answered ? '"fixture-question:2"' : baseQuestion.etag,
          canAnswer: !answered,
        }
      : null;
    const failedAttempt = snap.attempts.find(
      (attempt) =>
        snap.stageRuns.some(
          (run) => run.data.request_id === requestId && run.data.stage_run_id === attempt.data.stage_run_id,
        ) && attempt.data.error_kind,
    );
    const failedRun = snap.stageRuns.find(
      (item) => item.data.stage_run_id === failedAttempt?.data.stage_run_id,
    );
    const stage = failedRun?.data.stage_id ?? request.steps.find((step) => !step.skipped)?.stageId ?? null;
    const run =
      failedRun ??
      snap.stageRuns.find((item) => item.data.request_id === requestId && item.data.stage_id === stage);
    const first: ManagerFix = {
      id: `${requestId}:fix`,
      at: "2026-12-29T07:32:00Z",
      endedAt: fixing ? null : "2026-12-29T07:35:00Z",
      state: fixing ? "fixing" : asking && !answered ? "asking" : "resolved",
      source: "llm",
      taskKey:
        request.steps.find((step) => step.stageId === stage && step.taskKey)?.taskKey ??
        tasks[0]?.data.key ??
        null,
      stageId: stage,
      runId: run?.data.stage_run_id ?? null,
      errorKind: failedAttempt?.data.error_kind ?? "test_fail",
      cause: asking
        ? "The plan and acceptance criteria describe different filters."
        : "The list expects a different date type from the API.",
      action: asking ? "ask_owner" : "back_to_task",
      targetTaskKey: asking ? null : (tasks[0]?.data.key ?? null),
      guidance: null,
      evidence: [{ path: "src/lib/notes.ts", line: 41, text: "Type mismatch in the date field." }],
      account: { id: "fixture-manager-account", label: "Claude 1", cli: "claude", model: "sample-strong" },
      tokens: 21400,
      current:
        fixing && run && stage ? { runId: run.data.stage_run_id, taskKey: null, stageId: stage } : null,
    };
    const rule: ManagerFix = {
      ...first,
      id: `${requestId}:rule`,
      at: "2026-12-29T07:02:00Z",
      endedAt: "2026-12-29T07:03:00Z",
      state: "resolved",
      source: "rule",
      errorKind: failedAttempt?.data.error_kind ?? "test_fail",
      cause: null,
      action: "wait_and_check",
      targetTaskKey: null,
      evidence: [],
      account: null,
      tokens: null,
      current: null,
    };
    return { enabled: true, used: 1, limit: 10, perTask: 3, fixes: [first, rule], question };
  }
  return {
    async managerWork({ projectId, requestId }) {
      return work(projectId, requestId);
    },
    async managerQuestions() {
      const items = projectIds.flatMap((projectId) => {
        const snap = snapshot(projectId);
        return snap.requests.flatMap((request) => {
          const question = work(projectId, request.data.request_id)?.question;
          return question && !question.answered
            ? [
                {
                  projectId,
                  projectName: snap.projectName,
                  requestId: request.data.request_id,
                  requestKey: request.data.key,
                  title: request.title,
                  question,
                },
              ]
            : [];
        });
      });
      return { items };
    },
    async answerManagerQuestion(input, key) {
      if (!options.online()) return { kind: "refused", code: "offline" };
      if (!options.locks) return { kind: "refused", code: "locks_unavailable" };
      return options.locks.request("aegisflow-fixture-manager", async () => {
        const question = work(input.projectId, input.requestId)?.question;
        if (!question) return { kind: "refused", code: "missing" };
        const state = read();
        const commandKey = JSON.stringify([input.projectId, input.requestId, key]);
        const body = JSON.stringify(input);
        const previous = state.commands[commandKey];
        if (previous)
          return previous.body === body
            ? { kind: "recorded", value: { revision: previous.revision } }
            : { kind: "refused", code: "idempotency_conflict" };
        if (question.answered) return { kind: "refused", code: "already_answered" };
        if (!question.canAnswer) return { kind: "refused", code: "not_allowed" };
        if (
          question.id !== input.questionId ||
          question.revision !== input.revision ||
          question.etag !== input.etag
        )
          return { kind: "stale" };
        const option =
          input.optionId !== null &&
          input.text === null &&
          question.options.some((item) => item.id === input.optionId);
        const text =
          input.optionId === null &&
          input.text !== null &&
          input.text.trim().length > 0 &&
          input.text.length <= 1000;
        if (!option && !text) return { kind: "refused", code: "invalid_answer" };
        const revision = question.revision + 1;
        state.answers[`${input.projectId}:${input.requestId}`] = {
          optionId: input.optionId,
          text: input.text,
          at: options.clock(),
        };
        state.commands[commandKey] = { body, revision };
        options.storage.setItem(storageKey, JSON.stringify(state));
        return { kind: "recorded", value: { revision } };
      });
    },
  };
}
