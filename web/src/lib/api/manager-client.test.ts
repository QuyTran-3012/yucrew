import { describe, expect, it, vi } from "vitest";
import { managerApi } from "./manager-client";

function setup(response: Response | Error) {
  const request =
    response instanceof Error ? vi.fn().mockRejectedValue(response) : vi.fn().mockResolvedValue(response);
  const transport = { request, json: (r: Response) => r.json(), token: vi.fn().mockResolvedValue("csrf") };
  return { client: managerApi(transport), request };
}
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const input = {
  projectId: "p /",
  requestId: "r /",
  questionId: "q",
  revision: 4,
  etag: '"v4"',
  optionId: "a",
  text: null,
};
describe("manager API", () => {
  it("treats missing endpoints as no block", async () => {
    const { client, request } = setup(new Response(null, { status: 404 }));
    await expect(client.managerWork({ projectId: "p /", requestId: "r /" })).resolves.toBeNull();
    await expect(client.managerQuestions()).resolves.toBeNull();
    expect(request.mock.calls.map((c) => c[0])).toEqual([
      "/api/v1/projects/p%20%2F/requests/r%20%2F/manager",
      "/api/v1/manager/questions",
    ]);
  });
  it("reads both GET responses and propagates other failures", async () => {
    const work = { enabled: true, used: 0, limit: 10, perTask: 3, fixes: [], question: null };
    const a = setup(json(work));
    await expect(a.client.managerWork({ projectId: "p", requestId: "r" })).resolves.toEqual(work);
    const b = setup(json({ items: [] }));
    await expect(b.client.managerQuestions()).resolves.toEqual({ items: [] });
    const c = setup(json({}, 403));
    await expect(c.client.managerQuestions()).rejects.toThrow("response_lost");
  });
  it("posts the answer with fencing and idempotency headers", async () => {
    const { client, request } = setup(json({ revision: 5 }));
    await expect(client.answerManagerQuestion(input, "key")).resolves.toEqual({
      kind: "recorded",
      value: { revision: 5 },
    });
    expect(request).toHaveBeenCalledWith("/api/v1/projects/p%20%2F/requests/r%20%2F/manager/answer", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": "key",
        "If-Match": '"v4"',
        "X-CSRF-Token": "csrf",
      },
      body: JSON.stringify({ questionId: "q", revision: 4, optionId: "a", text: null }),
    });
  });
  it("distinguishes changed, already answered and unknown outcomes", async () => {
    await expect(setup(json({}, 412)).client.answerManagerQuestion(input, "k")).resolves.toEqual({
      kind: "stale",
    });
    await expect(
      setup(json({ code: "already_answered" }, 409)).client.answerManagerQuestion(input, "k"),
    ).resolves.toEqual({ kind: "refused", code: "already_answered" });
    await expect(setup(new Error("lost")).client.answerManagerQuestion(input, "k")).rejects.toThrow(
      "response_lost",
    );
    await expect(setup(json({}, 200)).client.answerManagerQuestion(input, "k")).rejects.toThrow(
      "response_lost",
    );
    await expect(setup(json({}, 500)).client.answerManagerQuestion(input, "k")).rejects.toThrow(
      "response_lost",
    );
  });
});
