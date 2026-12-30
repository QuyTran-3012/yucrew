import { describe, expect, it, vi } from "vitest";
import { createApiClient } from "./api-client";

const subject = {
  version: "a".repeat(64),
  configuration: "b".repeat(64),
  prompts: "c".repeat(64),
  skills: "d".repeat(64),
  compiler: "e".repeat(64),
  extractor: "1",
  models: [],
};
const view = { revision: 3, active: subject, installed: subject, known: [], history: [], nextCursor: null };

function harness(answer: (path: string, init?: RequestInit) => Response) {
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = new URL(String(input));
    if (url.pathname === "/api/v1/session")
      return Response.json({ csrfToken: "csrf", actor: { id: "a", kind: "manager" } });
    return answer(url.pathname + url.search, init);
  });
  const client = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    eventSource: () => {
      throw new Error("unused");
    },
    online: () => true,
  });
  return { client, fetcher };
}

describe("evaluation API client", () => {
  it("reads each view from its route and keeps the version ETag", async () => {
    const paths: string[] = [];
    const h = harness((path) => {
      paths.push(path);
      return Response.json(path.endsWith("/cases") ? { cases: [{ id: "x" }] } : view, {
        headers: { ETag: '"v-3"' },
      });
    });
    expect(await h.client.evaluationCases()).toEqual([{ id: "x" }]);
    await h.client.evaluationCase("intake accept", "1", "7");
    await h.client.evaluationComparison("a", "b");
    await h.client.officeComparison();
    await h.client.releaseView();
    expect(await h.client.evaluationVersion()).toEqual({ ...view, etag: '"v-3"' });
    await h.client.evaluationVersion("2");
    expect(paths).toEqual([
      "/api/v1/evaluations/cases",
      "/api/v1/evaluations/cases/intake%20accept/1?cursor=7",
      "/api/v1/evaluations/compare?left=a&right=b",
      "/api/v1/evaluations/office",
      "/api/v1/evaluations/release",
      "/api/v1/evaluations/version",
      "/api/v1/evaluations/version?cursor=2",
    ]);
    expect(await h.client.viewerKind()).toBe("manager");
  });

  it("keeps the codes of 503 and 404 answers", async () => {
    const h = harness((path) =>
      path.endsWith("/release")
        ? Response.json({ code: "matrix_unavailable" }, { status: 503 })
        : Response.json({ code: "not_found" }, { status: 404 }),
    );
    await expect(h.client.releaseView()).rejects.toThrow("matrix_unavailable");
    await expect(h.client.officeComparison()).rejects.toThrow("evaluation_unavailable");
  });
});
