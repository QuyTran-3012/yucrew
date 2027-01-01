import { describe, expect, it } from "vitest";
import { normalizeRepositoryUrl, reduceRepository, deliveryReasons } from "./repository-rules";
import { repositorySeed } from "./repository-seed";
import type { RepositoryState } from "./repository-state";
const good = [
  "https://github.com/example/notes",
  "https://GITHUB.COM/Example/Notes.git",
  "git@github.com:example/notes",
  "git@GITHUB.COM:EXAMPLE/NOTES.git",
  "ssh://git@github.com/example/notes",
  "ssh://git@GITHUB.COM/Example/Notes.git",
  "https://github.com/EXAMPLE/NOTES.GIT",
  "https://github.com/example/notes.git",
];
const bad = [
  "https://user@github.com/a/b",
  "https://user:pass@github.com/a/b",
  "https://github.com/a/b?x=1",
  "https://github.com/a/b#x",
  "https://github.com:443/a/b",
  "https://other.com/a/b",
  "file:///a/b",
  "ext::anything",
  "/a/b",
  "../a/b",
  "https://github.com/a/../b",
  "https://github.com/a/b/c",
  "https://github.com/a/b/",
  "https://github.com/a b/c",
  " https://github.com/a/b",
  "https://github.com/a/b\n",
  "https://github.com/a/%2e%2e",
  "git@github.com:a/b?x",
  "ssh://git@github.com:22/a/b",
  "ssh://user@github.com/a/b",
  "http://github.com/a/b",
  "https://github.com/a/b\u0000",
  "https://github.com/a\\b",
  "https://github.com/a/b%20",
  "https://github.com/a/.git",
];
const at = "2026-12-23T12:00:00Z";
const context = { at, id: "operation-test", activeRequestKeys: ["REQ-071"] };
function command(
  state: RepositoryState,
  action: "clone" | "sync" | "archive" | "disable" | "check-access",
  key: string = action,
) {
  const repo = state.repositories[0];
  return {
    kind: "command" as const,
    input: {
      projectId: repo.data.project_id,
      repositoryId: repo.data.repository_id,
      revision: repo.data.revision,
      etag: repo.etag,
      idempotencyKey: key,
      action,
    },
  };
}
describe("repository URL boundary", () => {
  it("canonicalizes eight GitHub transports to one identity", () => {
    for (const url of good) expect(normalizeRepositoryUrl(url)).toBe("https://github.com/example/notes");
  });
  it("rejects unsafe values without reflecting them", () => {
    for (const url of bad) {
      expect(normalizeRepositoryUrl(url) === null).toBe(true);
      const state = repositorySeed();
      const result = reduceRepository(
        state,
        {
          kind: "register",
          input: { projectId: "fixture-reading", idempotencyKey: "bad", url, profileRef: "github-read" },
        },
        context,
      );
      expect(result.result.kind).toBe("blocked");
      expect(result.next).toEqual(state);
      expect(JSON.stringify(result.result).includes(url)).toBe(false);
    }
  });
});
it("rejects the same identity over another transport and a second project binding", () => {
  const state = repositorySeed();
  for (const input of [
    { projectId: "fixture-reading", url: "git@github.com:EXAMPLE/NOTES.git" },
    { projectId: "fixture-workspace", url: "https://github.com/example/different" },
  ])
    expect(
      reduceRepository(
        state,
        { kind: "register", input: { ...input, profileRef: "github-read", idempotencyKey: "duplicate" } },
        context,
      ).result.kind,
    ).toBe("conflict");
});
it("changes only a repository branch when the profile is omitted", () => {
  const state = repositorySeed();
  const repository = state.repositories[0]!;
  const result = reduceRepository(
    state,
    {
      kind: "profile",
      input: {
        projectId: repository.data.project_id,
        repositoryId: repository.data.repository_id,
        revision: repository.data.revision,
        etag: repository.etag,
        idempotencyKey: "branch-edit",
        defaultBranch: "release",
      },
    },
    context,
  );
  expect(result.result.kind).toBe("recorded");
  expect(result.next.repositories[0]?.data.default_branch).toBe("release");
  expect(result.next.repositories[0]?.data.profile_ref).toBe(repository.data.profile_ref);
  expect(result.next.repositories[0]?.data.permissions).toEqual(repository.data.permissions);
});
it("does not promote clone_failed through checks or fetch, then retries as a new operation", () => {
  const initial = repositorySeed();
  initial.repositories = [initial.repositories[1]];
  let state = initial;
  expect(reduceRepository(state, command(state, "sync"), context).result.kind).toBe("blocked");
  const check = reduceRepository(state, command(state, "check-access"), context);
  expect(check.next.repositories[0].data.status).toBe("checking");
  state = reduceRepository(
    check.next,
    { kind: "complete", projectId: "fixture-sandbox", operationId: context.id },
    context,
  ).next;
  expect(state.repositories[0].data.status).toBe("clone_failed");
  const first = reduceRepository(state, command(state, "clone", "clone-1"), { ...context, id: "clone-1" });
  expect(first.result.kind).toBe("pending");
  expect(first.next.repositories[0].data.status).toBe("cloning");
  expect(reduceRepository(first.next, command(state, "clone", "clone-1"), context).next).toEqual(first.next);
  state = reduceRepository(
    first.next,
    { kind: "complete", projectId: "fixture-sandbox", operationId: "clone-1" },
    context,
  ).next;
  expect(state.repositories[0].data.status).toBe("clone_failed");
  const retry = reduceRepository(state, command(state, "clone", "clone-2"), { ...context, id: "clone-2" });
  state = reduceRepository(
    retry.next,
    { kind: "complete", projectId: "fixture-sandbox", operationId: "clone-2" },
    context,
  ).next;
  expect(state.repositories[0].data.status).toBe("ready");
  expect(state.operations.filter((o) => o.data.action === "clone")).toHaveLength(2);
  expect(deliveryReasons(state.repositories[0].data)).toEqual(["push_required", "pr_required"]);
});
it("fetch changes the observed SHA, keeps pinned plans outside the reducer, marks context stale", () => {
  const state = repositorySeed();
  const started = reduceRepository(state, command(state, "sync"), context);
  expect(started.next.repositories[0].data.status).toBe("syncing");
  const done = reduceRepository(
    started.next,
    { kind: "complete", projectId: "fixture-workspace", operationId: context.id },
    context,
  );
  expect(done.next.repositories[0].data.remote_sha).not.toBe(state.repositories[0].data.remote_sha);
  expect(done.next.repositories[0].contextStale).toBe(true);
  expect(state.repositories[0].contextStale).toBe(false);
});
it.each(["clone", "sync"] as const)("updates the map after %s and respects an off switch", (action) => {
  for (const enabled of [true, false]) {
    const state = repositorySeed();
    state.repositories[0].codeMap.state = enabled ? "none" : "off";
    const started = reduceRepository(state, command(state, action), context);
    const done = reduceRepository(
      started.next,
      { kind: "complete", projectId: "fixture-workspace", operationId: context.id },
      context,
    ).next.repositories[0];
    expect(done.codeMap.state).toBe(enabled ? "queued" : "off");
    expect(done.codeMap.commit).toBe(done.data.remote_sha);
  }
});
it("blocks archive with running request keys; disabling never cancels requests", () => {
  const state = repositorySeed();
  const archived = reduceRepository(state, command(state, "archive"), context);
  expect(archived.result).toEqual({
    kind: "blocked",
    reasons: ["active_requests"],
    requestKeys: ["REQ-071"],
  });
  expect(archived.next).toEqual(state);
  expect(reduceRepository(state, command(state, "disable"), context).next.repositories[0].data.status).toBe(
    "disabled",
  );
});
it("checks revision before creating another operation, requires ETag and separates keys", () => {
  const state = repositorySeed();
  const action = command(state, "sync");
  expect(
    reduceRepository(state, { ...action, input: { ...action.input, etag: "" } }, context).result.kind,
  ).toBe("precondition_required");
  const first = reduceRepository(state, action, context);
  expect(
    reduceRepository(first.next, { ...action, input: { ...action.input, idempotencyKey: "tab-2" } }, context)
      .result.kind,
  ).toBe("stale");
  expect(
    reduceRepository(first.next, { ...action, input: { ...action.input, action: "clone" } }, context).result
      .kind,
  ).toBe("conflict");
  expect(first.next.operations).toHaveLength(1);
});
it("profile changes invalidate permission evidence and revocation fences the old epoch", () => {
  let state = repositorySeed();
  const repo = state.repositories[0];
  const profile = reduceRepository(
    state,
    {
      kind: "profile",
      input: {
        projectId: repo.data.project_id,
        repositoryId: repo.data.repository_id,
        revision: repo.data.revision,
        etag: repo.etag,
        idempotencyKey: "profile",
        profileRef: "github-denied",
      },
    },
    context,
  );
  expect(profile.next.repositories[0].data.permission_revision).toBe(repo.data.permission_revision + 1);
  expect(profile.next.repositories[0].data.permissions.can_read).toBeNull();
  state = profile.next;
  const start = reduceRepository(state, command(state, "check-access"), context);
  state = reduceRepository(
    start.next,
    { kind: "complete", projectId: repo.data.project_id, operationId: context.id },
    context,
  ).next;
  expect(state.repositories[0].data.status).toBe("permission_denied");
  expect(state.repositories[0].data.epoch).toBeGreaterThan(repo.data.epoch);
});

