import { fixtureLibraryReleases } from "./library-data";
import { expect, it } from "vitest";
import { agentDraftsFixture } from "./agent-drafts";
import { agentManagementFixture } from "./agent-management";

it("keeps drafts per instance, enforces revisions and replays keys", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = agentDraftsFixture(registry.agentRegistry);
  const stage = (await registry.agentRegistry()).value.stages.find((s) => s.editable)!;
  const create = { stageId: stage.id, changes: { prompts: { [stage.id]: "new prompt\n" } }, key: "one" };
  expect((await client.agentDrafts()).items).toHaveLength(0);
  const first = await client.createDraft(create);
  expect(first.kind).toBe("recorded");
  if (first.kind !== "recorded") throw Error();
  expect(await client.createDraft(create)).toEqual(first);
  expect(await client.createDraft({ ...create, key: "two" })).toEqual({
    kind: "conflict",
    code: "draft_exists",
  });
  const draft = await client.agentDraft(first.value.id);
  expect(draft.diff).toMatchObject({ prompts: { [stage.id]: { new: "new prompt\n" } } });
  expect(
    await client.editDraft({ id: draft.id, revision: 0, etag: draft.etag, changes: {}, key: "three" }),
  ).toEqual({ kind: "stale", currentRevision: 1 });
  const closed = await client.discardDraft({ id: draft.id, revision: 1, etag: draft.etag, key: "four" });
  expect(closed.kind).toBe("recorded");
  const after = await client.agentDraft(draft.id);
  expect(
    await client.editDraft({
      id: draft.id,
      revision: after.revision,
      etag: after.etag,
      changes: {},
      key: "five",
    }),
  ).toEqual({ kind: "conflict", code: "draft_closed" });
});

it("blocks role-wide drafts and clears checks on edit", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const stages = (await registry.agentRegistry()).value.stages.filter((s) => s.editable);
  const stage = stages.find((s) => stages.some((other) => other.id !== s.id && other.role === s.role))!;
  const other = stages.find((s) => s.id !== stage.id && s.role === stage.role)!;
  const client = agentDraftsFixture(registry.agentRegistry);
  const created = await client.createDraft({
    stageId: stage.id,
    changes: { model_tier: { [stage.role]: "cheap" } },
    key: "a",
  });
  if (created.kind !== "recorded") throw Error();
  expect(await client.createDraft({ stageId: other.id, changes: {}, key: "b" })).toEqual({
    kind: "conflict",
    code: "draft_exists",
  });
  const draft = await client.agentDraft(created.value.id);
  expect(
    await client.editDraft({
      id: draft.id,
      changes: { prompts: { [stage.id]: "changed\n" } },
      revision: draft.revision,
      etag: draft.etag,
      key: "c",
    }),
  ).toMatchObject({ kind: "recorded" });
  const edited = await client.agentDraft(draft.id);
  expect(edited.checkedDigest).toBeNull();
  expect(edited.checkResult).toBeNull();
  expect(edited.diff).toMatchObject({
    prompts: {
      [stage.id]: {
        old: stage.settings?.prompt,
        new: "changed\n",
        unified: expect.stringContaining("--- old"),
      },
    },
  });
  expect(
    await client.rebaseDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key: "d" }),
  ).toEqual({ kind: "stale", currentRevision: edited.revision });
  expect(
    await client.createDraft({
      stageId: other.id,
      changes: { prompts: { [other.id]: ["api", "key"].join("_") + "=" + "a".repeat(20) } },
      key: "e",
    }),
  ).toEqual({ kind: "refused", code: "prompt_secret" });
  expect(await client.createDraft({ stageId: other.id, changes: {}, key: "a" })).toEqual({
    kind: "conflict",
    code: "idempotency_conflict",
  });
  expect((await agentDraftsFixture(registry.agentRegistry).agentDrafts()).items).toEqual([]);
});

