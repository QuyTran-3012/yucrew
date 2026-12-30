import { describe, expect, it } from "vitest";
import type { StudioClient, DecisionInput, NewRequest } from "./studio-client";
import { pendingGates, sameOriginStatusUrl } from "./studio-client";
export interface ClientHarness {
  client: StudioClient;
  projectId: string;
  foreignProjectId: string;
  secondTab(): StudioClient;
  prepareLibrary(): Promise<void>;
  nonOwner(): Promise<StudioClient>;
  dropNextResponse(): void;
  holdPending(): void;
  createStreamGap(): Promise<void>;
}
export function studioClientContract(factory: () => ClientHarness | Promise<ClientHarness>) {
  describe("portable LibraryClient contract", () => {
    it("reads library views and hides missing resources", async () => {
      const h = await factory();
      expect((await h.client.libraryReleases()).kind).toBe("done");
      expect((await h.client.libraryPolicy()).kind).toBe("done");
      expect((await h.client.libraryInstalled()).kind).toBe("done");
      expect((await h.client.projectLibrary(h.projectId)).kind).toBe("done");
      expect(await h.client.libraryRelease("0".repeat(64))).toEqual({ kind: "not_found" });
      expect(await h.client.libraryExport("0".repeat(64))).toEqual({ kind: "not_found" });
      expect(await h.client.projectLibrary("missing-project")).toEqual({ kind: "not_found" });
    });
    it("denies all writes to a non-owner", async () => {
      const h = await factory();
      const client = await h.nonOwner();
      const expected = { kind: "not_found" };
      expect(await client.libraryInstalled()).toEqual(expected);
      expect(await client.libraryImport({ digest: "0".repeat(64), key: "nonowner-import" })).toEqual(
        expected,
      );
      expect(
        await client.libraryApprove({
          digest: "0".repeat(64),
          key: "nonowner-approve",
          revision: 1,
          etag: '"e"',
        }),
      ).toEqual(expected);
      expect(
        await client.libraryWithdraw({
          sourceDigest: "0".repeat(64),
          key: "nonowner-withdraw",
          reason: "rights",
          revision: null,
        }),
      ).toEqual(expected);
      expect(
        await client.libraryConfirm({
          projectId: h.projectId,
          key: "nonowner-confirm",
          revision: 0,
          etag: '"e"',
          scopes: [],
        }),
      ).toEqual(expected);
    });
    it("rejects changed imports and invalid keys", async () => {
      const h = await factory();
      const installed = await h.client.libraryInstalled();
      if (installed.kind !== "done") throw Error();
      expect(await h.client.libraryImport({ digest: "0".repeat(64), key: "changed" })).toEqual({
        kind: "refused",
        code: "library_changed",
      });
      expect(await h.client.libraryImport({ digest: installed.value.digest, key: "" })).toEqual({
        kind: "refused",
        code: "invalid_idempotency_key",
      });
      expect(
        await h.client.libraryConfirm({
          projectId: "missing-project",
          key: "missing-project",
          etag: '"e"',
          revision: 0,
          scopes: [],
        }),
      ).toEqual({ kind: "not_found" });
    });
    it("withdraws outdated then rights and hides affected content", async () => {
      const h = await factory();
      const installed = await h.client.libraryInstalled();
      if (installed.kind !== "done") throw Error();
      const imported = await h.client.libraryImport({
        digest: installed.value.digest,
        key: "withdraw-import",
      });
      if (imported.kind !== "done") throw Error();
      const before = await h.client.libraryRelease(installed.value.digest);
      if (before.kind !== "done") throw Error();
      const source = before.value.value.items
        .flatMap((i) => i.sources ?? [])
        .find((s) => s.digest !== null)?.digest;
      if (!source) throw Error("no source");
      const ids = before.value.value.items
        .filter((i) => i.sources?.some((s) => s.digest === source || s.parentDigest === source))
        .map((i) => i.id);
      expect(ids.length).toBeGreaterThan(0);
      expect(
        await h.client.libraryWithdraw({
          sourceDigest: source,
          reason: "outdated",
          revision: 1,
          key: "withdraw-stale",
        }),
      ).toEqual({ kind: "stale", currentRevision: null });
      expect(
        await h.client.libraryWithdraw({
          sourceDigest: source,
          reason: "outdated",
          revision: null,
          key: "withdraw-old",
        }),
      ).toMatchObject({ kind: "done", value: { revision: 1 } });
      expect(
        await h
          .secondTab()
          .libraryWithdraw({ sourceDigest: source, reason: "rights", revision: 1, key: "withdraw-rights" }),
      ).toMatchObject({ kind: "done", value: { revision: 2 } });
      expect(
        await h.client.libraryWithdraw({
          sourceDigest: source,
          reason: "outdated",
          revision: 2,
          key: "withdraw-back",
        }),
      ).toMatchObject({ kind: "refused", code: "revoked" });
      const after = await h.client.libraryRelease(installed.value.digest);
      if (after.kind !== "done" || !after.value.etag) throw Error();
      for (const item of after.value.value.items.filter((i) => ids.includes(i.id)))
        expect(item).toMatchObject({ state: "revoked_rights", content: null, sources: null });
      const exported = await h.client.libraryExport(installed.value.digest);
      if (exported.kind !== "done") throw Error();
      expect(exported.value.items.some((item) => ids.includes(item.id))).toBe(false);
      expect(
        await h.client.libraryApprove({
          digest: installed.value.digest,
          revision: after.value.value.revision,
          etag: after.value.etag,
          key: "withdraw-approve",
        }),
      ).toMatchObject({ kind: "refused", code: "library_revoked" });
    });
    it("refuses unproven approval and validates confirmed scopes", async () => {
      const h = await factory();
      await h.prepareLibrary();
      const list = await h.client.libraryReleases();
      if (list.kind !== "done") throw Error();
      const draft = list.value.items.find((item) => item.state === "draft");
      if (!draft) throw Error("missing unproven release");
      const detail = await h.client.libraryRelease(draft.digest);
      if (detail.kind !== "done" || !detail.value.etag) throw Error();
      expect(
        await h.client.libraryApprove({
          digest: draft.digest,
          revision: detail.value.value.revision,
          etag: detail.value.etag,
          key: "unproven-approval",
        }),
      ).toMatchObject({ kind: "refused", code: "not_verified" });
      const view = await h.client.projectLibrary(h.projectId);
      if (view.kind !== "done" || !view.value.etag) throw Error();
      const base = {
        projectId: h.projectId,
        revision: view.value.value.binding?.revision ?? 0,
        etag: view.value.etag,
      };
      const valid = { path: "src", stack_id: "typescript", versions: { typescript: "5.9.3" } };
      expect(
        await h.client.libraryConfirm({
          ...base,
          key: "bad-stack",
          scopes: [{ ...valid, stack_id: "missing-stack" }],
        }),
      ).toMatchObject({ kind: "refused", code: "unknown_stack", folder: "src" });
      expect(
        await h.client.libraryConfirm({
          ...base,
          key: "bad-version",
          scopes: [{ ...valid, versions: { typescript: "1.0" } }],
        }),
      ).toMatchObject({ kind: "refused", code: "unsupported_version", folder: "src" });
      expect(
        await h.client.libraryConfirm({ ...base, key: "duplicate", scopes: [valid, valid] }),
      ).toMatchObject({ kind: "refused", code: "invalid", folder: null });
      const saved = await h.client.libraryConfirm({ ...base, key: "good-binding", scopes: [valid] });
      expect(saved.kind).toBe("done");
      expect(await h.secondTab().libraryConfirm({ ...base, key: "good-binding", scopes: [valid] })).toEqual(
        saved,
      );
      expect(await h.client.libraryConfirm({ ...base, key: "good-binding", scopes: [] })).toEqual({
        kind: "refused",
        code: "idempotency_conflict",
      });
      expect(
        await h.secondTab().libraryConfirm({ ...base, key: "stale-binding", scopes: [valid] }),
      ).toMatchObject({ kind: "stale" });
    });
    it("imports installed content and replays the same key across clients", async () => {
      const h = await factory();
      const installed = await h.client.libraryInstalled();
      if (installed.kind !== "done") throw Error("installed library unavailable");
      const input = { digest: installed.value.digest, key: "library-import-contract" };
      const first = await h.client.libraryImport(input);
      expect(first.kind).toBe("done");
      expect(await h.secondTab().libraryImport(input)).toEqual(first);
      expect(await h.client.libraryImport({ ...input, key: "library-import-again" })).toEqual(first);
      expect(await h.client.libraryImport({ ...input, digest: "0".repeat(64) })).toEqual({
        kind: "refused",
        code: "idempotency_conflict",
      });
      const detail = await h.client.libraryRelease(input.digest);
      expect(detail.kind).toBe("done");
      if (detail.kind !== "done" || !detail.value.etag) throw Error("missing release");
      expect((await h.client.libraryExport(input.digest)).kind).toBe("done");
      expect(
        await h.client.libraryApprove({
          digest: input.digest,
          revision: detail.value.value.revision - 1,
          etag: detail.value.etag,
          key: "library-stale-contract",
        }),
      ).toEqual({ kind: "stale", currentRevision: detail.value.value.revision });
    });
  });
  describe("portable StudioClient contract", () => {
    it("lists only projects that can be read, without leaking foreign projects", async () => {
      const h = await factory();
      const projects = await h.client.listProjects();
      expect(projects.some((p) => p.projectId === h.projectId)).toBe(true);
      expect(projects.some((p) => p.projectId === h.foreignProjectId)).toBe(false);
      expect(new Set(projects.map((p) => p.projectId)).size).toBe(projects.length);
      for (const project of projects) {
        expect(project.name.trim()).not.toBe("");
        expect((await h.client.snapshot(project.projectId)).projectName).toBe(project.name);
      }
    });
    const body: NewRequest = { title: "A simulated request", workflow: "small-change", touchesUi: false };
    async function decision(h: ClientHarness): Promise<DecisionInput> {
      const s = await h.client.snapshot(h.projectId);
      const gate = pendingGates(s).find((g) => g.gate === "plan")!;
      return {
        projectId: h.projectId,
        idempotencyKey: "decision",
        requestId: gate.requestId,
        gateRunId: gate.gateRunId,
        gate: gate.gate,
        revision: gate.revision,
        etag: gate.etag,
        digest: gate.digest,
        decision: "approve",
      };
    }
    it("creates without etag and replays a response lost after commit", async () => {
      const h = await factory();
      const input = { ...body, projectId: h.projectId, idempotencyKey: "create" };
      const before = await h.client.snapshot(h.projectId);
      h.dropNextResponse();
      await expect(h.client.createRequest(input)).rejects.toThrow();
      const replay = await h.client.createRequest(input);
      expect(replay.kind).toBe("recorded");
      expect(await h.client.createRequest(input)).toEqual(replay);
      expect((await h.client.snapshot(h.projectId)).streamSeq).toBe(before.streamSeq + 1);
      expect((await h.client.createRequest({ ...input, title: "Changed" })).kind).toBe("conflict");
    });
    it("returns pending with a same-origin status URL and does not commit", async () => {
      const h = await factory();
      const before = await h.client.snapshot(h.projectId);
      h.holdPending();
      const result = await h.client.createRequest({
        ...body,
        projectId: h.projectId,
        idempotencyKey: "pending",
      });
      expect(result.kind).toBe("pending");
      if (result.kind === "pending")
        expect(new URL(result.statusUrl, "http://localhost").origin).toBe("http://localhost");
      expect(await h.client.snapshot(h.projectId)).toEqual(before);
      if (result.kind === "pending") {
        expect((await h.client.getCommandStatus(result.statusUrl)).kind).toBe("pending");
        const recorded = await h.client.getCommandStatus(result.statusUrl);
        expect(recorded.kind).toBe("recorded");
        expect(await h.client.getCommandStatus(result.statusUrl)).toEqual(recorded);
        expect((await h.client.snapshot(h.projectId)).streamSeq).toBe(before.streamSeq + 1);
      }
      await expect(h.client.getCommandStatus("https://example.invalid/status/1")).rejects.toThrow(
        "foreign_status_url",
      );
    });
    it("rejects stale and missing precondition without changes", async () => {
      const h = await factory();
      const input = await decision(h);
      const before = await h.client.snapshot(h.projectId);
      expect((await h.client.decide({ ...input, revision: input.revision - 1 })).kind).toBe("stale");
      expect((await h.client.decide({ ...input, etag: "" })).kind).toBe("precondition_required");
      expect(await h.client.snapshot(h.projectId)).toEqual(before);
    });
    it("serializes two tabs and preserves decision replay", async () => {
      const h = await factory();
      const other = h.secondTab();
      const input = await decision(h);
      const before = await h.client.snapshot(h.projectId);
      const [a, b] = await Promise.all([
        h.client.decide(input),
        other.decide({ ...input, idempotencyKey: "other" }),
      ]);
      expect([a.kind, b.kind].sort()).toEqual(["recorded", "stale"]);
      // Tab nào thắng cũng được: phát lại lệnh thắng thì ra đúng kết quả đã ghi.
      const [recorded, key] = a.kind === "recorded" ? [a, input.idempotencyKey] : [b, "other"];
      expect(await h.client.decide({ ...input, idempotencyKey: key })).toEqual(recorded);
      expect((await h.client.snapshot(h.projectId)).streamSeq).toBe(before.streamSeq + 1);
    });
    it("denies foreign and unknown projects with the same sanitized result", async () => {
      const h = await factory();
      const input = await decision(h);
      const foreign = await h.client.decide({ ...input, projectId: h.foreignProjectId });
      expect(foreign).toEqual({ kind: "blocked", reasons: ["project_unavailable"] });
      expect(await h.client.decide({ ...input, projectId: "unknown" })).toEqual(foreign);
      await expect(h.client.snapshot(h.foreignProjectId)).rejects.toThrow("project_unavailable");
    });
    it("locks writes on a stream gap until snapshot refresh", async () => {
      const h = await factory();
      const input = await decision(h);
      const s = await h.client.snapshot(h.projectId);
      const seen: number[] = [];
      const unsubscribe = h.client.subscribe(h.projectId, s.streamSeq, (next) => seen.push(next.streamSeq));
      await h.createStreamGap();
      expect(await h.client.decide(input)).toEqual({ kind: "blocked", reasons: ["stream_gap"] });
      await h.client.snapshot(h.projectId);
      expect((await h.client.decide(input)).kind).toBe("recorded");
      expect(seen).toEqual([...new Set(seen)].sort((a, b) => a - b));
      unsubscribe();
    });
  });
}
it("accepts only same-origin pending status URLs", () => {
  expect(sameOriginStatusUrl("/status/1", "http://localhost")).toBe("http://localhost/status/1");
  expect(() => sameOriginStatusUrl("https://example.invalid/status/1", "http://localhost")).toThrow(
    "foreign_status_url",
  );
});

