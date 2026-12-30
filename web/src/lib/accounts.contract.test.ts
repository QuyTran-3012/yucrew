import { describe, expect, it } from "vitest";
import { accountsFixture } from "./fixture/accounts";

describe("accounts sample", () => {
  it("starts with the available accounts", async () => {
    const data = new Map<string, string>();
    const storage = {
      getItem: (key: string) => data.get(key) ?? null,
      setItem: (key: string, value: string) => {
        data.set(key, value);
      },
      removeItem: (key: string) => {
        data.delete(key);
      },
    };
    const client = accountsFixture({ storage, online: () => true });
    const view = await client.accounts();
    expect(view.clis.map((cli) => cli.accounts.length)).toEqual([2, 1]);
  });
});

it("walks a draft and persists only public data", async () => {
  const data = new Map<string, string>();
  const storage = {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value);
    },
  };
  const client = accountsFixture({ storage, online: () => true });
  const marker = ["credential", "marker", String(Date.now())].join("-");
  const created = await client.createAccountDraft(
    {
      provider: "anthropic",
      kind: "api_key",
      label: "Sample",
      models: [],
      purpose: "save",
      credential: marker,
    },
    "one",
  );
  expect(created.kind).toBe("recorded");
  if (created.kind !== "recorded") throw new Error("draft missing");
  expect(created.value.state).toBe("pending");
  expect((await client.accountDraft(created.value.id)).state).toBe("checking");
  const checked = await client.accountDraft(created.value.id);
  expect(checked.result?.lines).toEqual(["address", "key", "models", "ok"]);
  expect(
    (
      await client.saveAccountDraft(
        { id: checked.id, revision: checked.revision, fingerprint: checked.fingerprint },
        "two",
      )
    ).kind,
  ).toBe("recorded");
  expect((await accountsFixture({ storage, online: () => true }).accounts()).clis[0].accounts).toHaveLength(
    3,
  );
  expect([...data.values()].some((value) => value.includes(marker))).toBe(false);
});

it("rejects stale revisions and never persists a sign-in code", async () => {
  const data = new Map<string, string>();
  const storage = {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value);
    },
  };
  const client = accountsFixture({ storage, online: () => true });
  const account = (await client.accounts()).clis[0].accounts[0];
  const input = { id: account.id, revision: account.revision, etag: account.etag, enabled: false };
  expect((await client.setAccountEnabled(input, "one")).kind).toBe("recorded");
  expect((await client.setAccountEnabled(input, "two")).kind).toBe("stale");
  const started = await client.startSignin({ cli: "claude", method: "paste", label: "Sample" }, "three");
  if (started.kind !== "recorded") throw new Error("signin missing");
  const session = await client.signin(started.value.id);
  const marker = ["code", "marker", String(Date.now())].join("-");
  expect(
    (
      await client.sendSigninCode(
        { id: session.id, revision: session.revision, etag: session.etag, code: marker },
        "four",
      )
    ).kind,
  ).toBe("recorded");
  expect([...data.values()].some((value) => value.includes(marker))).toBe(false);
});

