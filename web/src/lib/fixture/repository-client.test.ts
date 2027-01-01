import { expect, it } from "vitest";
import { createHarness } from "./test-harness";
import { load } from "./storage";

it.each(["clone_failed", "syncing"] as const)(
  "does not expose the stored clone path while the binding is %s",
  async (status) => {
    const h = createHarness();
    const { data } = load({ getItem: () => null, setItem: () => {} });
    data.repositories.repositories[0].data.status = status;
    h.setRaw(JSON.stringify(data));
    const view = await h.client.getRepositoryView(h.projectId, "repository-1");
    expect(view.clonePath).toBeNull();
    expect(view.data.remote_sha).toBe("1234567890abcdef1234567890abcdef12345678");
  },
);

it("retains the clone and commit after a failed fetch and can fetch again", async () => {
  const h = createHarness({ allProjects: true });
  const { data } = load({ getItem: () => null, setItem: () => {} });
  const repo = data.repositories.repositories[1];
  repo.data.status = "ready";
  repo.data.error_code = null;
  repo.data.remote_sha = "a".repeat(40);
  repo.clonePath = "/worker/clones/example/agent-kit";
  h.setRaw(JSON.stringify(data));
  const projectId = repo.data.project_id;
  const command = async (key: string) => {
    const view = await h.client.getRepositoryView(projectId, repo.data.repository_id);
    return h.client.repositoryCommand({
      projectId,
      repositoryId: repo.data.repository_id,
      revision: view.data.revision,
      etag: view.etag,
      action: "sync",
      idempotencyKey: key,
    });
  };
  expect((await command("first-fetch")).kind).toBe("pending");
  const first = (await h.client.listRepositoryOperations(projectId, repo.data.repository_id))[0];
  expect((await h.client.getOperation(projectId, first.data.operation_id)).status).toBe("failed");
  const failed = await h.client.getRepositoryView(projectId, repo.data.repository_id);
  expect(failed.data.status).toBe("sync_failed");
  expect(failed.clonePath).toBe(repo.clonePath);
  expect(failed.data.remote_sha).toBe("a".repeat(40));
  expect((await command("retry-fetch")).kind).toBe("pending");
  const retry = (await h.client.listRepositoryOperations(projectId, repo.data.repository_id)).find(
    (operation) => operation.data.status === "running",
  )!;
  expect((await h.client.getOperation(projectId, retry.data.operation_id)).status).toBe("succeeded");
  const ready = await h.client.getRepositoryView(projectId, repo.data.repository_id);
  expect(ready.data.status).toBe("ready");
  expect(ready.data.remote_sha).not.toBe(failed.data.remote_sha);
});
it("lists bindings once per project and keeps Reading List unbound", async () => {
  const h = createHarness({ allProjects: true });
  const projects = await h.client.listProjects();
  expect(projects.map((p) => p.name)).toContain("Reading List");
  expect(
    await Promise.all(projects.map(async (p) => (await h.client.listRepositories(p.projectId)).items.length)),
  ).toEqual([1, 1, 0]);
});
it("serializes tabs, persists pending jobs, and a look completes exactly the existing job", async () => {
  const h = createHarness();
  const binding = (await h.client.listRepositories(h.projectId)).items[0];
  const view = await h.client.getRepositoryView(h.projectId, binding.repository_id);
  const before = await h.client.snapshot(h.projectId);
  const input = {
    projectId: h.projectId,
    repositoryId: binding.repository_id,
    revision: binding.revision,
    etag: view.etag,
    action: "sync" as const,
    idempotencyKey: "fetch",
  };
  const [a, b] = await Promise.all([
    h.client.repositoryCommand(input),
    h.secondTab().repositoryCommand({ ...input, idempotencyKey: "tab-2" }),
  ]);
  expect([a.kind, b.kind].sort()).toEqual(["pending", "stale"]);
  expect((await h.client.getRepository(h.projectId, binding.repository_id)).status).toBe("syncing");
  const reload = h.secondTab();
  expect(await reload.repositoryCommand(input)).toEqual(a);
  const operations = await reload.listRepositoryOperations(h.projectId, binding.repository_id);
  expect(operations).toHaveLength(1);
  expect((await reload.getOperation(h.projectId, operations[0].data.operation_id)).status).toBe("succeeded");
  expect(await reload.listRepositoryOperations(h.projectId, binding.repository_id)).toHaveLength(1);
  expect((await reload.snapshot(h.projectId)).requests).toEqual(before.requests);
  expect((await reload.getRepository(h.projectId, binding.repository_id)).remote_sha).not.toBe(
    binding.remote_sha,
  );
});
it("refuses foreign reads, foreign operations and offline writes", async () => {
  const h = createHarness();
  await expect(h.client.listRepositories(h.foreignProjectId)).rejects.toThrow("project_unavailable");
  await expect(h.client.getOperation(h.foreignProjectId, "anything")).rejects.toThrow("project_unavailable");
  h.setOffline(true);
  expect(
    await h.client.registerRepository({
      projectId: h.projectId,
      url: "https://github.com/example/new",
      profileRef: "github-read",
      idempotencyKey: "offline",
    }),
  ).toEqual({ kind: "blocked", reasons: ["offline"] });
});
it("reconciles response loss with the same key, and profile checks never register a binding", async () => {
  const h = createHarness({ allProjects: true });
  const input = {
    projectId: "fixture-reading",
    url: "https://github.com/example/reading-list",
    profileRef: "github-read",
    idempotencyKey: "register",
  };
  expect((await h.client.checkRepositoryAccess(input)).kind).toBe("recorded");
  expect((await h.client.listRepositories(input.projectId)).items).toEqual([]);
  h.dropNextResponse();
  await expect(h.client.registerRepository(input)).rejects.toThrow("response_lost");
  const replay = await h.secondTab().registerRepository(input);
  expect(replay.kind).toBe("recorded");
  expect((await h.client.listRepositories(input.projectId)).items).toHaveLength(1);
  expect(await h.client.registerRepository(input)).toEqual(replay);
});