it("validates targets, etags and rebase and reports missing drafts", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = agentDraftsFixture(registry.agentRegistry);
  const stage = (await registry.agentRegistry()).value.stages.find((s) => s.editable)!;
  expect(
    await client.createDraft({ stageId: stage.id, changes: { prompts: { wrong: "text" } }, key: "bad" }),
  ).toEqual({ kind: "refused", code: "invalid_request" });
  expect(await client.createDraft({ stageId: "missing", changes: {}, key: "missing" })).toEqual({
    kind: "not_found",
  });
  const created = await client.createDraft({ stageId: stage.id, changes: {}, key: "new" });
  if (created.kind !== "recorded") throw Error();
  const draft = await client.agentDraft(created.value.id);
  expect(
    await client.rebaseDraft({ id: draft.id, revision: draft.revision, etag: '"old"', key: "old" }),
  ).toEqual({ kind: "stale", currentRevision: draft.revision });
  expect(
    await client.rebaseDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key: "rebase" }),
  ).toEqual({ kind: "recorded", value: { id: draft.id, revision: draft.revision + 1 } });
  await expect(client.agentDraft("missing")).rejects.toThrow("not_found");
});

it("checks a saved draft and invalidates evidence after editing", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = agentDraftsFixture(registry.agentRegistry);
  const stage = (await registry.agentRegistry()).value.stages.find((s) => s.editable)!;
  const created = await client.createDraft({
    stageId: stage.id,
    changes: { prompts: { [stage.id]: `${stage.settings!.prompt}\nAdditional instruction.` } },
    key: "create-check",
  });
  if (created.kind !== "recorded") throw Error();
  const draft = await client.agentDraft(created.value.id);
  expect(
    (await client.checkDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key: "check" }))
      .kind,
  ).toBe("recorded");
  const checked = await client.agentDraft(draft.id);
  expect(checked.checkResult).toMatchObject({ passed: true });
  expect(checked.state).toBe("checked");
  expect(checked.checkedDigest).toBeTruthy();
  await client.editDraft({
    id: checked.id,
    revision: checked.revision,
    etag: checked.etag,
    changes: { prompts: { [stage.id]: "short" } },
    key: "edit",
  });
  expect((await client.agentDraft(draft.id)).checkResult).toBeNull();
});

it("reports failed limits and no changes, and replays checks", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const stage = (await registry.agentRegistry()).value.stages.find((s) => s.editable)!;
  const client = agentDraftsFixture(registry.agentRegistry);
  const created = await client.createDraft({
    stageId: stage.id,
    changes: { token_limit: { [stage.id]: 500000 }, minutes: { [stage.id]: 181 } },
    key: "create",
  });
  if (created.kind !== "recorded") throw Error();
  let draft = await client.agentDraft(created.value.id);
  const command = { id: draft.id, revision: draft.revision, etag: draft.etag, key: "check" };
  const result = await client.checkDraft(command);
  expect(await client.checkDraft(command)).toEqual(result);
  expect(await client.checkDraft({ ...command, key: "stale" })).toEqual({
    kind: "stale",
    currentRevision: draft.revision + 1,
  });
  draft = await client.agentDraft(draft.id);
  expect(draft.state).toBe("open");
  expect(draft.checkResult).toMatchObject({
    passed: false,
    checks: expect.arrayContaining([
      { code: "token_limit", passed: false, value: 500000, limit: 400000 },
      { code: "minutes", passed: false, value: 181, limit: 180 },
    ]),
  });
  await client.editDraft({
    id: draft.id,
    revision: draft.revision,
    etag: draft.etag,
    changes: {},
    key: "edit",
  });
  draft = await client.agentDraft(draft.id);
  await client.checkDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key: "empty" });
  draft = await client.agentDraft(draft.id);
  expect(draft.checkResult).toMatchObject({
    checks: expect.arrayContaining([{ code: "has_changes", passed: false }]),
  });
});