it("sends the account commands with the required headers and bodies", async () => {
  const calls: { path: string; init?: RequestInit }[] = [];
  const { accountsApi } = await import("./api/accounts-client");
  const client = accountsApi({
    request: async (path, init) => {
      calls.push({ path, init });
      return Response.json({ kind: "recorded", value: {} });
    },
    json: (response) => response.json(),
    token: async () => "csrf",
    forgetToken: () => {},
    online: () => true,
  });
  await client.createAccountDraft(
    { provider: "openai", kind: "api_key", label: "Sample", models: [], purpose: "save" },
    "a",
  );
  await client.saveAccountDraft({ id: "d/1", revision: 1, fingerprint: "fp" }, "b");
  await client.cancelAccountDraft({ id: "d", revision: 1 }, "c");
  await client.orderAccounts({ cli: "claude", order: [] }, "d");
  await client.setAccountEnabled({ id: "a", revision: 1, etag: "tag", enabled: false }, "e");
  await client.setAutoSwitch({ cli: "codex", revision: 1, etag: "tag", autoSwitch: false }, "f");
  await client.removeAccount({ id: "a", revision: 1, etag: "tag" }, "g");
  await client.startSignin({ cli: "claude", label: "Sample" }, "h");
  await client.sendSigninCode({ id: "s", revision: 1, etag: "tag", code: "x" }, "i");
  await client.cancelSignin({ id: "s", revision: 1, etag: "tag" }, "j");
  await client.tryNow({ projectId: "p", requestId: "r" }, "k");
  expect(calls.map((v) => v.path)).toEqual([
    "/api/v1/accounts/drafts",
    "/api/v1/accounts/drafts/d%2F1/save",
    "/api/v1/accounts/drafts/d/cancel",
    "/api/v1/accounts/order",
    "/api/v1/accounts/a/enabled",
    "/api/v1/accounts/cli/codex",
    "/api/v1/accounts/a/remove",
    "/api/v1/accounts/signin",
    "/api/v1/accounts/signin/s/code",
    "/api/v1/accounts/signin/s/cancel",
    "/api/v1/projects/p/requests/r/try-now",
  ]);
  calls.forEach(({ init }, index) => {
    expect(init?.method).toBe("POST");
    const headers = new Headers(init?.headers);
    expect(headers.get("X-CSRF-Token")).toBe("csrf");
    expect(headers.get("Idempotency-Key")).toBe("abcdefghijk"[index]);
    expect(headers.get("If-Match")).toBe([4, 5, 6, 8, 9].includes(index) ? "tag" : null);
  });
  const bodies = [
    { provider: "openai", kind: "api_key", label: "Sample", models: [], purpose: "save" },
    { revision: 1, fingerprint: "fp" },
    { revision: 1 },
    { cli: "claude", order: [] },
    { revision: 1, enabled: false },
    { revision: 1, autoSwitch: false },
    { revision: 1 },
    { cli: "claude", label: "Sample" },
    { revision: 1, code: "x" },
    { revision: 1 },
    {},
  ];
  calls.forEach(({ init }, index) => {
    expect(JSON.parse(String(init?.body))).toEqual(bodies[index]);
    expect(Object.fromEntries(new Headers(init?.headers))).toEqual({
      "content-type": "application/json",
      "idempotency-key": "abcdefghijk"[index],
      "x-csrf-token": "csrf",
      ...([4, 5, 6, 8, 9].includes(index) ? { "if-match": "tag" } : {}),
    });
  });
  expect(JSON.parse(String(calls[1].init?.body))).toEqual({ revision: 1, fingerprint: "fp" });
  expect(JSON.parse(String(calls[8].init?.body))).toEqual({ revision: 1, code: "x" });
  expect(JSON.parse(String(calls[10].init?.body))).toEqual({});
});

it("maps API outcomes and offline", async () => {
  const { accountsApi } = await import("./api/accounts-client");
  let response = Response.json({ kind: "pending" });
  let online = true;
  const client = accountsApi({
    request: async () => response,
    json: (value) => value.json(),
    token: async () => "csrf",
    forgetToken: () => {},
    online: () => online,
  });
  const call = () => client.tryNow({ projectId: "p", requestId: "r" }, "k");
  expect(await call()).toEqual({ kind: "pending" });
  response = Response.json({ kind: "stale" }, { status: 412 });
  expect(await call()).toEqual({ kind: "stale" });
  response = Response.json({ kind: "blocked", reasons: ["quota"] });
  expect(await call()).toEqual({ kind: "refused", code: "quota" });
  response = Response.json({}, { status: 404 });
  expect(await call()).toEqual({ kind: "refused", code: "missing" });
  response = Response.json({ code: "unavailable" }, { status: 503 });
  expect(await call()).toEqual({ kind: "refused", code: "unavailable" });
  online = false;
  expect(await call()).toEqual({ kind: "refused", code: "offline" });
});

it.each([
  ["Bad key", "key"],
  ["No model", "model_missing"],
  ["Out of quota", "quota"],
])("reports check failure for %s", async (label, code) => {
  const values = new Map<string, string>();
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value);
    },
  };
  const client = accountsFixture({ storage, online: () => true });
  const result = await client.createAccountDraft(
    { provider: "anthropic", kind: "api_key", label, models: [], purpose: "save" },
    "key",
  );
  if (result.kind !== "recorded") throw new Error("draft missing");
  await client.accountDraft(result.value.id);
  const checked = await client.accountDraft(result.value.id);
  expect(checked.resultCode).toBe(code);
  expect(
    (
      await client.saveAccountDraft(
        { id: checked.id, revision: checked.revision, fingerprint: checked.fingerprint },
        "save",
      )
    ).kind,
  ).toBe("refused");
});

