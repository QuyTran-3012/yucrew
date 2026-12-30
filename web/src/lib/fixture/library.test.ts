import { expect, it } from "vitest";
import { libraryFixture } from "./library";
import { librarySeed } from "./library-data";
import { load, save, STORAGE_KEY } from "./storage";

function testLocks() {
  let queue = Promise.resolve();
  return {
    request<T>(_key: string, callback: () => Promise<T>): Promise<T> {
      const next = queue.then(callback);
      queue = next.then(
        () => undefined,
        () => undefined,
      );
      return next;
    },
  };
}

function harness(owner = true, unavailable = false) {
  const map = new Map<string, string>();
  const storage = {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => {
      map.set(k, v);
    },
  };
  const options = {
    storage,
    owner,
    unavailable: () => unavailable,
    canRead: () => true,
    clock: () => "2026-12-27T00:00:00Z",
    locks: testLocks(),
  };
  return { client: libraryFixture(options), second: () => libraryFixture(options) };
}

it("shows seven cases and all kinds with a second page", async () => {
  const { client } = harness();
  const page = await client.libraryReleases();
  expect(page.kind).toBe("done");
  if (page.kind !== "done") throw Error();
  expect(page.value.items.length).toBe(50);
  expect(page.value.nextCursor).not.toBeNull();
  expect(
    page.value.items.slice(0, 7).map((r) => [r.state, r.active, r.revokedRights > 0, r.revokedOutdated > 0]),
  ).toEqual([
    ["approved", true, false, false],
    ["approved", false, false, false],
    ["verified", false, false, false],
    ["draft", false, false, false],
    ["approved", false, true, false],
    ["approved", false, false, true],
    ["draft", false, false, false],
  ]);
  expect(await client.libraryInstalled()).toMatchObject({ kind: "done", value: { imported: false } });
  expect(await client.libraryPolicy()).toMatchObject({
    kind: "done",
    value: { pilotPassed: false, policy: { cases_stacks: [] } },
  });
  const unproven = await client.libraryRelease(librarySeed.releases[3].detail.digest);
  expect(unproven.kind === "done" && unproven.value.value.items.some((i) => i.state === "unproven")).toBe(
    true,
  );
  const next = await client.libraryReleases(page.value.nextCursor!);
  expect(next.kind === "done" && next.value.items.length).toBeGreaterThan(0);
  const detail = await client.libraryRelease(librarySeed.releases[0].detail.digest);
  expect(detail.kind).toBe("done");
  if (detail.kind !== "done") throw Error();
  expect(new Set(detail.value.value.items.map((item) => item.kind)).size).toBe(8);
});

it("imports once, replays keys and detects conflicting reuse across tabs", async () => {
  const { client, second } = harness();
  const installed = await client.libraryInstalled();
  if (installed.kind !== "done") throw Error();
  const body = { digest: installed.value.digest, key: "import" };
  const first = await client.libraryImport(body);
  expect(first.kind).toBe("done");
  expect(await second().libraryImport(body)).toEqual(first);
  expect(await second().libraryImport({ ...body, digest: "0".repeat(64) })).toEqual({
    kind: "refused",
    code: "idempotency_conflict",
  });
  const again = await second().libraryImport({ ...body, key: "another" });
  expect(again).toEqual(first);
  expect(await second().libraryInstalled()).toMatchObject({ kind: "done", value: { imported: true } });
});

it("refuses unproven, revoked, and stale approval", async () => {
  const { client } = harness();
  const [, , proven, unproven, rights] = librarySeed.releases;
  async function approve(digest: string, revision = 1) {
    const detail = await client.libraryRelease(digest);
    if (detail.kind !== "done" || !detail.value.etag) throw Error();
    return client.libraryApprove({ digest, revision, etag: detail.value.etag, key: digest + revision });
  }
  expect(await approve(unproven.detail.digest)).toMatchObject({ kind: "refused", code: "not_verified" });
  expect(await approve(rights.detail.digest)).toMatchObject({ kind: "refused", code: "library_revoked" });
  expect(await approve(proven.detail.digest, 0)).toEqual({ kind: "stale", currentRevision: 1 });
  expect(await approve(proven.detail.digest)).toMatchObject({
    kind: "done",
    value: { state: "approved", revision: 2 },
  });
});