it("activates a checked draft and rolls back its settings", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = { ...registry, ...agentDraftsFixture(registry.agentRegistry, registry.setRegistry) };
  const before = await client.agentRegistry();
  const stage = before.value.stages.find((s) => s.editable)!;
  const prompt = `${stage.settings!.prompt}\nExtra instruction.`;
  const created = await client.createDraft({
    stageId: stage.id,
    changes: { prompts: { [stage.id]: prompt } },
    key: "create-activation",
  });
  if (created.kind !== "recorded") throw Error();
  let draft = await client.agentDraft(created.value.id);
  await client.checkDraft({
    id: draft.id,
    revision: draft.revision,
    etag: draft.etag,
    key: "check-activation",
  });
  draft = await client.agentDraft(draft.id);
  const input = {
    id: draft.id,
    digest: draft.checkedDigest!,
    reason: "reviewed",
    revision: draft.revision,
    etag: draft.etag,
    pointerRevision: 0,
    confirmUnevaluated: true,
    share: null,
    key: "activate",
  };
  expect(await client.activateDraft({ ...input, digest: "wrong", key: "wrong-digest" })).toEqual({
    kind: "stale",
    currentRevision: draft.revision,
  });
  expect(await client.activateDraft({ ...input, pointerRevision: 9, key: "wrong-pointer" })).toEqual({
    kind: "stale",
    currentRevision: 0,
  });
  expect(await client.activateDraft({ ...input, confirmUnevaluated: false, key: "no-eval" })).toEqual({
    kind: "conflict",
    code: "evaluation_missing",
  });
  expect(await client.activateDraft(input)).toEqual({ kind: "recorded", value: { revision: 1 } });
  expect(await client.activateDraft(input)).toEqual({ kind: "recorded", value: { revision: 1 } });
  const after = await client.agentRegistry();
  expect(after.value.stages.find((s) => s.id === stage.id)).toMatchObject({
    versionNumber: 2,
    settings: { prompt },
  });
  expect(
    after.value.stages.filter((s) => s.editable && s.id !== stage.id).every((s) => s.versionNumber === 1),
  ).toBe(true);
  expect((await client.agentHistory()).value.items).toHaveLength(2);
  expect(
    await client.useInstalled({
      reason: "restore",
      pointerRevision: 1,
      etag: after.etag!,
      confirmUnevaluated: true,
      discardEdits: false,
      key: "installed",
    }),
  ).toEqual({ kind: "conflict", code: "edited_version_active" });
  expect(
    await client.rollbackAgents({
      version: "unknown",
      reason: "rollback",
      pointerRevision: 1,
      etag: after.etag!,
      key: "unknown",
    }),
  ).toEqual({ kind: "conflict", code: "version_never_active" });
  expect(
    await client.rollbackAgents({
      version: before.value.version,
      reason: "rollback",
      pointerRevision: 1,
      etag: after.etag!,
      key: "rollback",
    }),
  ).toEqual({ kind: "recorded", value: { revision: 2 } });
  expect((await client.agentRegistry()).value.stages.find((s) => s.id === stage.id)?.settings?.prompt).toBe(
    stage.settings!.prompt,
  );
});