it("reads the account and sign-in routes", async () => {
  const { accountsApi } = await import("./api/accounts-client");
  const paths: string[] = [];
  const reads: (RequestInit | undefined)[] = [];
  const client = accountsApi({
    request: async (path, init) => {
      paths.push(path);
      reads.push(init);
      return Response.json(null);
    },
    json: (response) => response.json(),
    token: async () => "csrf",
    forgetToken: () => {},
    online: () => true,
  });
  await client.accounts();
  await client.accountDraft("d/1");
  await client.currentSignin();
  await client.signin("s/1");
  expect(paths).toEqual([
    "/api/v1/accounts",
    "/api/v1/accounts/drafts/d%2F1",
    "/api/v1/accounts/signin/current",
    "/api/v1/accounts/signin/s%2F1",
  ]);
  expect(reads).toEqual([undefined, undefined, undefined, undefined]);
});

it("models sign-in transitions and closed sessions", async () => {
  const values = new Map<string, string>();
  const client = accountsFixture({
    storage: {
      getItem: (k) => values.get(k) ?? null,
      setItem: (k, v) => {
        values.set(k, v);
      },
    },
    online: () => true,
  });
  const start = await client.startSignin({ cli: "claude", method: "paste", label: "Example" }, "start");
  if (start.kind !== "recorded") throw new Error("missing");
  expect(await client.startSignin({ cli: "codex", label: "Example" }, "busy")).toEqual({
    kind: "refused",
    code: "signin_busy",
  });
  const waiting = await client.signin(start.value.id);
  expect(waiting).toMatchObject({
    state: "waiting",
    resultCode: "paste_code",
    codeRequested: true,
    revision: 2,
  });
  const bad = await client.sendSigninCode(
    { id: waiting.id, revision: waiting.revision, etag: waiting.etag, code: "wrong" },
    "bad",
  );
  if (bad.kind !== "recorded") throw new Error("missing");
  expect(bad.value).toMatchObject({ state: "waiting", resultCode: "code_rejected", codeRequested: true });
  const good = await client.sendSigninCode(
    { id: bad.value.id, revision: bad.value.revision, etag: bad.value.etag, code: "accepted" },
    "good",
  );
  if (good.kind !== "recorded") throw new Error("missing");
  expect(good.value.codeRequested).toBe(false);
  const done = await client.signin(good.value.id);
  expect(done).toMatchObject({
    state: "signed_in",
    resultCode: "ok",
    link: null,
    deviceCode: null,
    codeRequested: false,
  });
  expect(await client.currentSignin()).toBeNull();
  expect(
    await client.cancelSignin({ id: done.id, revision: done.revision, etag: done.etag }, "cancel"),
  ).toEqual({ kind: "refused", code: "signin_closed" });
});

it("rechecks enabled models when replacing a key and preserves quota after toggling", async () => {
  const values = new Map<string, string>();
  const client = accountsFixture({
    storage: {
      getItem: (k) => values.get(k) ?? null,
      setItem: (k, v) => {
        values.set(k, v);
      },
    },
    online: () => true,
  });
  const group = (await client.accounts()).clis[0];
  const quota = group.accounts[1];
  expect(quota.models.some((m) => m.status === "not_allowed")).toBe(true);
  const off = await client.setAccountEnabled(
    { id: quota.id, revision: quota.revision, etag: quota.etag, enabled: false },
    "off",
  );
  if (off.kind !== "recorded") throw new Error("missing");
  const disabled = (await client.accounts()).clis[0].accounts[1];
  await client.setAccountEnabled(
    { id: disabled.id, revision: disabled.revision, etag: disabled.etag, enabled: true },
    "on",
  );
  expect((await client.accounts()).clis[0].accounts[1].state).toBe("quota");
  const created = await client.createAccountDraft(
    {
      provider: "anthropic",
      kind: "api_key",
      label: "Edited",
      purpose: "save",
      accountId: quota.id,
      models: ["small", "large"],
    },
    "create",
  );
  if (created.kind !== "recorded") throw new Error("missing");
  expect(
    await client.saveAccountDraft(
      { id: created.value.id, revision: created.value.revision, fingerprint: created.value.fingerprint },
      "early",
    ),
  ).toEqual({ kind: "refused", code: "check_invalid" });
  const checking = await client.accountDraft(created.value.id);
  const checked = await client.accountDraft(created.value.id);
  expect(checking.revision).toBeGreaterThan(created.value.revision);
  expect(checked.result?.models.map((m) => m.model)).toEqual(["sample-cheap"]);
  await client.saveAccountDraft(
    { id: checked.id, revision: checked.revision, fingerprint: checked.fingerprint },
    "save",
  );
  const saved = await client.accountDraft(checked.id);
  expect(saved.saveState).toBe("saved");
  const updated = (await client.accounts()).clis[0].accounts;
  expect(updated).toHaveLength(2);
  expect(updated[1]).toMatchObject({
    label: "Edited",
    state: "active",
    quotaResetAt: null,
    models: [
      { model: "sample-cheap", source: "check", allowed: true },
      { model: "sample-strong", source: "check", allowed: false },
    ],
  });
  expect(await client.cancelAccountDraft({ id: saved.id, revision: saved.revision }, "cancel")).toEqual({
    kind: "refused",
    code: "draft_closed",
  });
  expect(await client.orderAccounts({ cli: "claude", order: [] }, "order")).toEqual({ kind: "stale" });
});