it("never restores clone_failed through check, disable/enable, or sync even with an old clone path", () => {
  const state = repositorySeed();
  state.repositories[0].data.status = "clone_failed";
  state.repositories[0].data.error_code = "clone_failed";
  const start = reduceRepository(state, command(state, "check-access"), context);
  const checked = reduceRepository(
    start.next,
    { kind: "complete", projectId: "fixture-workspace", operationId: context.id },
    context,
  );
  expect(checked.next.repositories[0].data.status).toBe("clone_failed");
  expect(reduceRepository(state, command(state, "sync"), context).result.kind).toBe("blocked");
  const disabled = reduceRepository(state, command(state, "disable"), context).next;
  const repo = disabled.repositories[0];
  const enabled = reduceRepository(
    disabled,
    {
      kind: "command",
      input: {
        projectId: repo.data.project_id,
        repositoryId: repo.data.repository_id,
        revision: repo.data.revision,
        etag: repo.etag,
        idempotencyKey: "enable",
        action: "enable",
      },
    },
    context,
  );
  expect(enabled.next.repositories[0].data.status).toBe("clone_failed");
});
it("denies read for an unknown profile and retains observed SHA on a failed fetch", async () => {
  const { profilePermissions } = await import("./repository-state");
  expect(profilePermissions("unknown-profile")).toEqual({
    can_read: false,
    can_push: false,
    can_open_pr: false,
  });
  const state = repositorySeed();
  state.repositories = [state.repositories[1]];
  state.repositories[0].clonePath = "/worker/clones/example/agent-kit";
  state.repositories[0].data.status = "ready";
  state.repositories[0].data.error_code = null;
  state.repositories[0].data.remote_sha = "a".repeat(40);
  const start = reduceRepository(state, command(state, "sync"), context);
  const finished = reduceRepository(
    start.next,
    { kind: "complete", projectId: "fixture-sandbox", operationId: context.id },
    context,
  );
  expect(finished.next.repositories[0].data.status).toBe("sync_failed");
  expect(finished.next.repositories[0].data.remote_sha).toBe(state.repositories[0].data.remote_sha);
  expect(finished.next.operations[0].retryEligible).toBe(true);
});