it("rejects unchecked and outdated drafts, and restores installed settings", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = { ...registry, ...agentDraftsFixture(registry.agentRegistry, registry.setRegistry) };
  const before = await client.agentRegistry();
  const stages = before.value.stages.filter((s) => s.editable);
  const first = stages[0];
  const second = stages.find((s) => s.id !== first.id && s.role !== first.role)!;
  async function prepare(stage: typeof first, key: string) {
    const result = await client.createDraft({
      stageId: stage.id,
      changes: { prompts: { [stage.id]: `${stage.settings!.prompt}\nUpdated.` } },
      key,
    });
    if (result.kind !== "recorded") throw Error();
    return client.agentDraft(result.value.id);
  }
  let a = await prepare(first, "a");
  let b = await prepare(second, "b");
  const command = (d: typeof a, key: string) => ({
    id: d.id,
    digest: d.checkedDigest ?? "wrong",
    reason: "reviewed",
    revision: d.revision,
    etag: d.etag,
    pointerRevision: 0,
    confirmUnevaluated: true,
    share: null,
    key,
  });
  expect(await client.activateDraft(command(a, "unchecked"))).toEqual({
    kind: "stale",
    currentRevision: a.revision,
  });
  await client.checkDraft({ id: a.id, revision: a.revision, etag: a.etag, key: "check-a" });
  await client.checkDraft({ id: b.id, revision: b.revision, etag: b.etag, key: "check-b" });
  a = await client.agentDraft(a.id);
  b = await client.agentDraft(b.id);
  expect((await client.activateDraft(command(a, "activate-a"))).kind).toBe("recorded");
  expect((await client.agentDraft(b.id)).baseEffective).toBe(false);
  expect(await client.activateDraft({ ...command(b, "stale-base"), pointerRevision: 1 })).toEqual({
    kind: "conflict",
    code: "base_changed",
  });
  const current = await client.agentRegistry();
  expect(
    await client.useInstalled({
      reason: "restore",
      pointerRevision: 1,
      etag: current.etag!,
      confirmUnevaluated: true,
      discardEdits: true,
      key: "restore",
    }),
  ).toEqual({ kind: "recorded", value: { revision: 2 } });
  expect((await client.agentRegistry()).value.stages.find((s) => s.id === first.id)?.settings?.prompt).toBe(
    first.settings!.prompt,
  );
});

it("paginates history newest first in pages of fifty", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = { ...registry, ...agentDraftsFixture(registry.agentRegistry, registry.setRegistry) };
  for (let revision = 0; revision < 51; revision++) {
    const current = await client.agentRegistry();
    expect(
      (
        await client.useInstalled({
          reason: "restore",
          pointerRevision: revision,
          etag: current.etag!,
          confirmUnevaluated: true,
          discardEdits: true,
          key: `restore-${revision}`,
        })
      ).kind,
    ).toBe("recorded");
  }
  const page = await client.agentHistory();
  expect(page.value.items).toHaveLength(50);
  expect(page.value.items[0].revision).toBe(51);
  const next = await client.agentHistory(page.value.nextCursor!);
  expect(next.value.items.map((item) => item.revision)).toEqual([1, 0]);
  expect(next.value.nextCursor).toBeNull();
});

it("checks library releases and reports the library diff", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = agentDraftsFixture(registry.agentRegistry);
  const stage = (await registry.agentRegistry()).value.stages.find((s) => s.id === "plan")!;
  const change = (digest: string, cases: string[] = []) => ({
    library: { global: { library_digest: digest, cases_stacks: cases, stages: [] } },
  });
  const created = await client.createDraft({
    stageId: stage.id,
    changes: change(fixtureLibraryReleases[0].digest),
    key: "lib-create",
  });
  if (created.kind !== "recorded") throw Error();
  let draft = await client.agentDraft(created.value.id);
  expect(draft.diff).toMatchObject({
    library: { global: { old: null, new: { version: fixtureLibraryReleases[0].version } } },
  });
  for (const [digest, cases, error] of [
    [fixtureLibraryReleases[2].digest, [], "missing"],
    [fixtureLibraryReleases[4].digest, [], "library_revoked"],
    [fixtureLibraryReleases[5].digest, [], "library_revoked"],
    ["z".repeat(64), [], "missing"],
    [fixtureLibraryReleases[0].digest, ["unknown"], "unknown_stack"],
    [fixtureLibraryReleases[0].digest, ["typescript"], "cases_not_proven"],
  ] as const) {
    await client.editDraft({
      id: draft.id,
      revision: draft.revision,
      etag: draft.etag,
      changes: change(digest, [...cases]),
      key: `edit-${error}-${digest}`,
    });
    draft = await client.agentDraft(draft.id);
    await client.checkDraft({
      id: draft.id,
      revision: draft.revision,
      etag: draft.etag,
      key: `check-${error}-${digest}`,
    });
    draft = await client.agentDraft(draft.id);
    expect(draft.checkResult?.checks).toContainEqual({
      code: "library_available",
      passed: false,
      errorCode: error,
    });
  }
  await client.editDraft({
    id: draft.id,
    revision: draft.revision,
    etag: draft.etag,
    changes: {},
    key: "remove",
  });
  expect((await client.agentDraft(draft.id)).diff?.library).toBeUndefined();
});