it("handles idempotency, codex and quota requests", async () => {
  const values = new Map<string, string>();
  const storage = {
    getItem: (k: string) => values.get(k) ?? null,
    setItem: (k: string, v: string) => {
      values.set(k, v);
    },
  };
  const client = accountsFixture({ storage, online: () => true });
  const input = { cli: "codex" as const, label: "Codex" };
  const first = await client.startSignin(input, "same");
  expect(await client.startSignin(input, "same")).toEqual(first);
  expect(await client.startSignin({ ...input, label: "Other" }, "same")).toEqual({
    kind: "refused",
    code: "idempotency_conflict",
  });
  if (first.kind !== "recorded") throw new Error("missing");
  const waiting = await client.signin(first.value.id);
  expect(waiting.deviceCode).toBe("ABCD-12345");
  expect(
    await client.sendSigninCode(
      { id: waiting.id, revision: waiting.revision, etag: waiting.etag, code: "anything" },
      "code",
    ),
  ).toEqual({ kind: "refused", code: "code_not_requested" });
  const cancelled = await client.cancelSignin(
    { id: waiting.id, revision: waiting.revision, etag: waiting.etag },
    "cancel",
  );
  expect(cancelled).toMatchObject({
    kind: "recorded",
    value: { resultCode: "cancelled", link: null, deviceCode: null, codeRequested: false },
  });
  await client.startSignin({ cli: "claude", label: "Next" }, "next");
  expect(await client.signin(waiting.id)).toMatchObject({ state: "cancelled", resultCode: "cancelled" });
  const { load } = await import("./fixture/storage");
  const project = load(storage).data.projects[0];
  const waitingRequest = project.requests.find((r) => r.quotaWait)!;
  expect(waitingRequest.data.status).toBe("running");
  expect(
    await client.tryNow({ projectId: project.projectId, requestId: waitingRequest.data.request_id }, "wake"),
  ).toEqual({ kind: "recorded", value: { result: "woken" } });
  expect(
    await client.tryNow(
      { projectId: project.projectId, requestId: project.requests[0].data.request_id },
      "not-waiting",
    ),
  ).toEqual({ kind: "refused", code: "not_waiting" });
  expect(await client.tryNow({ projectId: project.projectId, requestId: "unknown" }, "unknown")).toEqual({
    kind: "refused",
    code: "missing",
  });
});

it("refreshes CSRF after rejection and reports a lost response", async () => {
  const { createApiClient } = await import("./api/api-client");
  let sessions = 0;
  let calls = 0;
  const client = createApiClient({
    origin: "http://localhost",
    fetch: async (url) => {
      if (new URL(String(url)).pathname === "/api/v1/session")
        return Response.json({ csrfToken: `csrf-${++sessions}` });
      calls++;
      if (calls === 1) return Response.json({ code: "invalid_csrf" }, { status: 403 });
      if (calls === 2) return Response.json({ kind: "recorded", value: { result: "woken" } });
      throw new Error("connection lost");
    },
    eventSource: () => {
      throw new Error("unused");
    },
    online: () => true,
  });
  const call = () => client.tryNow({ projectId: "p", requestId: "r" }, "key");
  await expect(call()).rejects.toThrow("response_lost");
  expect(await call()).toEqual({ kind: "recorded", value: { result: "woken" } });
  expect(sessions).toBe(2);
  await expect(call()).rejects.toThrow("response_lost");
});