it("disable blocks new requests while preserving active requests and existing command replay", async () => {
  const h = createHarness();
  const newRequest = {
    projectId: h.projectId,
    title: "Before disable",
    workflow: "small-change" as const,
    touchesUi: false,
    idempotencyKey: "before-disable",
  };
  const recorded = await h.client.createRequest(newRequest);
  const before = await h.client.snapshot(h.projectId);
  const binding = (await h.client.listRepositories(h.projectId)).items[0];
  const view = await h.client.getRepositoryView(h.projectId, binding.repository_id);
  await h.client.repositoryCommand({
    projectId: h.projectId,
    repositoryId: binding.repository_id,
    revision: binding.revision,
    etag: view.etag,
    idempotencyKey: "disable",
    action: "disable",
  });
  expect(await h.client.createRequest({ ...newRequest, idempotencyKey: "after-disable" })).toEqual({
    kind: "blocked",
    reasons: ["repository_disabled"],
  });
  expect(await h.client.createRequest(newRequest)).toEqual(recorded);
  expect((await h.client.snapshot(h.projectId)).requests).toEqual(before.requests);
});

it("records current permission evidence on registration without granting delivery to a read-only profile", async () => {
  const h = createHarness({ allProjects: true });
  const input = {
    projectId: "fixture-reading",
    url: "https://github.com/example/reading-list",
    profileRef: "github-read",
    idempotencyKey: "with-evidence",
  };
  const result = await h.client.registerRepository(input);
  expect(result.kind).toBe("recorded");
  const binding = (await h.client.listRepositories(input.projectId)).items[0];
  expect(binding.status).toBe("registered");
  expect(binding.permissions).toEqual({ can_read: true, can_push: false, can_open_pr: false });
  expect(binding.checked_at).not.toBeNull();
  expect(binding.check_source).toBe("fixture_profile");
  expect(binding.github_repo_id).not.toBeNull();
});