export function repositoryClientContract(factory: () => ClientHarness | Promise<ClientHarness>) {
  describe("portable RepositoryClient contract", () => {
    async function command(h: ClientHarness, idempotencyKey = "repository-command") {
      const binding = (await h.client.listRepositories(h.projectId)).items[0];
      const view = await h.client.getRepositoryView(h.projectId, binding.repository_id);
      return {
        projectId: h.projectId,
        repositoryId: binding.repository_id,
        revision: binding.revision,
        etag: view.etag,
        idempotencyKey,
        action: "sync" as const,
      };
    }
    it("requires a current version before starting work", async () => {
      const h = await factory();
      const input = await command(h);
      const before = await h.client.listRepositoryOperations(h.projectId, input.repositoryId);
      expect((await h.client.repositoryCommand({ ...input, etag: "" })).kind).toBe("precondition_required");
      expect((await h.client.repositoryCommand({ ...input, revision: input.revision + 1 })).kind).toBe(
        "stale",
      );
      expect(await h.client.listRepositoryOperations(h.projectId, input.repositoryId)).toEqual(before);
    });
    it("serializes two writers and keeps replay attached to the original operation", async () => {
      const h = await factory();
      const input = await command(h);
      const [first, second] = await Promise.all([
        h.client.repositoryCommand(input),
        h.secondTab().repositoryCommand({ ...input, idempotencyKey: "other-tab" }),
      ]);
      expect([first.kind, second.kind].sort()).toEqual(["pending", "stale"]);
      const [won, key] = first.kind === "pending" ? [first, input.idempotencyKey] : [second, "other-tab"];
      const winner = { ...input, idempotencyKey: key };
      expect(await h.client.repositoryCommand(winner)).toEqual(won);
      expect((await h.client.repositoryCommand({ ...winner, revision: winner.revision + 1 })).kind).toBe(
        "conflict",
      );
      // Khóa thuộc về từng thao tác: đổi thao tác thì bị từ chối, không chạy thêm lần nào.
      expect(["conflict", "stale"]).toContain(
        (await h.client.repositoryCommand({ ...winner, action: "clone" })).kind,
      );
      expect(await h.client.listRepositoryOperations(h.projectId, input.repositoryId)).toHaveLength(1);
      if (won.kind === "pending")
        expect(sameOriginStatusUrl(won.statusUrl, "http://localhost")).toMatch(/^http:\/\/localhost\//);
    });
    it("recovers uncertain submission without a second side effect and leaves plans pinned", async () => {
      const h = await factory();
      const input = await command(h);
      const before = await h.client.snapshot(h.projectId);
      h.dropNextResponse();
      await expect(h.client.repositoryCommand(input)).rejects.toThrow();
      const retry = await h.secondTab().repositoryCommand(input);
      expect(retry.kind).toBe("pending");
      const operations = await h.client.listRepositoryOperations(h.projectId, input.repositoryId);
      expect(operations).toHaveLength(1);
      const operation = await h.client.getOperation(h.projectId, operations[0].data.operation_id);
      expect(operation.status).toBe("succeeded");
      expect(await h.secondTab().getOperation(h.projectId, operation.operation_id)).toEqual(operation);
      expect(await h.client.listRepositoryOperations(h.projectId, input.repositoryId)).toHaveLength(1);
      expect((await h.client.snapshot(h.projectId)).requests).toEqual(before.requests);
    });
    it("scopes every repository read and command to the project", async () => {
      const h = await factory();
      const input = await command(h);
      for (const projectId of [h.foreignProjectId, "unknown-project"]) {
        await expect(h.client.listRepositories(projectId)).rejects.toThrow("project_unavailable");
        await expect(h.client.getRepository(projectId, input.repositoryId)).rejects.toThrow(
          "project_unavailable",
        );
        await expect(h.client.getOperation(projectId, "unknown-operation")).rejects.toThrow(
          "project_unavailable",
        );
        expect(await h.client.repositoryCommand({ ...input, projectId })).toEqual({
          kind: "blocked",
          reasons: ["project_unavailable"],
        });
      }
    });
    it("denies unsafe URLs without reflecting input or recording a binding", async () => {
      const h = await factory();
      const before = await h.client.listRepositories(h.projectId);
      const rejected = `https://${["user", "credential"].join(":")}@github.com/example/notes`;
      const result = await h.client.registerRepository({
        projectId: h.projectId,
        idempotencyKey: "invalid-url",
        url: rejected,
        profileRef: "github-read",
      });
      expect(result.kind).toBe("blocked");
      expect(JSON.stringify(result).includes(rejected)).toBe(false);
      expect(await h.client.listRepositories(h.projectId)).toEqual(before);
    });
  });
}