it("rejects activation after withdrawal and rollback only for rights", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = { ...registry, ...agentDraftsFixture(registry.agentRegistry, registry.setRegistry) };
  const initial = await client.agentRegistry();
  const stage = initial.value.stages.find((s) => s.id === "plan")!;
  const { fixtureLibraryReleases } = await import("./agent-drafts");
  const release = fixtureLibraryReleases[0];
  const created = await client.createDraft({
    stageId: stage.id,
    changes: { library: { global: { library_digest: release.digest, cases_stacks: [], stages: [] } } },
    key: "make-lib",
  });
  if (created.kind !== "recorded") throw Error();
  let draft = await client.agentDraft(created.value.id);
  await client.checkDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key: "check-lib" });
  draft = await client.agentDraft(draft.id);
  expect(draft.checkedDigest).toBeTruthy();
  const input = {
    id: draft.id,
    revision: draft.revision,
    etag: draft.etag,
    digest: draft.checkedDigest!,
    pointerRevision: 0,
    reason: "reviewed",
    confirmUnevaluated: true,
    share: null,
    key: "activate-lib",
  };
  try {
    release.reason = "rights";
    expect(await client.activateDraft(input)).toEqual({ kind: "conflict", code: "library_revoked" });
    release.reason = "outdated";
    expect(await client.activateDraft({ ...input, key: "outdated" })).toEqual({
      kind: "conflict",
      code: "library_revoked",
    });
    release.reason = null;
    expect((await client.activateDraft({ ...input, key: "activate-ok" })).kind).toBe("recorded");
    const next = await client.createDraft({
      stageId: stage.id,
      changes: {
        library: {
          global: { library_digest: fixtureLibraryReleases[2].digest, cases_stacks: [], stages: [] },
        },
      },
      key: "next-library",
    });
    if (next.kind !== "recorded") throw Error();
    expect((await client.agentDraft(next.value.id)).diff).toMatchObject({
      library: {
        global: {
          old: { digest: release.digest, version: fixtureLibraryReleases[0].version },
          new: { version: fixtureLibraryReleases[2].version },
        },
      },
    });
    let current = await client.agentRegistry();
    await client.rollbackAgents({
      version: initial.value.version,
      reason: "rollback",
      pointerRevision: 1,
      etag: current.etag!,
      key: "back",
    });
    current = await client.agentRegistry();
    release.reason = "rights";
    const rollback = {
      version: draft.checkedDigest!,
      reason: "rollback",
      pointerRevision: 2,
      etag: current.etag!,
      key: "rights",
    };
    expect(await client.rollbackAgents(rollback)).toEqual({ kind: "conflict", code: "library_revoked" });
    release.reason = "outdated";
    expect((await client.rollbackAgents({ ...rollback, key: "old" })).kind).toBe("recorded");
  } finally {
    release.reason = null;
  }
});

