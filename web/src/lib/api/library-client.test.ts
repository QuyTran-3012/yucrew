import { expect, it, vi } from "vitest";
import { createApiClient } from "./api-client";
import { writeStatus } from "./write-status";

it("gửi cursor, khóa và ETag; từ chối mã chưa biết", async () => {
  const calls: [string, RequestInit | undefined][] = [];
  let answer = Response.json({ items: [], nextCursor: null });
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = new URL(String(input));
    if (url.pathname.endsWith("/session")) return Response.json({ csrfToken: "csrf" });
    calls.push([url.pathname + url.search, init]);
    return answer.clone();
  });
  const client = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  await client.libraryReleases("a b");
  answer = Response.json({ kind: "recorded", value: { digest: "d" } });
  expect(await client.libraryApprove({ digest: "d", revision: 2, etag: '"e"', key: "k" })).toEqual({
    kind: "done",
    value: { digest: "d" },
  });
  expect(calls[0][0]).toBe("/api/v1/library/releases?cursor=a+b");
  expect(calls[1][1]?.headers).toEqual(
    expect.objectContaining({ "Idempotency-Key": "k", "If-Match": '"e"' }),
  );
  answer = Response.json({ code: "unexpected" }, { status: 409 });
  await expect(client.libraryApprove({ digest: "d", revision: 2, etag: '"e"', key: "k" })).rejects.toThrow();
});

it.each([
  ["import", "library_changed"],
  ["import", "idempotency_conflict"],
  ["import", "invalid_request"],
  ["import", "invalid_idempotency_key"],
  ["approve", "idempotency_conflict"],
  ["approve", "not_verified"],
  ["approve", "library_revoked"],
  ["approve", "invalid_request"],
  ["approve", "invalid_idempotency_key"],
  ["withdraw", "idempotency_conflict"],
  ["withdraw", "revoked"],
  ["withdraw", "invalid_request"],
  ["withdraw", "invalid_idempotency_key"],
  ["confirm", "idempotency_conflict"],
  ["confirm", "library_missing"],
  ["confirm", "unknown_stack"],
  ["confirm", "unsupported_version"],
  ["confirm", "invalid"],
  ["confirm", "invalid_request"],
  ["confirm", "invalid_idempotency_key"],
] as const)("maps %s refusal %s", async (action, code) => {
  const { client } = mockServer(() => Response.json({ code, ids: ["one"], folder: "src" }, { status: 409 }));
  const expected =
    code === "not_verified" || code === "library_revoked"
      ? { ids: ["one"] }
      : ["unknown_stack", "unsupported_version", "invalid"].includes(code)
        ? { folder: "src" }
        : {};
  expect(await command(client, action)).toEqual({ kind: "refused", code, ...expected });
});

it("maps stale and precondition revisions without losing null", async () => {
  let answer = Response.json({ kind: "stale", current_revision: 7 }, { status: 412 });
  const { client } = mockServer((path) =>
    path.includes("/releases/") && !path.endsWith("/approve")
      ? Response.json({ revision: 9 })
      : answer.clone(),
  );
  expect(await command(client, "approve")).toEqual({ kind: "stale", currentRevision: 7 });
  answer = Response.json({ kind: "precondition_required" }, { status: 428 });
  expect(await command(client, "approve")).toEqual({ kind: "stale", currentRevision: 9 });
  answer = Response.json({ code: "stale", revision: null }, { status: 409 });
  expect(await command(client, "withdraw")).toEqual({ kind: "stale", currentRevision: null });
});

it("maps unavailable on reads and writes, and separates missing and forbidden", async () => {
  let answer = Response.json({ code: "receipt_missing" }, { status: 503 });
  const { client } = mockServer(() => answer.clone());
  expect(await client.libraryInstalled()).toEqual({ kind: "unavailable", code: "receipt_missing" });
  expect(await command(client, "import")).toEqual({ kind: "unavailable", code: "receipt_missing" });
  answer = Response.json({ code: "library_unavailable" }, { status: 503 });
  expect(await client.libraryRelease("d")).toEqual({ kind: "unavailable", code: "library_unavailable" });
  answer = Response.json({ code: "not_found" }, { status: 404 });
  expect(await client.libraryRelease("d")).toEqual({ kind: "not_found" });
  expect(await command(client, "approve")).toEqual({ kind: "not_found" });
  answer = Response.json({ code: "owner_required" }, { status: 403 });
  expect(await client.libraryPolicy()).toEqual({ kind: "not_allowed" });
  expect(await command(client, "import")).toEqual({ kind: "not_allowed" });
});

