import { expect, it } from "vitest";
import { createHarness } from "./test-harness";
import { load } from "./storage";

it("records once across tabs and a lost response, with the server's fixed request", async () => {
  const h = createHarness();
  const before = await h.client.snapshot(h.projectId);
  const input = { projectId: h.projectId, idempotencyKey: "record-state" };
  h.dropNextResponse();
  await expect(h.client.recordCurrentState(input)).rejects.toThrow("response_lost");
  const result = await h.secondTab().recordCurrentState(input);
  expect(result.kind).toBe("recorded");
  expect(await h.client.recordCurrentState(input)).toEqual(result);
  const after = await h.client.snapshot(h.projectId);
  expect(after.requests).toHaveLength(before.requests.length + 1);
  const request = after.requests.at(-1)!;
  expect(request.title).toBe("Ghi hiện trạng repository");
  expect(request.workflow).toBe("small-change");
  expect(request.flags).toMatchObject({ touches_ui: false, touches_backend: false, design_choice: "skip" });
  expect(request.baseSha).toBe("1234567890abcdef1234567890abcdef12345678");
  expect(request.plans.at(-1)!.data.tasks.flatMap((t) => t.allowed_files)).toEqual([
    "docs/architecture/current-state.md",
    "docs/design-system.md",
  ]);
});

it.each([
  ["disabled", true, "repository_disabled"],
  ["clone_failed", true, "clone_required"],
  ["ready", false, "read_required"],
  ["syncing", true, "repository_base_unreadable"],
] as const)("refuses %s/read=%s without creating a request", async (status, read, reason) => {
  const h = createHarness();
  const { data } = load({ getItem: () => null, setItem: () => {} });
  data.repositories.repositories[0].data.status = status;
  data.repositories.repositories[0].data.permissions.can_read = read;
  h.setRaw(JSON.stringify(data));
  expect(await h.client.recordCurrentState({ projectId: h.projectId, idempotencyKey: "deny" })).toEqual({
    kind: "blocked",
    reasons: [reason],
  });
});

it.each([
  [["Architecture.md"], ["docs/design-system.md"], ["Architecture.md"]],
  [["DOCS/UI/DESIGN-SYSTEM.MD"], ["docs/architecture/current-state.md"], ["DOCS/UI/DESIGN-SYSTEM.MD"]],
] as const)("preserves equivalent documents: %s", async (paths, write, existing) => {
  const h = createHarness();
  const { data } = load({ getItem: () => null, setItem: () => {} });
  data.repositories.currentStatePaths = { "repository-1": [...paths] };
  h.setRaw(JSON.stringify(data));
  expect(
    (await h.client.recordCurrentState({ projectId: h.projectId, idempotencyKey: "partial" })).kind,
  ).toBe("recorded");
  const request = (await h.client.snapshot(h.projectId)).requests.at(-1)!;
  expect(request.fixtureCurrentState).toMatchObject({ write, existing });
  expect(request.plans.at(-1)!.data.tasks.flatMap((task) => task.allowed_files)).toEqual(write);
});
it("refuses when both equivalents exist, the base is missing, or the repository has no code", async () => {
  for (const reason of ["documents_exist", "repository_base_unreadable", "empty_repository_use_feature"]) {
    const h = createHarness();
    const { data } = load({ getItem: () => null, setItem: () => {} });
    const count = data.projects[0].requests.length;
    if (reason === "documents_exist")
      data.repositories.currentStatePaths = { "repository-1": ["Architecture.md", "docs/design-system.md"] };
    if (reason === "repository_base_unreadable") data.repositories.repositories[0].data.remote_sha = null;
    if (reason === "empty_repository_use_feature") data.projects[0].repositoryHasCode = false;
    h.setRaw(JSON.stringify(data));
    expect(await h.client.recordCurrentState({ projectId: h.projectId, idempotencyKey: "denied" })).toEqual({
      kind: "blocked",
      reasons: [reason],
    });
    expect((await h.client.snapshot(h.projectId)).requests).toHaveLength(count);
  }
});
it("uses the same create namespace but refuses reuse for another resource", async () => {
  const h = createHarness();
  const input = { projectId: h.projectId, idempotencyKey: "shared-key" };
  expect((await h.client.recordCurrentState(input)).kind).toBe("recorded");
  expect(
    await h.client.createRequest({
      ...input,
      title: "Ghi hiện trạng repository",
      workflow: "small-change",
      touchesUi: false,
    }),
  ).toEqual({ kind: "conflict", code: "idempotency_conflict" });
});
it("reconciles pending creation and enforces project and offline boundaries", async () => {
  const h = createHarness();
  const input = { projectId: h.projectId, idempotencyKey: "waiting" };
  const count = (await h.client.snapshot(h.projectId)).requests.length;
  h.holdPending();
  const pending = await h.client.recordCurrentState(input);
  expect(pending.kind).toBe("pending");
  expect(await h.client.recordCurrentState(input)).toEqual(pending);
  if (pending.kind !== "pending") throw Error("expected pending");
  await h.client.getCommandStatus(pending.statusUrl);
  await h.client.getCommandStatus(pending.statusUrl);
  expect((await h.client.snapshot(h.projectId)).requests).toHaveLength(count + 1);
  expect(await h.client.recordCurrentState({ ...input, projectId: h.foreignProjectId })).toEqual({
    kind: "blocked",
    reasons: ["project_unavailable"],
  });
  h.setOffline(true);
  expect(await h.client.recordCurrentState({ ...input, idempotencyKey: "offline" })).toEqual({
    kind: "blocked",
    reasons: ["offline"],
  });
});

