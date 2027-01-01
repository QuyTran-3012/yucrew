import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchRead } from "./retry";
import { createApiClient } from "./api-client";
import type { EventSourceLike } from "./event-stream";

class FakeEventSource implements EventSourceLike {
  readyState = 1;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  private listeners = new Map<string, (event: MessageEvent<string>) => void>();
  close() {
    this.closed = true;
    this.readyState = 2;
  }
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
    this.listeners.set(type, listener);
  }
  emit(type: string, data: unknown, id = "") {
    this.listeners.get(type)?.({ type, data: JSON.stringify(data), lastEventId: id } as MessageEvent<string>);
  }
}

const snapshot = (streamSeq: number) => ({
  projectId: "project/1",
  projectName: "Notes",
  streamSeq,
  requests: [],
  tasks: [],
  gates: [],
  stageRuns: [],
  attempts: [],
  artifacts: [],
  events: [],
  managerDecisions: [],
  fleet: [],
  commandLog: [],
  diffs: [],
  prChecks: [],
});

function harness(responses: Response[] = [], onSessionEnded?: () => void) {
  const sources: FakeEventSource[] = [];
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const path = new URL(String(input)).pathname;
    if (path === "/api/v1/session" && !init?.method) return Response.json({ csrfToken: "csrf" });
    return responses.shift() ?? Response.json(snapshot(1));
  });
  const client = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    eventSource: () => {
      const source = new FakeEventSource();
      sources.push(source);
      return source;
    },
    online: () => true,
    onSessionEnded,
  });
  return { client, fetcher, sources };
}