it("signs an existing account in again without adding one", async () => {
  const values = new Map<string, string>();
  const client = accountsFixture({
    storage: {
      getItem: (k) => values.get(k) ?? null,
      setItem: (k, v) => {
        values.set(k, v);
      },
    },
    online: () => true,
  });
  const started = await client.startSignin({ cli: "codex", label: "Codex", accountId: "codex-1" }, "again");
  if (started.kind !== "recorded") throw new Error("missing");
  await client.signin(started.value.id);
  await client.signin(started.value.id);
  expect(await client.signin(started.value.id)).toMatchObject({ state: "signed_in", accountId: "codex-1" });
  const accounts = (await client.accounts()).clis[1].accounts;
  expect(accounts.map((a) => [a.id, a.revision])).toEqual([["codex-1", 2]]);
});

it("sends refresh models with omitted and null fields intact", async () => {
  const { accountsApi } = await import("./api/accounts-client");
  const calls: { path: string; init?: RequestInit }[] = [];
  const client = accountsApi({
    request: async (path, init) => {
      calls.push({ path, init });
      return Response.json({ kind: "recorded", value: {} });
    },
    json: (response) => response.json(),
    token: async () => "csrf",
    forgetToken: () => {},
    online: () => true,
  });
  await client.refreshModels({ id: "a/1", revision: 1, etag: "tag" }, "refresh");
  expect(calls[0].path).toBe("/api/v1/accounts/a%2F1/models");
  expect(JSON.parse(String(calls[0].init?.body))).toEqual({ revision: 1 });
  expect(new Headers(calls[0].init?.headers).get("If-Match")).toBe("tag");
  expect(new Headers(calls[0].init?.headers).get("Idempotency-Key")).toBe("refresh");
});

it("lists models without checking them and preserves account choices", async () => {
  const values = new Map<string, string>();
  const client = accountsFixture({
    storage: {
      getItem: (k) => values.get(k) ?? null,
      setItem: (k, v) => {
        values.set(k, v);
      },
    },
    online: () => true,
  });
  const account = (await client.accounts()).clis[1].accounts[0];
  const base = { id: account.id, revision: account.revision, etag: account.etag };
  expect(await client.refreshModels({ ...base, id: "unknown" }, "missing")).toEqual({
    kind: "refused",
    code: "missing",
  });
  expect(await client.refreshModels({ ...base, revision: 0 }, "stale-rev")).toEqual({ kind: "stale" });
  expect(await client.refreshModels({ ...base, etag: "old" }, "stale-tag")).toEqual({ kind: "stale" });
  const input = base;
  const first = await client.refreshModels(input, "first");
  if (first.kind !== "recorded") throw new Error("missing draft");
  expect(await client.refreshModels(input, "first")).toEqual(first);
  expect(await client.refreshModels({ ...input, revision: account.revision + 1 }, "first")).toEqual({
    kind: "refused",
    code: "idempotency_conflict",
  });
  expect(await client.refreshModels(base, "busy")).toEqual({ kind: "refused", code: "account_busy" });
  expect((await client.accounts()).clis[1].accounts[0].modelJob).toEqual({ kind: "list", state: "pending" });
  expect((await client.accountDraft(first.value.id)).state).toBe("checking");
  expect((await client.accounts()).clis[1].accounts[0].modelJob).toEqual({ kind: "list", state: "checking" });
  const done = await client.accountDraft(first.value.id);
  expect(done).toMatchObject({ purpose: "models", state: "checked", resultCode: "ok" });
  expect(
    await client.saveAccountDraft(
      { id: done.id, revision: done.revision, fingerprint: done.fingerprint },
      "save-models",
    ),
  ).toEqual({ kind: "refused", code: "check_invalid" });
  const updated = (await client.accounts()).clis[1].accounts[0];
  expect(updated).toMatchObject({
    revision: account.revision,
    state: account.state,
  });
  expect(updated.models.find((m) => m.model === "sample-cheap")).toMatchObject({
    status: "available",
    source: "check",
    checkedAt: expect.any(String),
  });
  const failed = await client.refreshModels(
    { id: updated.id, revision: updated.revision, etag: updated.etag },
    "failed",
  );
  if (failed.kind !== "recorded") throw new Error("missing draft");
  await client.accountDraft(failed.value.id);
  expect(await client.accountDraft(failed.value.id)).toMatchObject({
    state: "checked",
    resultCode: "ok",
  });
  const after = (await client.accounts()).clis[1].accounts[0];
  expect(after).toMatchObject({
    revision: updated.revision,
    state: updated.state,
  });
  expect(after.models).toEqual(account.models);
  expect(after.modelJob).toBeNull();
  await client.removeAccount({ id: after.id, revision: after.revision, etag: after.etag }, "remove");
  expect(
    await client.refreshModels({ id: after.id, revision: after.revision, etag: after.etag }, "removed"),
  ).toEqual({ kind: "refused", code: "missing" });
});