it("repeats a lost answer using the same key and sends preconditions only where needed", async () => {
  let lost = true;
  const { client, calls } = mockServer(() => {
    if (lost) {
      lost = false;
      throw new Error("lost");
    }
    return Response.json({ kind: "recorded", value: { revision: 1 } });
  });
  await expect(command(client, "import")).rejects.toThrow("response_lost");
  await command(client, "import");
  await command(client, "approve");
  await command(client, "withdraw");
  await command(client, "confirm");
  expect(calls.map((call) => new Headers(call.init?.headers).get("Idempotency-Key"))).toEqual([
    "key",
    "key",
    "key",
    "key",
    "key",
  ]);
  expect(calls.map((call) => new Headers(call.init?.headers).get("If-Match"))).toEqual([
    null,
    null,
    '"tag"',
    null,
    '"tag"',
  ]);
});

type Client = ReturnType<typeof createApiClient>;
type Action = "import" | "approve" | "withdraw" | "confirm";
function command(client: Client, action: Action) {
  switch (action) {
    case "import":
      return client.libraryImport({ key: "key", digest: "d" });
    case "approve":
      return client.libraryApprove({ key: "key", digest: "d", revision: 1, etag: '"tag"' });
    case "withdraw":
      return client.libraryWithdraw({ key: "key", sourceDigest: "d", reason: "rights", revision: null });
    case "confirm":
      return client.libraryConfirm({ key: "key", projectId: "p", revision: 1, etag: '"tag"', scopes: [] });
  }
}
function mockServer(answer: (path: string, init?: RequestInit) => Response) {
  const calls: { path: string; init?: RequestInit }[] = [];
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = new URL(String(input));
    if (url.pathname === "/api/v1/session") return Response.json({ csrfToken: "csrf" });
    calls.push({ path: url.pathname + url.search, init });
    return answer(url.pathname, init);
  });
  return {
    calls,
    client: createApiClient({
      origin: "http://localhost",
      fetch: fetcher,
      online: () => true,
      eventSource: () => {
        throw Error();
      },
    }),
  };
}

it("reads every endpoint and preserves typed payloads and ETags", async () => {
  const { client, calls } = mockServer(() => Response.json({ revision: 4 }, { headers: { ETag: '"tag"' } }));
  expect(await client.libraryReleases("next page")).toEqual({ kind: "done", value: { revision: 4 } });
  expect(await client.libraryRelease("a/b")).toEqual({
    kind: "done",
    value: { value: { revision: 4 }, etag: '"tag"' },
  });
  expect(await client.libraryExport("a/b")).toEqual({ kind: "done", value: { revision: 4 } });
  await client.libraryPolicy();
  await client.libraryInstalled();
  await client.projectLibrary("p/q");
  expect(calls.map((c) => c.path)).toEqual([
    "/api/v1/library/releases?cursor=next+page",
    "/api/v1/library/releases/a%2Fb",
    "/api/v1/library/releases/a%2Fb/export",
    "/api/v1/library/policy",
    "/api/v1/library/installed",
    "/api/v1/projects/p%2Fq/library",
  ]);
});

it.each(["import", "approve", "withdraw", "confirm"] as const)(
  "maps %s success and unavailable",
  async (action) => {
    let response = Response.json({ kind: "recorded", value: { revision: 3 } });
    const { client } = mockServer(() => response.clone());
    expect(await command(client, action)).toEqual({ kind: "done", value: { revision: 3 } });
    response = Response.json({ code: "library_unavailable" }, { status: 503 });
    expect(await command(client, action)).toEqual({ kind: "unavailable", code: "library_unavailable" });
    expect(writeStatus.getSnapshot()).toBeNull();
  },
);

it("handles missing folder and fetches binding revision on precondition", async () => {
  let mode = "invalid";
  const { client } = mockServer((path, init) => {
    if (mode === "invalid") return Response.json({ code: "invalid" }, { status: 422 });
    if (init?.method === "POST") return Response.json({ kind: "precondition_required" }, { status: 428 });
    return Response.json({ binding: { revision: 8 } });
  });
  expect(await command(client, "confirm")).toEqual({ kind: "refused", code: "invalid", folder: null });
  mode = "stale";
  expect(await command(client, "confirm")).toEqual({ kind: "stale", currentRevision: 8 });
});

it("rejects unknown 503 and malformed stale answers", async () => {
  let answer = Response.json({ code: "database_unavailable" }, { status: 503 });
  const { client } = mockServer(() => answer.clone());
  await expect(client.libraryPolicy()).rejects.toThrow("response_lost");
  answer = Response.json({ kind: "stale" }, { status: 412 });
  await expect(command(client, "approve")).rejects.toThrow("response_lost");
});