it("takes a library change only on the plan stage and on its own, and shows every limit", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = agentDraftsFixture(registry.agentRegistry);
  const library = {
    global: {
      library_digest: fixtureLibraryReleases[0].digest,
      cases_stacks: [],
      stages: [{ stage_id: "plan", foundation_tokens: 1200, stack_tokens: 2500, total_tokens: 10000 }],
    },
  };
  const refused = { kind: "refused", code: "invalid_request" };
  expect(await client.createDraft({ stageId: "implement", changes: { library }, key: "1" })).toEqual(refused);
  expect(
    await client.createDraft({ stageId: "plan", changes: { library, minutes: { plan: 5 } }, key: "2" }),
  ).toEqual(refused);
  const created = await client.createDraft({ stageId: "plan", changes: { library }, key: "3" });
  if (created.kind !== "recorded") throw Error();
  const diff = (await client.agentDraft(created.value.id)).diff as {
    library: { global: { new: { stages: { stage_id: string; stack_tokens: number }[] } } };
  };
  const expected = (await registry.agentRegistry()).value.stages.filter(
    (s) =>
      (["planner", "tester", "developer", "reviewer"].includes(s.role) && s.kind === "llm") ||
      (s.kind === "deterministic" && s.readOnly.outputs.some((o) => o.name === "verify")),
  );
  expect(diff.library.global.new.stages.map((s) => [s.stage_id, s.stack_tokens])).toEqual(
    expected.map((s) => [s.id, s.id === "plan" ? 2500 : 3000]),
  );
});

it("rejects library limits above the ceiling and conflicts with another stage draft", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const client = agentDraftsFixture(registry.agentRegistry);
  const stages = (await registry.agentRegistry()).value.stages.filter((s) => s.editable);
  const first = stages.find((s) => s.id === "plan")!;
  const other = stages.find((stage) => stage.id !== first.id && stage.role !== first.role)!;
  const created = await client.createDraft({
    stageId: first.id,
    changes: {
      library: {
        global: {
          library_digest: fixtureLibraryReleases[0].digest,
          cases_stacks: [],
          stages: [{ stage_id: first.id, foundation_tokens: 1201, stack_tokens: 3000, total_tokens: 10000 }],
        },
      },
    },
    key: "limit-create",
  });
  if (created.kind !== "recorded") throw Error();
  expect(await client.createDraft({ stageId: other.id, changes: {}, key: "other" })).toEqual({
    kind: "conflict",
    code: "draft_exists",
  });
  let draft = await client.agentDraft(created.value.id);
  await client.checkDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key: "limit-check" });
  draft = await client.agentDraft(draft.id);
  expect(draft.checkResult?.checks).toContainEqual({
    code: "library_available",
    passed: false,
    errorCode: "invalid",
  });
});

it("checks the current release state after approval and withdrawal in the Library", async () => {
  const { createHarness } = await import("./test-harness");
  const h = createHarness();
  const list = await h.client.libraryReleases();
  if (list.kind !== "done") throw Error("list");
  const release = list.value.items.find((r) => r.state === "verified")!;
  const detail = await h.client.libraryRelease(release.digest);
  if (detail.kind !== "done" || !detail.value.etag) throw Error("detail");
  expect(
    (
      await h.client.libraryApprove({
        digest: release.digest,
        revision: release.revision,
        etag: detail.value.etag,
        key: "approve-release",
      })
    ).kind,
  ).toBe("done");
  const created = await h.client.createDraft({
    stageId: "plan",
    changes: { library: { global: { library_digest: release.digest, cases_stacks: [], stages: [] } } },
    key: "library-draft",
  });
  if (created.kind !== "recorded") throw Error("create");
  let draft = await h.client.agentDraft(created.value.id);
  await h.client.checkDraft({
    id: draft.id,
    revision: draft.revision,
    etag: draft.etag,
    key: "check-approved",
  });
  draft = await h.client.agentDraft(draft.id);
  expect(draft.checkResult?.checks).toContainEqual({ code: "library_available", passed: true });
  const source = detail.value.value.items[0].sources?.[0].digest;
  if (!source) throw Error("source");
  expect(
    (
      await h.client.libraryWithdraw({
        sourceDigest: source,
        reason: "rights",
        revision: null,
        key: "withdraw-source",
      })
    ).kind,
  ).toBe("done");
  await h.client.checkDraft({
    id: draft.id,
    revision: draft.revision,
    etag: draft.etag,
    key: "check-withdrawn",
  });
  draft = await h.client.agentDraft(draft.id);
  expect(draft.checkResult?.checks).toContainEqual({
    code: "library_available",
    passed: false,
    errorCode: "library_revoked",
  });
});