it("sends a model allowance with its version", async () => {
  const { accountsApi } = await import("./api/accounts-client");
  const calls: { path: string; init?: RequestInit }[] = [];
  const client = accountsApi({
    request: async (path, init) => {
      calls.push({ path, init });
      return Response.json({ kind: "recorded", value: { revision: 2 } });
    },
    json: (response) => response.json(),
    token: async () => "csrf",
    forgetToken: () => {},
    online: () => true,
  });
  await client.allowModel({ id: "a/1", revision: 1, etag: "tag", model: "m/1", allowed: true }, "allow");
  expect(calls[0].path).toBe("/api/v1/accounts/a%2F1/models/allow");
  expect(JSON.parse(String(calls[0].init?.body))).toEqual({ revision: 1, model: "m/1", allowed: true });
  expect(new Headers(calls[0].init?.headers).get("If-Match")).toBe("tag");
});

it("maps refresh model refusals from the API", async () => {
  const { accountsApi } = await import("./api/accounts-client");
  let response = Response.json({ code: "account_busy" }, { status: 409 });
  const client = accountsApi({
    request: async () => response,
    json: (value) => value.json(),
    token: async () => "csrf",
    forgetToken: () => {},
    online: () => true,
  });
  const call = () => client.refreshModels({ id: "a", revision: 1, etag: "tag" }, "key");
  expect(await call()).toEqual({ kind: "refused", code: "account_busy" });
  response = Response.json({ kind: "stale" }, { status: 412 });
  expect(await call()).toEqual({ kind: "stale" });
  response = Response.json({}, { status: 404 });
  expect(await call()).toEqual({ kind: "refused", code: "missing" });
  response = Response.json({ code: "idempotency_conflict" }, { status: 409 });
  expect(await call()).toEqual({ kind: "refused", code: "idempotency_conflict" });
});

it("refuses invalid methods and pasted codes in a browser session", async () => {
  const data = new Map<string, string>();
  const storage = {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value);
    },
  };
  const client = accountsFixture({ storage, online: () => true });
  expect(await client.startSignin({ cli: "codex", label: "Test", method: "paste" }, "invalid")).toEqual({
    kind: "refused",
    code: "method_invalid",
  });
  const started = await client.startSignin({ cli: "claude", label: "Test", method: "browser" }, "start");
  if (started.kind !== "recorded") throw new Error("missing session");
  const waiting = await client.signin(started.value.id);
  expect(
    await client.sendSigninCode(
      { id: waiting.id, revision: waiting.revision, etag: waiting.etag, code: "x" },
      "code",
    ),
  ).toEqual({ kind: "refused", code: "code_not_requested" });
});

it("checks the requested models and only turns on those that answer", async () => {
  const data = new Map<string, string>();
  const client = accountsFixture({
    storage: {
      getItem: (k) => data.get(k) ?? null,
      setItem: (k, v) => {
        data.set(k, v);
      },
    },
    online: () => true,
  });
  const created = await client.createAccountDraft(
    {
      provider: "openai",
      kind: "api_key",
      label: "Partial",
      models: ["one", "sample-not-allowed", "three"],
      purpose: "save",
    },
    "partial",
  );
  if (created.kind !== "recorded") throw new Error("missing");
  await client.accountDraft(created.value.id);
  const checked = await client.accountDraft(created.value.id);
  expect(checked.resultCode).toBe("ok");
  expect(checked.result?.models.map((m) => m.status)).toEqual(["available", "not_allowed", "available"]);
  await client.saveAccountDraft(
    { id: checked.id, revision: checked.revision, fingerprint: checked.fingerprint },
    "save-partial",
  );
  const account = (await client.accounts()).clis[1].accounts.find((a) => a.label === "Partial")!;
  expect(account.models.map((m) => m.allowed)).toEqual([true, false, true]);
  const failed = await client.createAccountDraft(
    { provider: "openai", kind: "api_key", label: "None", models: ["sample-not-allowed"], purpose: "save" },
    "none",
  );
  if (failed.kind !== "recorded") throw new Error("missing");
  await client.accountDraft(failed.value.id);
  expect(await client.accountDraft(failed.value.id)).toMatchObject({
    state: "failed",
    resultCode: "model_missing",
  });
});