it("preserves checked permissions when only the default branch changes", async () => {
  const h = createHarness();
  const before = await h.client.getRepositoryView(h.projectId, "repository-1");
  const result = await h.client.updateRepositoryProfile({
    projectId: h.projectId,
    repositoryId: "repository-1",
    revision: before.data.revision,
    etag: before.etag,
    defaultBranch: "release",
    idempotencyKey: "branch-only-update",
  });
  expect(result.kind).toBe("recorded");
  const after = await h.client.getRepositoryView(h.projectId, "repository-1");
  expect(after.data.default_branch).toBe("release");
  expect(after.data.permissions).toEqual(before.data.permissions);
  expect(after.data.checked_at).toBe(before.data.checked_at);
  expect(after.data.permission_revision).toBe(before.data.permission_revision);
});

it("keeps an uncloned project manageable but blocks starting a new request", async () => {
  const h = createHarness({ allProjects: true });
  const input = {
    projectId: "fixture-reading",
    title: "Read a book",
    workflow: "small-change" as const,
    touchesUi: false,
    idempotencyKey: "uncloned",
  };
  expect(await h.client.createRequest(input)).toEqual({ kind: "blocked", reasons: ["clone_required"] });
  expect((await h.client.snapshot(input.projectId)).requests).toHaveLength(0);
  expect(await h.client.listRepositoryProfiles(input.projectId)).toContain("github-read");
});
it("retains a completed operation receipt for disable without changing active requests", async () => {
  const h = createHarness();
  const view = await h.client.getRepositoryView(h.projectId, "repository-1");
  const before = await h.client.snapshot(h.projectId);
  const result = await h.client.repositoryCommand({
    projectId: h.projectId,
    repositoryId: view.data.repository_id,
    revision: view.data.revision,
    etag: view.etag,
    action: "disable",
    idempotencyKey: "log-disable",
  });
  expect(result.kind).toBe("recorded");
  const operations = await h.client.listRepositoryOperations(h.projectId, view.data.repository_id);
  expect(operations).toHaveLength(1);
  expect(operations[0].data.action).toBe("disable");
  expect(operations[0].data.status).toBe("succeeded");
  expect(operations[0].finishedAt).not.toBeNull();
  expect((await h.client.snapshot(h.projectId)).requests).toEqual(before.requests);
});

it("refuses to rebuild when the code graph is off", async () => {
  const h = createHarness();
  let view = await h.client.getRepositoryView(h.projectId, "repository-1");
  const base = { projectId: h.projectId, repositoryId: "repository-1" };
  expect(
    (
      await h.client.codeMapCommand({
        ...base,
        revision: view.data.revision,
        etag: view.etag,
        enabled: false,
        idempotencyKey: "turn-off",
      })
    ).kind,
  ).toBe("recorded");
  view = await h.client.getRepositoryView(h.projectId, "repository-1");
  expect(
    await h.client.codeMapCommand({
      ...base,
      revision: view.data.revision,
      etag: view.etag,
      idempotencyKey: "rebuild-off",
    }),
  ).toEqual({ kind: "blocked", reasons: ["code_map_unavailable"] });
});

it("denies a non-owner graph write and exposes read-only controls", async () => {
  const h = createHarness({ libraryOwner: false });
  const view = await h.client.getRepositoryView(h.projectId, "repository-1");
  expect(view.canWrite).toBe(false);
  expect(
    await h.client.codeMapCommand({
      projectId: h.projectId,
      repositoryId: "repository-1",
      revision: view.data.revision,
      etag: view.etag,
      idempotencyKey: "no-write",
      enabled: false,
    }),
  ).toEqual({ kind: "blocked", reasons: ["owner_required"] });
});