it("shows the activated library snapshot in policy, releases and history", async () => {
  const { createHarness } = await import("./test-harness");
  const client = createHarness().client;
  const before = await client.libraryPolicy();
  expect(before).toMatchObject({ kind: "done", value: { policy: null, version: null } });
  const list = await client.libraryReleases();
  if (list.kind !== "done") throw Error("list");
  const release = list.value.items.find(
    (r) => r.state === "approved" && !r.revokedRights && !r.revokedOutdated,
  )!;
  const created = await client.createDraft({
    stageId: "plan",
    changes: {
      library: {
        global: {
          library_digest: release.digest,
          cases_stacks: [],
          stages: [{ stage_id: "plan", foundation_tokens: 600, stack_tokens: 3000, total_tokens: 10000 }],
        },
      },
    },
    key: "create",
  });
  if (created.kind !== "recorded") throw Error("create");
  let draft = await client.agentDraft(created.value.id);
  await client.checkDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key: "check" });
  draft = await client.agentDraft(draft.id);
  if (!draft.checkedDigest) throw Error("check");
  const activated = await client.activateDraft({
    id: draft.id,
    revision: draft.revision,
    etag: draft.etag,
    digest: draft.checkedDigest,
    pointerRevision: 0,
    reason: "Reviewed",
    confirmUnevaluated: true,
    share: null,
    key: "activate",
  });
  expect(activated.kind).toBe("recorded");
  expect(await client.libraryPolicy()).toMatchObject({
    kind: "done",
    value: {
      version: release.version,
      policy: {
        library_digest: release.digest,
        stages: expect.arrayContaining([
          expect.objectContaining({ stage_id: "plan", foundation_tokens: 600 }),
        ]),
      },
    },
  });
  const after = await client.libraryReleases();
  if (after.kind !== "done") throw Error("list");
  expect(after.value.items.find((r) => r.digest === release.digest)?.active).toBe(true);
  expect((await client.agentHistory()).value.items[0]).toMatchObject({
    libraryVersion: release.version,
    libraryRevoked: false,
  });
});

it("rejects a case stack missing from the chosen release and unknown stage limits", async () => {
  const { createHarness } = await import("./test-harness");
  const client = createHarness().client;
  const list = await client.libraryReleases();
  if (list.kind !== "done") throw Error("list");
  const release = list.value.items[0];
  const created = await client.createDraft({
    stageId: "plan",
    changes: {
      library: { global: { library_digest: release.digest, cases_stacks: ["nextjs"], stages: [] } },
    },
    key: "create",
  });
  if (created.kind !== "recorded") throw Error("create");
  let draft = await client.agentDraft(created.value.id);
  await client.checkDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key: "check-stack" });
  draft = await client.agentDraft(draft.id);
  expect(draft.checkResult?.checks).toContainEqual({
    code: "library_available",
    passed: false,
    errorCode: "unknown_stack",
  });
  await client.editDraft({
    id: draft.id,
    revision: draft.revision,
    etag: draft.etag,
    key: "edit",
    changes: {
      library: {
        global: {
          library_digest: release.digest,
          cases_stacks: [],
          stages: [{ stage_id: "unknown", foundation_tokens: 1, stack_tokens: 1, total_tokens: 1 }],
        },
      },
    },
  });
  draft = await client.agentDraft(draft.id);
  await client.checkDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key: "check-stage" });
  draft = await client.agentDraft(draft.id);
  expect(draft.checkResult?.checks).toContainEqual({
    code: "library_available",
    passed: false,
    errorCode: "invalid",
  });
});