it("upgrades outdated to rights and hides every copy in detail and export", async () => {
  const { client, second } = harness();
  const sourceDigest = librarySeed.sharedSource;
  const first = await client.libraryWithdraw({
    sourceDigest,
    reason: "outdated",
    revision: null,
    key: "old",
  });
  expect(first).toMatchObject({ kind: "done", value: { revision: 1 } });
  const upgraded = await second().libraryWithdraw({
    sourceDigest,
    reason: "rights",
    revision: 1,
    key: "rights",
  });
  expect(upgraded).toMatchObject({ kind: "done", value: { revision: 2, copies: 1 } });
  expect(
    await client.libraryWithdraw({ sourceDigest, reason: "outdated", revision: 2, key: "back" }),
  ).toMatchObject({ kind: "refused", code: "revoked" });
  for (const release of librarySeed.releases.slice(0, 2)) {
    const result = await client.libraryRelease(release.detail.digest);
    if (result.kind !== "done") throw Error();
    const item = result.value.value.items.find((i) => i.id === "shared-rule");
    expect(item).toMatchObject({ state: "revoked_rights", content: null, sources: null });
    const exported = await second().libraryExport(release.detail.digest);
    if (exported.kind !== "done") throw Error();
    expect(exported.value.items.some((i) => i.id === "shared-rule")).toBe(false);
  }
});

it("checks bindings, etags, and retained state", async () => {
  const { client, second } = harness();
  const projectId = "fixture-workspace";
  const detail = await client.projectLibrary(projectId);
  if (detail.kind !== "done" || !detail.value.etag || !detail.value.value.binding) throw Error();
  const revision = detail.value.value.binding.revision;
  const base = { projectId, revision, etag: detail.value.etag, key: "confirm" };
  const scope = { path: "src", stack_id: "typescript", versions: { typescript: "5.9.3" } };
  expect(await client.libraryConfirm({ ...base, scopes: [{ ...scope, stack_id: "unknown" }] })).toMatchObject(
    { kind: "refused", code: "unknown_stack" },
  );
  expect(
    await client.libraryConfirm({
      ...base,
      key: "version",
      scopes: [{ ...scope, versions: { typescript: "1.0" } }],
    }),
  ).toMatchObject({ kind: "refused", code: "unsupported_version" });
  expect(await client.libraryConfirm({ ...base, key: "duplicate", scopes: [scope, scope] })).toMatchObject({
    kind: "refused",
    code: "invalid",
  });
  expect(await client.libraryConfirm({ ...base, key: "ok", scopes: [scope] })).toMatchObject({
    kind: "done",
  });
  expect(await second().projectLibrary(projectId)).toMatchObject({
    kind: "done",
    value: { value: { binding: { revision: revision + 1 } } },
  });
  expect(await second().libraryConfirm({ ...base, key: "stale", scopes: [] })).toEqual({
    kind: "stale",
    currentRevision: revision + 1,
  });
});

it("denies non-owner and has an unavailable switch", async () => {
  const nonowner = harness(false).client;
  expect(await nonowner.libraryInstalled()).toEqual({ kind: "not_found" });
  expect(await nonowner.libraryImport({ digest: "x", key: "x" })).toEqual({ kind: "not_found" });
  expect(await harness(true, true).client.libraryPolicy()).toEqual({
    kind: "unavailable",
    code: "library_unavailable",
  });
});

it("shows binding scenarios and project isolation", async () => {
  const { client } = harness();
  for (const [project, binding, proposal, differs] of [
    ["fixture-workspace", true, true, false],
    ["fixture-sandbox", true, true, true],
    ["fixture-reading", false, true, false],
    ["fixture-no-repository", false, false, false],
  ] as const) {
    const result = await client.projectLibrary(project);
    if (result.kind !== "done") throw Error();
    expect(!!result.value.value.binding).toBe(binding);
    expect(!!result.value.value.proposal).toBe(proposal);
    expect(result.value.value.proposalDiffers).toBe(differs);
  }
  expect(await client.projectLibrary("unknown")).toEqual({ kind: "not_found" });
});

it("rejects wrong decision revision and retains a rights decision on reload", async () => {
  const { client, second } = harness();
  const sourceDigest = librarySeed.sharedSource;
  expect(await client.libraryWithdraw({ sourceDigest, reason: "rights", revision: 1, key: "stale" })).toEqual(
    { kind: "stale", currentRevision: null },
  );
  expect(
    await client.libraryWithdraw({ sourceDigest, reason: "rights", revision: null, key: "first" }),
  ).toMatchObject({ kind: "done", value: { revision: 1 } });
  expect(
    await second().libraryWithdraw({ sourceDigest, reason: "outdated", revision: 1, key: "second" }),
  ).toEqual({ kind: "refused", code: "revoked" });
});

it("rejects prerelease and range versions", async () => {
  const { client } = harness();
  const projectId = "fixture-workspace";
  const result = await client.projectLibrary(projectId);
  if (result.kind !== "done" || !result.value.etag) throw Error();
  for (const [index, version] of ["5.9.3-beta.1", "^5.9.0"].entries()) {
    expect(
      await client.libraryConfirm({
        projectId,
        revision: 1,
        etag: result.value.etag,
        key: `version-${index}`,
        scopes: [{ path: "src", stack_id: "typescript", versions: { typescript: version } }],
      }),
    ).toMatchObject({ kind: "refused", code: "unsupported_version" });
  }
});