describe("API StudioClient", () => {
  it.each([
    ["invalid_credentials", 401, 0],
    ["unauthorized", 401, 1],
    ["login_throttled", 429, 0],
  ])("tells a wrong password from an ended session: %s", async (code, status, ended) => {
    const onSessionEnded = vi.fn();
    const h = harness([Response.json({ code }, { status })], onSessionEnded);
    await expect(
      h.client.changePasswordLogin({
        required: false,
        password: "typed",
        revision: 0,
        etag: '"e"',
        idempotencyKey: "k",
      }),
    ).rejects.toMatchObject({ code });
    expect(onSessionEnded).toHaveBeenCalledTimes(ended);
  });
  it("reads and writes design threads with revision and precondition", async () => {
    const h = harness([
      Response.json([]),
      Response.json({ kind: "recorded", value: {} }),
      Response.json({ kind: "stale", current_revision: 2 }, { status: 412 }),
    ]);
    expect(await h.client.designThreads("p/1", "r/1")).toEqual([]);
    await h.client.openDesignThread({
      projectId: "p/1",
      requestId: "r/1",
      idempotencyKey: "open",
      targetKind: "component",
      targetId: "Button",
      body: "Please revise",
      digest: "a".repeat(64),
    });
    const open = h.fetcher.mock.calls.find(
      ([url, init]) => String(url).includes("design-threads") && init?.method === "POST",
    );
    expect(String(open?.[0])).toContain("/projects/p%2F1/requests/r%2F1/design-threads");
    expect(JSON.parse(String(open?.[1]?.body))).toEqual({
      targetKind: "component",
      targetId: "Button",
      body: "Please revise",
      digest: "a".repeat(64),
    });
    const result = await h.client.closeDesignThread({
      projectId: "p/1",
      requestId: "r/1",
      threadId: "t/1",
      idempotencyKey: "close",
      revision: 1,
      etag: '"v1"',
      reason: "Done",
    });
    expect(result).toEqual({ kind: "stale", currentRevision: 2 });
    const close = h.fetcher.mock.calls.at(-1);
    expect(String(close?.[0])).toContain("/design-threads/t%2F1/close");
    expect(JSON.parse(String(close?.[1]?.body))).toEqual({ revision: 1, reason: "Done" });
    expect(new Headers(close?.[1]?.headers).get("If-Match")).toBe('"v1"');
    expect(new Headers(close?.[1]?.headers).get("Idempotency-Key")).toBe("close");
  });

  it("opens, reads the ETag, and closes a preview", async () => {
    const opened = {
      id: "1234567890abcdef",
      origin: "https://pv-1234567890abcdef.localhost:8444",
      token: "once",
      expiresAt: "2027-01-01T00:00:00Z",
    };
    const h = harness([
      Response.json({ kind: "recorded", value: opened }),
      Response.json(
        { id: opened.id, status: "ready", reason: null, expiresAt: opened.expiresAt, mode: "route" },
        { headers: { ETag: '"v1"' } },
      ),
      Response.json({ kind: "recorded", value: {} }),
    ]);
    expect(await h.client.openPreview({ projectId: "p", requestId: "r", idempotencyKey: "open" })).toEqual({
      kind: "recorded",
      value: opened,
    });
    expect((await h.client.currentPreview("p", "r")).etag).toBe('"v1"');
    await h.client.closePreview({
      projectId: "p",
      requestId: "r",
      previewId: opened.id,
      etag: '"v1"',
      idempotencyKey: "close",
    });
    const call = h.fetcher.mock.calls.at(-1);
    expect(call?.[1]?.method).toBe("DELETE");
    expect(new Headers(call?.[1]?.headers).get("If-Match")).toBe('"v1"');
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("retries a failed GET after 300ms", async () => {
    vi.useFakeTimers();
    const h = harness([Response.json({ profiles: [], accounts: [], slots: { inUse: null, limit: 3 } })]);
    h.fetcher
      .mockRejectedValueOnce(new TypeError("network"))
      .mockResolvedValueOnce(Response.json({ ok: true }));
    const pending = h.client.runtime();
    await vi.advanceTimersByTimeAsync(299);
    expect(h.fetcher).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    await expect(pending).resolves.toEqual({ ok: true });
    expect(h.fetcher).toHaveBeenCalledTimes(2);
  });

  it("returns the known error after five failed GET attempts", async () => {
    vi.useFakeTimers();
    const h = harness();
    h.fetcher.mockRejectedValue(new TypeError("network"));
    const pending = h.client.runtime();
    const assertion = expect(pending).rejects.toThrow("response_lost");
    await vi.advanceTimersByTimeAsync(5500);
    await assertion;
    expect(h.fetcher).toHaveBeenCalledTimes(5);
  });

  it("maps pause preview and sends the confirmed digest with its idempotency key", async () => {
    const preview = { digest: "shown-digest", requests: [], inProgress: [] };
    const h = harness();
    h.fetcher.mockImplementation(async (input, init) => {
      const path = new URL(String(input)).pathname;
      if (path === "/api/v1/session") return Response.json({ csrfToken: "csrf" });
      if (path.endsWith("/requests/pause-all") && init?.method === "POST")
        return Response.json({ kind: "recorded", value: { results: [] } });
      if (path.endsWith("/requests/pause-all")) return Response.json(preview);
      return Response.json(snapshot(1));
    });
    await expect(h.client.pausePreview("project/1")).resolves.toEqual(preview);
    await h.client.pauseAll({ projectId: "project/1", digest: "shown-digest", idempotencyKey: "pause-key" });
    const post = h.fetcher.mock.calls.find(([, init]) => init?.method === "POST");
    expect(post?.[0]).toContain("/api/v1/projects/project%2F1/requests/pause-all");
    expect(new Headers(post?.[1]?.headers).get("Idempotency-Key")).toBe("pause-key");
    expect(post?.[1]?.body).toBe(JSON.stringify({ digest: "shown-digest" }));
  });

  it("repeats a POST with the same idempotency key after a TypeError", async () => {
    vi.useFakeTimers();
    const h = harness();
    h.fetcher.mockImplementationOnce(async () => Response.json({ csrfToken: "csrf" }));
    h.fetcher.mockRejectedValueOnce(new TypeError("network"));
    h.fetcher.mockImplementationOnce(async () =>
      Response.json({ kind: "recorded", value: { requestId: "r", revision: 1 } }),
    );
    const pending = h.client.createRequest({
      projectId: "p",
      idempotencyKey: "post-key",
      title: "T",
      workflow: "small-change",
      touchesUi: false,
    });
    await vi.advanceTimersByTimeAsync(300);
    expect((await pending).kind).toBe("recorded");
    const posts = h.fetcher.mock.calls.filter((call) => call[1]?.method === "POST");
    expect(posts.map((call) => new Headers(call[1]?.headers).get("Idempotency-Key"))).toEqual([
      "post-key",
      "post-key",
    ]);
  });

  it("reads again when the connection drops while the body is arriving", async () => {
    vi.useFakeTimers();
    const broken = new Response(
      new ReadableStream({ start: (controller) => controller.error(new TypeError("network")) }),
    );
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(broken)
      .mockResolvedValueOnce(Response.json({ ok: true }));
    const pending = fetchRead(fetcher, "/x", {});
    await vi.advanceTimersByTimeAsync(300);
    expect(await (await pending).json()).toEqual({ ok: true });
  });

  it("never repeats a write without an idempotency key", async () => {
    const fetcher = vi.fn<typeof fetch>().mockRejectedValue(new TypeError("network"));
    await expect(fetchRead(fetcher, "/x", { method: "POST" })).rejects.toThrow("network");
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it("reads runtime with a GET request", async () => {
    const data = { profiles: [], accounts: [], slots: { inUse: null, limit: 3 } };
    const h = harness([Response.json(data)]);
    expect(await h.client.runtime()).toEqual(data);
    expect(h.fetcher).toHaveBeenCalledWith(
      "http://localhost/api/v1/runtime",
      expect.objectContaining({ credentials: "same-origin" }),
    );
  });
  it("reads service health without a project", async () => {
    const value = { worker: "lost", servicePaused: true, lastSeenAt: null };
    const h = harness([Response.json(value)]);
    expect(await h.client.serviceHealth()).toEqual(value);
    expect(new URL(String(h.fetcher.mock.calls[0][0])).pathname).toBe("/api/v1/service-health");
  });
  it("never repeats a POST after a network failure or reconnect", async () => {
    const h = harness();
    h.fetcher.mockImplementationOnce(async () => Response.json({ csrfToken: "csrf" }));
    h.fetcher.mockImplementationOnce(async () => {
      throw new Error("network");
    });
    await expect(
      h.client.createRequest({
        projectId: "p",
        idempotencyKey: "k",
        title: "T",
        workflow: "small-change",
        touchesUi: false,
      }),
    ).rejects.toThrow("response_lost");
    expect(h.fetcher.mock.calls.filter((call) => call[1]?.method === "POST")).toHaveLength(1);
  });

  it("sends the seen etag as If-Match and omits it when empty", async () => {
    const h = harness([
      Response.json({ kind: "recorded", value: { key: "REQ-1" } }),
      Response.json({ kind: "recorded", value: { key: "REQ-2" } }),
    ]);
    await h.client.createRequest({
      projectId: "p",
      idempotencyKey: "a",
      title: "T",
      workflow: "small-change",
      touchesUi: false,
      etag: '"etag"',
    } as Parameters<typeof h.client.createRequest>[0]);
    await h.client.createRequest({
      projectId: "p",
      idempotencyKey: "b",
      title: "T",
      workflow: "small-change",
      touchesUi: false,
      etag: "",
    } as Parameters<typeof h.client.createRequest>[0]);
    expect(h.fetcher.mock.calls[1][1]?.headers).toMatchObject({ "If-Match": '"etag"' });
    expect(new Headers(h.fetcher.mock.calls[2][1]?.headers).has("If-Match")).toBe(false);
  });

  it("locks writes after a sequence gap until the snapshot is reloaded", async () => {
    const h = harness([
      Response.json(snapshot(1)),
      Response.json(snapshot(3)),
      Response.json({ kind: "recorded", value: { key: "REQ-1" } }),
    ]);
    await h.client.snapshot("p");
    const stop = h.client.subscribe("p", 1, () => {});
    h.sources[0].emit("change", { stream_seq: 3 }, "3");
    await vi.waitFor(() =>
      expect(
        h.client.createRequest({
          projectId: "p",
          idempotencyKey: "gap",
          title: "T",
          workflow: "small-change",
          touchesUi: false,
        }),
      ).resolves.toEqual({ kind: "blocked", reasons: ["stream_gap"] }),
    );
    expect(h.fetcher).toHaveBeenCalledTimes(1);
    await h.client.snapshot("p");
    expect(
      (
        await h.client.createRequest({
          projectId: "p",
          idempotencyKey: "ok",
          title: "T",
          workflow: "small-change",
          touchesUi: false,
        })
      ).kind,
    ).toBe("recorded");
    stop();
  });

  it("keeps writes locked when a background refresh finishes after a gap", async () => {
    let answer!: (response: Response) => void;
    const h = harness([Response.json(snapshot(1))]);
    await h.client.snapshot("p");
    h.fetcher.mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)));
    const stop = h.client.subscribe("p", 1, () => {});
    h.sources[0].emit("change", {}, "2");
    h.sources[0].emit("change", {}, "4");
    answer(Response.json(snapshot(4)));
    await new Promise((resolve) => setTimeout(resolve, 10));
    await expect(
      h.client.createRequest({
        projectId: "p",
        idempotencyKey: "k",
        title: "T",
        workflow: "small-change",
        touchesUi: false,
      }),
    ).resolves.toEqual({ kind: "blocked", reasons: ["stream_gap"] });
    stop();
  });

  it("coalesces a burst of in-order events into one refresh without reporting a gap", async () => {
    const h = harness([Response.json(snapshot(5))]);
    await h.client.snapshot("p");
    let resolve!: (response: Response) => void;
    h.fetcher.mockImplementationOnce(
      () =>
        new Promise<Response>((r) => {
          resolve = r;
        }),
    );
    h.fetcher.mockResolvedValueOnce(Response.json(snapshot(8)));
    const stale = vi.fn();
    const change = vi.fn();
    const stop = h.client.subscribe("p", 5, change, stale);
    h.sources[0].emit("change", {}, "6");
    h.sources[0].emit("change", {}, "7");
    h.sources[0].emit("change", {}, "8");
    resolve(Response.json(snapshot(6)));
    await vi.waitFor(() => expect(change).toHaveBeenCalledWith(snapshot(8)));
    expect(stale).not.toHaveBeenCalled();
    stop();
  });

  it("ignores repeated and older events", async () => {
    const h = harness([Response.json(snapshot(1)), Response.json(snapshot(2))]);
    await h.client.snapshot("p");
    h.client.subscribe("p", 1, () => {});
    h.sources[0].emit("change", { stream_seq: 1 }, "1");
    h.sources[0].emit("change", { stream_seq: 2 }, "2");
    h.sources[0].emit("change", { stream_seq: 2 }, "2");
    await vi.waitFor(() => expect(h.fetcher).toHaveBeenCalledTimes(2));
  });

  it("rejects a foreign status URL before fetching it", async () => {
    const h = harness();
    await expect(h.client.getCommandStatus("https://evil.invalid/status")).rejects.toThrow(
      "foreign_status_url",
    );
    expect(h.fetcher).not.toHaveBeenCalled();
  });

  it("maps recorded, pending, conflict, stale, precondition and blocked responses", async () => {
    const cases = [
      [200, { kind: "recorded", value: { key: "REQ-1" } }, "recorded"],
      [202, { kind: "pending", status_url: "/api/v1/projects/p/commands/create/k" }, "pending"],
      [409, { kind: "conflict", code: "idempotency_conflict" }, "conflict"],
      [412, { kind: "stale", current_revision: 4, reload_url: "/reload" }, "stale"],
      [428, { kind: "precondition_required", reload_url: "/reload" }, "precondition_required"],
      [422, { kind: "blocked", reasons: ["invalid_comment"] }, "blocked"],
    ] as const;
    for (const [status, body, kind] of cases) {
      const h = harness([new Response(JSON.stringify(body), { status })]);
      const value = await h.client.createRequest({
        projectId: "p",
        idempotencyKey: `k-${status}`,
        title: "T",
        workflow: "small-change",
        touchesUi: false,
      });
      expect(value.kind).toBe(kind);
    }
  });

  it("maps an incompatible active version to a blocked request", async () => {
    const h = harness([
      Response.json(
        { code: "snapshot_incompatible", message: "Agent snapshot is unavailable" },
        { status: 409 },
      ),
    ]);
    const value = await h.client.createRequest({
      projectId: "p",
      idempotencyKey: "k",
      title: "T",
      workflow: "small-change",
      touchesUi: false,
    });
    expect(value).toEqual({ kind: "blocked", reasons: ["snapshot_incompatible"] });
  });

  it("requests CSRF once for parallel writes", async () => {
    const h = harness([
      Response.json({ kind: "recorded", value: { key: "REQ-1" } }),
      Response.json({ kind: "recorded", value: { key: "REQ-2" } }),
    ]);
    await Promise.all([
      h.client.createRequest({
        projectId: "p",
        idempotencyKey: "a",
        title: "T",
        workflow: "small-change",
        touchesUi: false,
      }),
      h.client.createRequest({
        projectId: "p",
        idempotencyKey: "b",
        title: "T",
        workflow: "small-change",
        touchesUi: false,
      }),
    ]);
    expect(
      h.fetcher.mock.calls.filter((call) => call[0].toString().endsWith("/api/v1/session")),
    ).toHaveLength(1);
  });

  it("translates pending access checks to the repositories page", async () => {
    const h = harness([
      Response.json({ kind: "pending", status_url: "/api/v1/projects/p/commands/check/k" }),
    ]);
    expect(
      await h.client.checkRepositoryAccess({
        projectId: "p",
        idempotencyKey: "k",
        url: "https://example.com/repo",
        profileRef: "p",
      }),
    ).toEqual({ kind: "pending", statusUrl: "/workspace/repositories?project=p" });
  });

  it("throws the error code for an unrecognized 422 response", async () => {
    const h = harness([Response.json({ code: "invalid_input" }, { status: 422 })]);
    await expect(
      h.client.createRequest({
        projectId: "p",
        idempotencyKey: "k",
        title: "T",
        workflow: "small-change",
        touchesUi: false,
      }),
    ).rejects.toThrow("invalid_input");
  });

  it("translates pending repository status URLs to the repository page", async () => {
    const h = harness([
      Response.json({ kind: "pending", status_url: "/api/v1/projects/p/repository-operations/op" }),
    ]);
    const value = await h.client.repositoryCommand({
      projectId: "p",
      repositoryId: "repo",
      revision: 1,
      etag: "e",
      idempotencyKey: "repo",
      action: "sync",
    });
    expect(value).toEqual({
      kind: "pending",
      statusUrl: "/workspace/repositories/repo?project=p&operation=op",
    });
  });

  it("updates a repository branch with revision, ETag, and idempotency headers", async () => {
    const h = harness([Response.json({ kind: "recorded", value: { repositoryId: "repo" } })]);
    await h.client.updateRepositoryProfile({
      projectId: "p",
      repositoryId: "repo",
      defaultBranch: "release",
      revision: 4,
      etag: '"repo:4"',
      idempotencyKey: "branch-edit",
    });
    const [url, init] = h.fetcher.mock.calls[1];
    expect(new URL(String(url)).pathname).toBe("/api/v1/projects/p/repositories/repo/profile");
    expect(JSON.parse(String(init?.body))).toEqual({ revision: 4, defaultBranch: "release" });
    expect(new Headers(init?.headers).get("If-Match")).toBe('"repo:4"');
    expect(new Headers(init?.headers).get("Idempotency-Key")).toBe("branch-edit");
  });
});

it("posts request retry with version and idempotency headers", async () => {
  const h = harness([Response.json({ kind: "recorded", value: { requestId: "r", revision: 2 } })]);
  await h.client.control({
    projectId: "p",
    requestId: "r",
    revision: 1,
    etag: '"v1"',
    idempotencyKey: "key",
    action: "retry",
  } as Parameters<typeof h.client.control>[0]);
  const [url, init] = h.fetcher.mock.calls[1];
  expect(new URL(String(url)).pathname).toBe("/api/v1/projects/p/requests/r/retry");
  expect(init?.method).toBe("POST");
  expect(new Headers(init?.headers).get("If-Match")).toBe('"v1"');
  expect(new Headers(init?.headers).get("Idempotency-Key")).toBe("key");
  expect(JSON.parse(String(init?.body))).toEqual({ revision: 1 });
});

it("reads usage summary and budget with encoded project and query parameters", async () => {
  const summary = {
    items: [],
    timezone: "Asia/Ho_Chi_Minh",
    total: {
      key: null,
      label: null,
      calls: 0,
      missingCalls: 0,
      spent: null,
      input: null,
      cacheRead: null,
      cacheWrite: null,
      output: null,
      failedTokens: null,
      repairTokens: null,
      cost: {},
      unpricedCalls: 0,
    },
  };
  const budget = { funds: [] };
  const h = harness([Response.json(summary), Response.json(budget)]);
  expect(
    await h.client.usageSummary("project/1", { by: "day", from: "2026-12-01", to: "2026-12-24" }),
  ).toEqual(summary);
  expect(await h.client.budget("project/1", "request/1")).toEqual(budget);
  const first = new URL(String(h.fetcher.mock.calls[0][0]));
  expect(first.pathname).toBe("/api/v1/projects/project%2F1/usage/summary");
  expect(Object.fromEntries(first.searchParams)).toEqual({ by: "day", from: "2026-12-01", to: "2026-12-24" });
  const second = new URL(String(h.fetcher.mock.calls[1][0]));
  expect(second.pathname).toBe("/api/v1/projects/project%2F1/budget");
  expect(second.searchParams.get("requestId")).toBe("request/1");
});

describe("budget commands", () => {
  it("sends a budget increase with the request revision and precondition", async () => {
    const h = harness([Response.json({ kind: "recorded", value: { requestId: "r", revision: 4 } })]);
    await h.client.raiseBudget({
      projectId: "p",
      requestId: "r",
      revision: 3,
      etag: '"r:3"',
      limitTokens: 900,
      idempotencyKey: "k",
    });
    const [, init] = h.fetcher.mock.calls.find(([, options]) => options?.method === "POST")!;
    expect(init?.headers).toMatchObject({ "If-Match": '"r:3"', "Idempotency-Key": "k" });
    expect(JSON.parse(String(init?.body))).toEqual({ revision: 3, limitTokens: 900 });
  });
  it("reads pending reservations and sends actual tokens for reconciliation", async () => {
    const page = { items: [], nextCursor: null };
    const h = harness([
      Response.json(page),
      Response.json({ kind: "recorded", value: { requestId: "r", revision: 2 } }),
    ]);
    expect(await h.client.reservations("p", "pending", "cursor")).toEqual(page);
    expect(String(h.fetcher.mock.calls[0][0])).toContain("status=pending&cursor=cursor");
    await h.client.resolveReservation({
      projectId: "p",
      reservationId: "v",
      actualTokens: 12,
      idempotencyKey: "k",
    });
    const [url, init] = h.fetcher.mock.calls.find(([, options]) => options?.method === "POST")!;
    expect(String(url)).toContain("/reservations/v/resolve");
    expect(JSON.parse(String(init?.body))).toEqual({ actualTokens: 12 });
  });
});

it("reads context and registry and constructs a download URL", async () => {
  const h = harness([Response.json({ attempts: [] }), Response.json({ stages: [], unsupported: [] })]);
  await expect(h.client.context("project/1", "run/1")).resolves.toEqual({ attempts: [] });
  await expect(h.client.agents()).resolves.toEqual({ stages: [], unsupported: [] });
  expect(h.fetcher.mock.calls[0][0]).toBe(
    "http://localhost/api/v1/projects/project%2F1/stage-runs/run%2F1/context",
  );
  expect(h.client.outputUrl("project/1", "run/1", 2, "digest")).toBe(
    "http://localhost/api/v1/projects/project%2F1/stage-runs/run%2F1/attempts/2/outputs/digest",
  );
});
it("recognizes unavailable agent configuration", async () => {
  const h = harness([new Response(null, { status: 503 })]);
  await expect(h.client.agents()).rejects.toThrow("context_config_unavailable");
});

it("reads the scoped test report with escaped path segments", async () => {
  const report = { state: "waiting" };
  const h = harness([Response.json(report)]);
  expect(await h.client.testReport("project/1", "request/1")).toEqual(report);
  expect(String(h.fetcher.mock.calls[0][0])).toContain(
    "/projects/project%2F1/requests/request%2F1/test-report",
  );
});
it("reads the scoped delivery with escaped path segments", async () => {
  const delivery = { mode: "none", push: {}, pull: {} };
  const h = harness([Response.json(delivery)]);
  expect(await h.client.getDelivery("project/1", "request/1")).toEqual(delivery);
  expect(String(h.fetcher.mock.calls[0][0])).toContain("/projects/project%2F1/requests/request%2F1/delivery");
});

it("comparison keys decode all six parts and reject malformed keys", async () => {
  const { parseComparisonKey } = await import("../comparison-key");
  expect(parseComparisonKey("%2Fa%7Cb%25|ready|1440x900|en|light|v1")).toEqual({
    route: "/a|b%",
    state: "ready",
    viewport: "1440x900",
    locale: "en",
    theme: "light",
    fixtureVersion: "v1",
  });
  expect(parseComparisonKey("/a:ready:1440")).toBeNull();
  expect(parseComparisonKey("%ZZ|ready|1440x900|en|light|v1")).toBeNull();
});

it("screenshot address validates the digest and encodes identifiers", () => {
  const h = harness();
  expect(h.client.screenshotUrl("project/1", "request/1", "a".repeat(64))).toBe(
    `http://localhost/api/v1/projects/project%2F1/requests/request%2F1/images/${"a".repeat(64)}`,
  );
  expect(h.client.screenshotUrl("p", "r", "bad")).toBeNull();
});

it("maps bootstrap preview requests and field errors", async () => {
  const h = harness([
    Response.json([]),
    Response.json({ code: "invalid_option", input: "package_name" }, { status: 422 }),
  ]);
  expect(await h.client.bootstrapTemplates()).toEqual([]);
  const input = { template: "next-web", version: "1.0.0", profile: "P1", options: {} };
  await expect(h.client.bootstrapPreview(input)).rejects.toMatchObject({
    code: "invalid_option",
    input: "package_name",
  });
  const call = h.fetcher.mock.calls.find(([url]) => String(url).endsWith("/bootstrap/previews"));
  expect(call?.[1]?.method).toBe("POST");
  expect(JSON.parse(String(call?.[1]?.body))).toEqual(input);
});

it("maps bootstrap comparisons and unavailable templates", async () => {
  const h = harness([
    Response.json({ code: "templates_unavailable" }, { status: 503 }),
    Response.json({ added: ["a"], removed: [], changed: [], commands: [], hosts: [], rules: [], skills: [] }),
  ]);
  await expect(h.client.bootstrapTemplates()).rejects.toThrow("templates_unavailable");
  const left = { template: "next-web", version: "1.0.0", profile: "P1", options: {} };
  const right = { ...left, profile: "P2" };
  expect((await h.client.bootstrapCompare(left, right)).added).toEqual(["a"]);
  const call = h.fetcher.mock.calls.find(([url]) => String(url).endsWith("/bootstrap/previews/compare"));
  expect(JSON.parse(String(call?.[1]?.body))).toEqual({ left, right });
});

it("interprets bootstrap command responses as returned by the API", async () => {
  const body = {
    template: "next-web",
    version: "1",
    profile: "P1",
    options: {},
    target: { owner: "owner", name: "name", branch: "main", visibility: "private" as const },
    consentDigest: "x",
    allowedOperations: ["create_repository" as const],
  };
  const h = harness([
    Response.json({ kind: "recorded", value: { intentId: "one" } }),
    Response.json({ kind: "blocked", code: "blocked", reasons: ["consent_changed"] }, { status: 422 }),
    Response.json({ kind: "conflict", code: "target_taken" }, { status: 409 }),
    Response.json({ code: "invalid_request", message: "invalid", trace_id: "trace" }, { status: 422 }),
    Response.json(
      { code: "database_unavailable", message: "unavailable", trace_id: "trace" },
      { status: 503 },
    ),
  ]);
  expect(await h.client.agreeBootstrap(body, "key")).toEqual({ intentId: "one" });
  for (const code of ["consent_changed", "target_taken", "invalid_request", "database_unavailable"]) {
    await expect(h.client.agreeBootstrap(body, "key")).rejects.toThrow(code);
  }
});

it("creates a project with its idempotency key and CSRF token", async () => {
  const h = harness([Response.json({ kind: "recorded", value: { projectId: "p1" } }, { status: 201 })]);
  expect(await h.client.createProject({ name: "Demo" }, "key")).toEqual({ projectId: "p1" });
  const post = h.fetcher.mock.calls.find(([, init]) => init?.method === "POST");
  expect(new URL(String(post?.[0])).pathname).toBe("/api/v1/projects");
  expect(post?.[1]?.headers).toMatchObject({ "Idempotency-Key": "key", "X-CSRF-Token": "csrf" });
  expect(JSON.parse(String(post?.[1]?.body))).toEqual({ name: "Demo" });
});

it("keeps readable target project details on an already-bound repository conflict", async () => {
  const h = harness([
    Response.json(
      {
        kind: "conflict",
        code: "repository_already_bound",
        value: { projectId: "target-id", projectName: "Target project" },
      },
      { status: 409 },
    ),
  ]);
  expect(
    await h.client.registerRepository({
      projectId: "source-id",
      url: "https://github.com/example/repo",
      profileRef: "default",
      idempotencyKey: "register-conflict",
    }),
  ).toEqual({
    kind: "conflict",
    code: "repository_already_bound",
    project: { projectId: "target-id", projectName: "Target project" },
  });
});

it("sends the three link commands with their key and reads refusal codes", async () => {
  const recorded = (value: unknown, status = 200) => Response.json({ kind: "recorded", value }, { status });
  const h = harness([
    recorded({ projectId: "p1" }),
    recorded({ repositoryId: "r1", operationId: "o1" }, 201),
    recorded({ requestId: "q1", key: "REQ-001" }, 201),
    Response.json({ kind: "blocked", code: "blocked", reasons: ["base_moved"] }, { status: 422 }),
    Response.json({ kind: "conflict", code: "repository_already_bound" }, { status: 409 }),
    Response.json({ kind: "pending", status_url: "/x" }, { status: 202 }),
  ]);
  expect(await h.client.bootstrapProject("i/1", { name: "Demo" }, "k1")).toEqual({ projectId: "p1" });
  expect(await h.client.bootstrapRepository("p1", { profileRef: "default" }, "k2")).toMatchObject({
    repositoryId: "r1",
  });
  expect(await h.client.bootstrapScaffold("p1", {}, "k3")).toEqual({ requestId: "q1", key: "REQ-001" });
  const posts = h.fetcher.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(
    posts.map(([url, init]) => [
      new URL(String(url)).pathname,
      (init!.headers as Record<string, string>)["Idempotency-Key"],
      (init!.headers as Record<string, string>)["X-CSRF-Token"],
      JSON.parse(String(init!.body)),
    ]),
  ).toEqual([
    ["/api/v1/bootstrap/intents/i%2F1/project", "k1", "csrf", { name: "Demo" }],
    ["/api/v1/projects/p1/bootstrap/repository", "k2", "csrf", { profileRef: "default" }],
    ["/api/v1/projects/p1/bootstrap/scaffold", "k3", "csrf", {}],
  ]);
  await expect(h.client.bootstrapScaffold("p1", {}, "k4")).rejects.toThrow("base_moved");
  await expect(h.client.bootstrapRepository("p1", { profileRef: "a" }, "k5")).rejects.toThrow(
    "repository_already_bound",
  );
  await expect(h.client.bootstrapScaffold("p1", {}, "k6")).rejects.toThrow("response_lost");
});

it("reports a failed write attempt before retrying", async () => {
  vi.useFakeTimers();
  const notify = vi.fn();
  const fetcher = vi
    .fn<typeof fetch>()
    .mockRejectedValueOnce(new TypeError("network"))
    .mockResolvedValueOnce(new Response());
  const pending = fetchRead(fetcher, "/x", { method: "POST", headers: { "Idempotency-Key": "key" } }, notify);
  await vi.advanceTimersByTimeAsync(0);
  expect(notify).toHaveBeenCalledOnce();
  await vi.advanceTimersByTimeAsync(300);
  await pending;
  vi.useRealTimers();
});

it.each([401, 403, 422, 500])("reports only uncertain write status for HTTP %i", async (status) => {
  const { writeStatus } = await import("./write-status");
  writeStatus.dismiss();
  const h = harness([Response.json({ code: "refused" }, { status })]);
  await h.client
    .openDesignThread({
      projectId: "p",
      requestId: "r",
      idempotencyKey: "key",
      targetKind: "component",
      targetId: "x",
      body: "x",
      digest: "x",
    })
    .catch(() => undefined);
  expect(writeStatus.getSnapshot()).toBe(status === 500 ? "lost" : null);
  writeStatus.dismiss();
});

it("reports a lost write after the last attempt and clears it after a successful write", async () => {
  const { writeStatus } = await import("./write-status");
  writeStatus.dismiss();
  vi.useFakeTimers();
  const h = harness();
  h.fetcher.mockImplementation(async (_url, init) => {
    if (!init?.method) return Response.json({ csrfToken: "csrf" });
    throw new TypeError("network");
  });
  const input = {
    projectId: "p",
    requestId: "r",
    idempotencyKey: "key",
    targetKind: "component" as const,
    targetId: "x",
    body: "x",
    digest: "x",
  };
  const pending = h.client.openDesignThread(input).catch((error: Error) => error.message);
  await vi.advanceTimersByTimeAsync(0);
  expect(writeStatus.getSnapshot()).toBe("retrying");
  await vi.runAllTimersAsync();
  expect(await pending).toBe("response_lost");
  expect(writeStatus.getSnapshot()).toBe("lost");
  expect(
    h.fetcher.mock.calls
      .filter(([, init]) => init?.method === "POST")
      .map(([, init]) => new Headers(init?.headers).get("Idempotency-Key")),
  ).toEqual(Array(5).fill("key"));
  h.fetcher.mockResolvedValue(Response.json({ kind: "recorded", value: {} }));
  await h.client.openDesignThread(input);
  expect(writeStatus.getSnapshot()).toBeNull();
  vi.useRealTimers();
});

it.each([true, false, undefined])("posts the code graph command with enabled=%s", async (enabled) => {
  const h = harness([Response.json({ kind: "recorded", value: { repositoryId: "repo" } })]);
  await h.client.codeMapCommand({
    projectId: "p",
    repositoryId: "repo",
    revision: 2,
    etag: '"v2"',
    idempotencyKey: "key",
    ...(enabled === undefined ? {} : { enabled }),
  });
  const [url, init] = h.fetcher.mock.calls[1];
  expect(new URL(String(url)).pathname).toBe(
    `/api/v1/projects/p/repositories/repo/code-map${enabled === undefined ? "/rebuild" : ""}`,
  );
  expect(new Headers(init?.headers).get("If-Match")).toBe('"v2"');
  expect(new Headers(init?.headers).get("Idempotency-Key")).toBe("key");
  expect(JSON.parse(String(init?.body))).toEqual(
    enabled === undefined ? { revision: 2 } : { revision: 2, enabled },
  );
});

it("reports revoked graph write permission as a refusal", async () => {
  const h = harness([Response.json({ code: "owner_required" }, { status: 403 })]);
  expect(
    await h.client.codeMapCommand({
      projectId: "p",
      repositoryId: "repo",
      revision: 1,
      etag: '"v1"',
      idempotencyKey: "key",
    }),
  ).toEqual({ kind: "blocked", reasons: ["owner_required"] });
});

it("sends the system design choice and return target", async () => {
  const h = harness([
    Response.json({ kind: "recorded", value: {} }),
    Response.json({ kind: "recorded", value: {} }),
  ]);
  await h.client.createRequest({
    projectId: "p",
    idempotencyKey: "c",
    title: "Orders",
    workflow: "feature",
    touchesUi: false,
    designChoice: "always",
  });
  await h.client.decide({
    projectId: "p",
    requestId: "r",
    gateRunId: "g",
    gate: "plan",
    revision: 1,
    etag: '"e"',
    digest: "d",
    decision: "request_changes",
    comment: "Fix",
    revise: "design",
    idempotencyKey: "r",
  });
  const posts = h.fetcher.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(JSON.parse(String(posts[0][1]?.body)).designChoice).toBe("always");
  expect(JSON.parse(String(posts[1][1]?.body)).revise).toBe("design");
});

it("sends the outside stack decision and recreates with request preconditions", async () => {
  const h = harness([
    Response.json({ kind: "recorded", value: { decisionId: "choice" } }),
    Response.json({ kind: "recorded", value: { key: "REQ-002" } }),
  ]);
  await h.client.decide({
    projectId: "p",
    requestId: "r",
    gateRunId: "g",
    gate: "plan",
    revision: 2,
    etag: '"gate"',
    digest: "plan",
    decision: "approve",
    outsideStackChoice: "change",
    stackReplacement: "Vue 3",
    idempotencyKey: "choice",
  });
  await h.client.recreateWithLibrary({
    projectId: "p",
    requestId: "r",
    revision: 3,
    etag: '"request"',
    idempotencyKey: "new",
  });
  const posts = h.fetcher.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(JSON.parse(String(posts[0][1]?.body))).toMatchObject({
    outsideStackChoice: "change",
    stackReplacement: "Vue 3",
    digest: "plan",
  });
  expect(String(posts[1][0])).toContain("/requests/r/recreate-library");
  expect(JSON.parse(String(posts[1][1]?.body))).toEqual({ revision: 3 });
  expect(new Headers(posts[1][1]?.headers).get("If-Match")).toBe('"request"');
  expect(new Headers(posts[1][1]?.headers).get("Idempotency-Key")).toBe("new");
});

it("loads diagram HTML through the scoped API and passes the locale", async () => {
  const h = harness([new Response("<html>diagram</html>", { headers: { "Content-Type": "text/html" } })]);
  expect(await h.client.designDiagram("project/1", "artifact/2", "erd", "vi")).toBe("<html>diagram</html>");
  expect(h.fetcher.mock.calls[0][0]).toBe(
    "http://localhost/api/v1/projects/project%2F1/artifacts/artifact%2F2/diagrams/erd?language=vi",
  );
  expect(h.fetcher.mock.calls[0][1]?.credentials).toBe("same-origin");
});

it("preserves diagram failure codes for the localized fallback", async () => {
  const h = harness([Response.json({ code: "diagram_timeout" }, { status: 409 })]);
  await expect(h.client.designDiagram("project", "artifact", "architecture", "en")).rejects.toMatchObject({
    code: "diagram_timeout",
  });
});

it("records current state with an empty body and the caller's idempotency key", async () => {
  const h = harness([Response.json({ kind: "recorded", value: { key: "REQ-100" } }, { status: 201 })]);
  expect(await h.client.recordCurrentState({ projectId: "p/1", idempotencyKey: "state-key" })).toEqual({
    kind: "recorded",
    value: { key: "REQ-100" },
  });
  const [url, init] = h.fetcher.mock.calls.at(-1)!;
  expect(String(url)).toBe("http://localhost/api/v1/projects/p%2F1/requests/current-state");
  expect(init).toMatchObject({
    method: "POST",
    body: "{}",
    headers: { "Idempotency-Key": "state-key", "X-CSRF-Token": "csrf" },
  });
});

it.each(["auto", "always", "skip"] as const)("sends the scaffold design choice %s", async (designChoice) => {
  const h = harness([
    Response.json({ kind: "recorded", value: { requestId: "q1", key: "REQ-001" } }, { status: 201 }),
  ]);
  await h.client.bootstrapScaffold("p1", { designChoice }, "design-key");
  const post = h.fetcher.mock.calls.find(([, init]) => init?.method === "POST");
  expect(JSON.parse(String(post?.[1]?.body))).toEqual({ designChoice });
  expect(post?.[1]?.headers).toMatchObject({ "Idempotency-Key": "design-key" });
});