it.each(["import", "approve", "withdraw", "confirm"] as const)(
  "maps %s authorization and absence",
  async (action) => {
    let status = 403;
    const { client } = mockServer(() =>
      Response.json({ code: status === 403 ? "owner_required" : "not_found" }, { status }),
    );
    expect(await command(client, action)).toEqual({ kind: "not_allowed" });
    status = 404;
    expect(await command(client, action)).toEqual({ kind: "not_found" });
  },
);

it("maps 503 for every read and preserves loader codes", async () => {
  const { client } = mockServer(() => Response.json({ code: "digest_mismatch" }, { status: 503 }));
  for (const read of [
    () => client.libraryReleases(),
    () => client.libraryRelease("d"),
    () => client.libraryExport("d"),
    () => client.libraryPolicy(),
    () => client.libraryInstalled(),
    () => client.projectLibrary("p"),
  ])
    expect(await read()).toEqual({ kind: "unavailable", code: "digest_mismatch" });
});

it("preserves typed command results", async () => {
  const { client } = mockServer((path) =>
    Response.json({
      kind: "recorded",
      value: path.endsWith("/import")
        ? { digest: "d", revision: 2, version: "r1", state: "draft", outdated: [], rights: [], unproven: [] }
        : path.endsWith("/revoke")
          ? { source_digest: "s", reason: "rights", revision: 2, items: 4, attempts: 0, copies: 0 }
          : { revision: 2, scopes: [], confirmed_by: "owner", confirmed_at: "2026-12-27T00:00:00Z" },
    }),
  );
  const a = await client.libraryImport({ key: "k", digest: "d" });
  const b = await client.libraryWithdraw({ key: "k", sourceDigest: "s", reason: "rights", revision: null });
  const c = await client.libraryConfirm({ key: "k", projectId: "p", revision: 0, etag: '\"e\"', scopes: [] });
  expect(a.kind).toBe("done");
  expect(b.kind).toBe("done");
  expect(c.kind).toBe("done");
  if (a.kind === "done") {
    const value: string = a.value.digest;
    expect(value).toBe("d");
  }
  if (b.kind === "done") {
    const value: number = b.value.items;
    expect(value).toBe(4);
  }
  if (c.kind === "done") {
    const value: number = c.value.revision;
    expect(value).toBe(2);
  }
});

it.each([
  "read_error",
  "symlink",
  "file_type",
  "limit",
  "invalid_utf8",
  "cr_bytes",
  "secret",
  "digest_mismatch",
  "invalid",
  "missing",
  "unknown_file",
  "path_missing",
  "duplicate_id",
  "id_folder",
  "requires",
  "source_missing",
  "receipt_missing",
  "receipt_changed",
  "receipt_invalid",
  "receipt_failed",
  "receipt_stale",
  "library_revoked",
  "unknown_stack",
  "cases_not_proven",
  "not_verified",
  "stale",
  "library_unavailable",
])("keeps loader 503 code %s on import and withdrawal", async (code) => {
  const { client } = mockServer(() => Response.json({ code }, { status: 503 }));
  for (const action of ["import", "withdraw"] as const)
    expect(await command(client, action)).toEqual({ kind: "unavailable", code });
});

it("sends set aside and bring back with the revision, key and ETag", async () => {
  const calls: [string, RequestInit | undefined][] = [];
  const client = createApiClient({
    origin: "http://localhost",
    fetch: vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const path = new URL(String(input)).pathname;
      if (path.endsWith("/session")) return Response.json({ csrfToken: "csrf" });
      calls.push([path, init]);
      return Response.json({ kind: "recorded", value: { revision: 1 } });
    }),
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  const input = { ecosystem: "npm" as const, name: "@a/b", revision: 0, etag: '"e"', key: "k" };
  expect(await client.libraryOutsideSetAside({ ...input, reason: "No" })).toEqual({
    kind: "done",
    value: { revision: 1 },
  });
  await client.libraryOutsideBringBack(input);
  expect(calls.map(([path]) => path)).toEqual([
    "/api/v1/library/outside/set-aside",
    "/api/v1/library/outside/bring-back",
  ]);
  expect(JSON.parse(String(calls[0][1]?.body))).toEqual({
    ecosystem: "npm",
    name: "@a/b",
    revision: 0,
    reason: "No",
  });
  expect(calls[1][1]?.headers).toEqual(
    expect.objectContaining({ "Idempotency-Key": "k", "If-Match": '"e"' }),
  );
});

it("reads library usage", async () => {
  const { client, calls } = mockServer(() => Response.json({ items: [] }));
  expect(await client.libraryUsage()).toEqual({ kind: "done", value: { items: [] } });
  expect(calls[0].path).toBe("/api/v1/library/usage");
});