it("loads alongside pre-existing fixture storage and retains it after a write", async () => {
  const values = new Map<string, string>();
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value);
    },
  };
  save(storage, load(storage).data);
  const old = values.get(STORAGE_KEY);
  expect(old).toBeDefined();
  const locks = testLocks();
  const client = libraryFixture({
    storage,
    owner: true,
    unavailable: () => false,
    canRead: () => true,
    clock: () => "2026-12-27T00:00:00Z",
    locks,
  });
  const installed = await client.libraryInstalled();
  if (installed.kind !== "done") throw Error();
  expect((await client.libraryImport({ key: "old-storage", digest: installed.value.digest })).kind).toBe(
    "done",
  );
  expect(values.get(STORAGE_KEY)).toBe(old);
  expect(load(storage).reset).toBe(false);
  const reloaded = libraryFixture({
    storage,
    owner: true,
    unavailable: () => false,
    canRead: () => true,
    clock: () => "2026-12-27T00:00:00Z",
    locks,
  });
  expect(await reloaded.libraryInstalled()).toMatchObject({ kind: "done", value: { imported: true } });
});

it("serializes competing tabs with the same revision", async () => {
  const { client, second } = harness();
  const release = librarySeed.releases[2];
  const detail = await client.libraryRelease(release.detail.digest);
  if (detail.kind !== "done" || !detail.value.etag) throw Error();
  const input = { digest: release.detail.digest, revision: 1, etag: detail.value.etag };
  const outcomes = await Promise.all([
    client.libraryApprove({ ...input, key: "one" }),
    second().libraryApprove({ ...input, key: "two" }),
  ]);
  expect(outcomes.map((r) => r.kind).sort()).toEqual(["done", "stale"]);
});

it("blocks mutation without a cross-tab lock", async () => {
  const values = new Map<string, string>();
  const storage = {
    getItem: (k: string) => values.get(k) ?? null,
    setItem: (k: string, v: string) => {
      values.set(k, v);
    },
  };
  const client = libraryFixture({
    storage,
    owner: true,
    unavailable: () => false,
    canRead: () => true,
    clock: () => "2026-12-27T00:00:00Z",
    locks: null,
  });
  await expect(client.libraryImport({ digest: librarySeed.installedDigest, key: "no-lock" })).rejects.toThrow(
    "locks_unavailable",
  );
  expect(await client.libraryInstalled()).toMatchObject({ kind: "done", value: { imported: false } });
});

it("denies every library operation to a non-owner and exposes unavailability", async () => {
  for (const client of [harness(false).client, harness(true, true).client]) {
    const operations = [
      () => client.libraryReleases(),
      () => client.libraryRelease("x"),
      () => client.libraryExport("x"),
      () => client.libraryPolicy(),
      () => client.libraryInstalled(),
      () => client.projectLibrary("fixture-workspace"),
      () => client.libraryImport({ key: "i", digest: "x" }),
      () => client.libraryApprove({ key: "a", digest: "x", etag: '"e"', revision: 1 }),
      () => client.libraryWithdraw({ key: "w", sourceDigest: "x", reason: "rights", revision: null }),
      () =>
        client.libraryConfirm({
          key: "c",
          projectId: "fixture-workspace",
          etag: '"e"',
          revision: 1,
          scopes: [],
        }),
    ];
    const first = await operations[0]();
    for (const operation of operations) expect(await operation()).toEqual(first);
    expect(["not_found", "unavailable"]).toContain(first.kind);
  }
});

it("rejects contradictory technology versions in the same folder", async () => {
  const { client } = harness();
  const projectId = "fixture-workspace";
  const view = await client.projectLibrary(projectId);
  if (view.kind !== "done" || !view.value.etag) throw Error();
  const result = await client.libraryConfirm({
    projectId,
    revision: 1,
    etag: view.value.etag,
    key: "versions-conflict",
    scopes: [
      { path: "src", stack_id: "typescript", versions: { typescript: "5.9.2" } },
      { path: "src", stack_id: "react", versions: { typescript: "5.9.3", react: "19.3.1" } },
    ],
  });
  expect(result).toEqual({ kind: "refused", code: "invalid", folder: null });
});

it("limits usage to readable projects and confirmed scopes", async () => {
  const map = new Map<string, string>();
  const client = libraryFixture({
    storage: {
      getItem: (key) => map.get(key) ?? null,
      setItem: (key, value) => {
        map.set(key, value);
      },
    },
    owner: false,
    unavailable: () => false,
    canRead: (id) => id === "fixture-workspace",
    clock: () => "",
    locks: null,
    projects: [
      { projectId: "fixture-workspace", projectName: "Atlas" },
      { projectId: "fixture-sandbox", projectName: "Beacon" },
    ],
  });
  expect(await client.libraryUsage()).toEqual({
    kind: "done",
    value: {
      items: [
        {
          stackId: "typescript",
          projects: [{ projectId: "fixture-workspace", name: "Atlas", paths: ["."] }],
        },
      ],
    },
  });
});
