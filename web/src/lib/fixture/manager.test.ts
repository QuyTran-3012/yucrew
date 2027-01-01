import { describe, expect, it } from "vitest";
import { createHarness } from "./test-harness";

describe("manager fixture", () => {
  it("offers fixing, asking, and done with both project-scoped sample questions", async () => {
    const h = createHarness();
    const snapshot = await h.client.snapshot(h.projectId);
    const request = (key: string) => snapshot.requests.find((r) => r.data.key === key)!.data.request_id;
    const fixing = await h.client.managerWork({ projectId: h.projectId, requestId: request("REQ-071") });
    const asking = await h.client.managerWork({ projectId: h.projectId, requestId: request("REQ-072") });
    const done = await h.client.managerWork({ projectId: h.projectId, requestId: request("REQ-073") });
    expect(fixing?.fixes[0].state).toBe("fixing");
    expect(asking?.question?.answered).toBeNull();
    expect(done?.fixes[0].state).toBe("resolved");
    const list = await h.client.managerQuestions();
    expect(list?.items).toHaveLength(2);
    expect(list?.items.map((item) => item.requestId)).toEqual(
      expect.arrayContaining([request("REQ-072"), request("REQ-078")]),
    );
    await expect(
      h.client.managerWork({ projectId: h.foreignProjectId, requestId: request("REQ-072") }),
    ).rejects.toThrow();
  });
  it("uses task keys and stages belonging to each request", async () => {
    const h = createHarness();
    const snapshot = await h.client.snapshot(h.projectId);
    for (const key of ["REQ-071", "REQ-072", "REQ-073"]) {
      const request = snapshot.requests.find((r) => r.data.key === key)!;
      const tasks = snapshot.tasks
        .filter((t) => t.data.request_id === request.data.request_id)
        .map((t) => t.data.key);
      const work = (await h.client.managerWork({
        projectId: h.projectId,
        requestId: request.data.request_id,
      }))!;
      for (const fix of work.fixes) {
        if (fix.taskKey) expect(tasks).toContain(fix.taskKey);
        if (fix.targetTaskKey) expect(tasks).toContain(fix.targetTaskKey);
        if (fix.stageId) expect(request.steps.some((step) => step.stageId === fix.stageId)).toBe(true);
      }
      for (const key of work.question?.stillRunning ?? []) expect(tasks).toContain(key);
    }
  });
  it("records once, keeps the other sample question open and fences a second answer", async () => {
    const h = createHarness();
    const snapshot = await h.client.snapshot(h.projectId);
    const requestId = snapshot.requests.find((r) => r.data.key === "REQ-072")!.data.request_id;
    const work = await h.client.managerWork({ projectId: h.projectId, requestId });
    const q = work!.question!;
    const input = {
      projectId: h.projectId,
      requestId,
      questionId: q.id,
      revision: q.revision,
      etag: q.etag,
      optionId: q.options[0].id,
      text: null,
    };
    const result = await h.client.answerManagerQuestion(input, "same-key");
    expect(result).toEqual({ kind: "recorded", value: { revision: q.revision + 1 } });
    expect(await h.client.answerManagerQuestion(input, "same-key")).toEqual(result);
    expect(await h.client.answerManagerQuestion(input, "new-key")).toEqual({
      kind: "refused",
      code: "already_answered",
    });
    expect(
      (await h.client.managerWork({ projectId: h.projectId, requestId }))?.question?.answered?.optionId,
    ).toBe(q.options[0].id);
    expect((await h.client.managerQuestions())?.items.map((item) => item.requestKey)).toEqual(["REQ-078"]);
  });
});

it("checks revision, answer shape, idempotency and shared fixture state", async () => {
  const h = createHarness();
  const requestId = (await h.client.snapshot(h.projectId)).requests.find((r) => r.data.key === "REQ-072")!
    .data.request_id;
  const question = (await h.client.managerWork({ projectId: h.projectId, requestId }))!.question!;
  const input = {
    projectId: h.projectId,
    requestId,
    questionId: question.id,
    revision: question.revision,
    etag: question.etag,
    optionId: null,
    text: "A different answer",
  };
  expect(await h.client.answerManagerQuestion({ ...input, etag: '"old"' }, "stale")).toEqual({
    kind: "stale",
  });
  expect(
    await h.client.answerManagerQuestion({ ...input, optionId: question.options[0].id }, "invalid"),
  ).toEqual({ kind: "refused", code: "invalid_answer" });
  expect(await h.client.answerManagerQuestion({ ...input, text: "" }, "empty")).toEqual({
    kind: "refused",
    code: "invalid_answer",
  });
  expect(await h.client.answerManagerQuestion({ ...input, text: "a".repeat(1001) }, "long")).toEqual({
    kind: "refused",
    code: "invalid_answer",
  });
  const result = await h.client.answerManagerQuestion(input, "key");
  expect(await h.secondTab().answerManagerQuestion(input, "key")).toEqual(result);
  expect(await h.secondTab().answerManagerQuestion({ ...input, text: "different" }, "key")).toEqual({
    kind: "refused",
    code: "idempotency_conflict",
  });
  expect(
    (await h.secondTab().managerWork({ projectId: h.projectId, requestId }))?.question?.answered?.text,
  ).toBe(input.text);
  await expect(
    h.client.answerManagerQuestion({ ...input, projectId: h.foreignProjectId }, "foreign"),
  ).rejects.toThrow();
});