it.each(["", "bad/key", "x".repeat(101)])("refuses malformed command keys", async (idempotencyKey) => {
  const h = createHarness();
  expect(await h.client.recordCurrentState({ projectId: h.projectId, idempotencyKey })).toEqual({
    kind: "blocked",
    reasons: ["invalid_idempotency_key"],
  });
});
it("does not replay pending creation across different resources", async () => {
  const { currentStateRequest } = await import("./current-state");
  const h = createHarness();
  h.holdPending();
  const input = { projectId: h.projectId, idempotencyKey: "cross-resource-pending" };
  expect((await h.client.recordCurrentState(input)).kind).toBe("pending");
  expect(await h.client.createRequest({ ...currentStateRequest, ...input })).toEqual({
    kind: "conflict",
    code: "idempotency_conflict",
  });
});

it("ignores client-side request fields just like the API client's empty body", async () => {
  const h = createHarness();
  const input = {
    projectId: h.projectId,
    idempotencyKey: "fixed-body",
    title: "Client override",
    workflow: "feature",
    touchesUi: true,
  };
  expect((await h.client.recordCurrentState(input)).kind).toBe("recorded");
  const request = (await h.client.snapshot(h.projectId)).requests.at(-1)!;
  expect(request.title).toBe("Ghi hiện trạng repository");
  expect(request.workflow).toBe("small-change");
  expect(request.flags.touches_ui).toBe(false);
});

it("previews documentation changes within the server ceiling", async () => {
  const { diffForTask, taskFiles } = await import("./content/diffs");
  const h = createHarness();
  await h.client.recordCurrentState({ projectId: h.projectId, idempotencyKey: "doc-diff" });
  const request = (await h.client.snapshot(h.projectId)).requests.at(-1)!;
  expect(diffForTask(request).files).toEqual(request.fixtureCurrentState!.write);
  expect(taskFiles(request, 0)).toEqual(request.fixtureCurrentState!.write);
  expect(diffForTask(request).text).toContain(request.baseSha);
});

it("uses documentation acceptance criteria in the created request", async () => {
  const h = createHarness();
  await h.client.recordCurrentState({ projectId: h.projectId, idempotencyKey: "doc-criteria" });
  const snapshot = await h.client.snapshot(h.projectId);
  const request = snapshot.requests.at(-1)!;
  const artifact = snapshot.artifacts.find(
    (a) => a.data.request_id === request.data.request_id && a.content.kind === "acceptance",
  )!;
  expect(artifact.content.kind).toBe("acceptance");
  if (artifact.content.kind !== "acceptance") throw Error("expected acceptance");
  expect(artifact.content.value.criteria.map((c) => c.text)).toEqual([
    "Only the missing documentation files are written",
    "Equivalent existing documents are preserved and referenced",
    "Claims cite files and lines at the pinned base commit",
    "Existing implementation variants are documented without changing source code",
  ]);
});
