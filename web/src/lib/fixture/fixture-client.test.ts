import { expect, it } from "vitest";
import { createHarness } from "./test-harness";
import { studioClientContract } from "../studio-client.contract.test";
studioClientContract(createHarness);
it("replays a created project across tabs and rejects a changed command", async () => {
  const h = createHarness();
  const project = await h.client.createProject({ name: " Demo " }, "new-project");
  expect(await h.secondTab().createProject({ name: " Demo " }, "new-project")).toEqual(project);
  expect(await h.secondTab().listProjects()).toContainEqual({ projectId: project.projectId, name: "Demo" });
  await expect(h.client.createProject({ name: "Other" }, "new-project")).rejects.toThrow(
    "idempotency_conflict",
  );
});
it("advances a preview by reads and returns its token once", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  const input = { projectId: h.projectId, requestId: gate.requestId, idempotencyKey: "preview" };
  const first = await h.client.openPreview(input);
  expect(first.kind).toBe("recorded");
  if (first.kind !== "recorded") throw new Error("expected_recorded");
  expect(first.value.token).not.toBeNull();
  expect((await h.client.currentPreview(h.projectId, gate.requestId)).status).toBe("requested");
  expect((await h.client.currentPreview(h.projectId, gate.requestId)).status).toBe("building");
  const ready = await h.client.currentPreview(h.projectId, gate.requestId);
  expect(ready.status).toBe("ready");
  expect((await h.secondTab().currentPreview(h.projectId, gate.requestId)).status).toBe("ready");
  const replay = await h.client.openPreview(input);
  expect(replay.kind === "recorded" && replay.value.token).toBeNull();
  const secondInput = { ...input, idempotencyKey: "another-open" };
  const existing = await h.client.openPreview(secondInput);
  expect(existing.kind === "recorded" && existing.value.token).toBeNull();
  expect(
    (
      await h.client.closePreview({
        ...input,
        idempotencyKey: "close",
        previewId: first.value.id,
        etag: ready.etag!,
      })
    ).kind,
  ).toBe("recorded");
  expect((await h.client.currentPreview(h.projectId, gate.requestId)).status).toBe("closed");
  const secondReplay = await h.secondTab().openPreview(secondInput);
  expect(secondReplay.kind === "recorded" && secondReplay.value.token).toBeNull();
  h.setOffline(true);
  expect(await h.client.openPreview({ ...input, idempotencyKey: "offline" })).toEqual({
    kind: "blocked",
    reasons: ["offline"],
  });
});
it("reports healthy fixture service", async () => {
  expect(await createHarness().client.serviceHealth()).toEqual({
    worker: "ok",
    servicePaused: false,
    lastSeenAt: null,
  });
});
it("persists first-run choices and close state in fixture mode", async () => {
  const h = createHarness();
  const initial = await h.client.firstRun();
  expect(initial.steps.map((step) => step.state)).toEqual([
    "current",
    "done",
    "waiting",
    "waiting",
    "waiting",
    "waiting",
  ]);
  const trial = await h.client.changeFirstRun({
    revision: initial.revision,
    etag: initial.etag,
    idempotencyKey: "first-run-fixture",
    mode: "trial",
    recoveryConfirmed: true,
  });
  expect(trial.mode).toBe("trial");
  expect(trial.recoveryReminder).toBe(false);
  expect(trial.steps[3]?.reason).toBe("trial_mode");
  expect(await h.secondTab().firstRun()).toEqual(trial);
  const closed = await h.secondTab().changeFirstRun({
    revision: trial.revision,
    etag: trial.etag,
    idempotencyKey: "first-run-fixture-close",
    closed: true,
  });
  expect(closed.closed).toBe(true);
});
it("provides run mode requirement codes with values derived from fixture settings", async () => {
  const { client } = createHarness();
  const initial = await client.settings();
  expect(initial.settingDetails?.execution?.requirements).toEqual([
    { code: "cli_not_ready", met: true },
    { code: "account_not_usable", met: true },
  ]);
  expect(initial.settingDetails?.github?.requirements).toEqual([
    { code: "repository_token_missing", met: false },
  ]);
  expect(initial.settingDetails?.bootstrap?.requirements).toEqual([
    { code: "bootstrap_requires_real_github", met: false },
    { code: "creation_token_missing", met: false },
  ]);
  expect(initial.settingDetails?.merge?.requirements).toEqual([
    { code: "merge_requires_real_github", met: false },
    { code: "restore_not_rehearsed", met: false },
  ]);
  const github = await client.setting("github");
  await client.changeSetting({
    key: "github",
    value: "real",
    revision: github.revision,
    etag: github.etag,
    idempotencyKey: "fixture-real-github",
  });
  const enabled = await client.settings();
  expect(enabled.settingDetails?.bootstrap?.requirements?.[0]).toEqual({
    code: "bootstrap_requires_real_github",
    met: true,
  });
  expect(enabled.settingDetails?.merge?.requirements?.[0]).toEqual({
    code: "merge_requires_real_github",
    met: true,
  });
});
it("resets corrupt, wrong-version and invalid-shape storage", async () => {
  for (const raw of ["{", JSON.stringify({ version: -1 }), JSON.stringify({ version: 1, projects: [] })]) {
    const h = createHarness();
    h.setRaw(raw);
    expect((await h.client.snapshot(h.projectId)).notice).toBe("reset");
  }
});
it("retains writes after reload and refuses offline and unlocked writes", async () => {
  const h = createHarness();
  await h.client.createRequest({
    projectId: h.projectId,
    idempotencyKey: "new",
    title: "A request",
    workflow: "small-change",
    touchesUi: false,
  });
  expect((await h.secondTab().snapshot(h.projectId)).requests.some((r) => r.title === "A request")).toBe(
    true,
  );
  h.setOffline(true);
  expect(
    await h.client.createRequest({
      projectId: h.projectId,
      idempotencyKey: "off",
      title: "Offline",
      workflow: "small-change",
      touchesUi: false,
    }),
  ).toEqual({ kind: "blocked", reasons: ["offline"] });
  const unlocked = createHarness({ locks: false });
  expect(
    (
      await unlocked.client.createRequest({
        projectId: unlocked.projectId,
        idempotencyKey: "no-lock",
        title: "No lock",
        workflow: "small-change",
        touchesUi: false,
      })
    ).kind,
  ).toBe("blocked");
});
it("does not publish a write that failed storage quota", async () => {
  const h = createHarness();
  const before = await h.client.snapshot(h.projectId);
  h.failStorage();
  await expect(
    h.client.createRequest({
      projectId: h.projectId,
      idempotencyKey: "quota",
      title: "Quota",
      workflow: "small-change",
      touchesUi: false,
    }),
  ).rejects.toThrow("storage_failed");
  expect(await h.client.snapshot(h.projectId)).toEqual(before);
});
it("keeps reset notices per project until that project records a write", async () => {
  const h = createHarness({ allProjects: true });
  h.setRaw("{");
  expect((await h.client.snapshot(h.projectId)).notice).toBe("reset");
  expect((await h.client.snapshot(h.projectId)).notice).toBe("reset");
  await h.client.createRequest({
    projectId: h.projectId,
    idempotencyKey: "reset-write",
    title: "Restore note selection",
    workflow: "small-change",
    touchesUi: false,
  });
  expect((await h.client.snapshot(h.projectId)).notice).toBeUndefined();
  expect((await h.client.snapshot(h.foreignProjectId)).notice).toBe("reset");
});
it("serializes close PR against approval, in either order", async () => {
  for (const closeFirst of [false, true]) {
    const h = createHarness();
    const s = await h.client.snapshot(h.projectId);
    const gate = s.gates.find((g) => g.gateRunId === "AP-PR-1")!;
    const base = {
      projectId: h.projectId,
      requestId: gate.requestId,
      gateRunId: gate.gateRunId,
      gate: "pr" as const,
      revision: gate.revision,
      etag: gate.etag,
      digest: gate.digest,
    };
    const close = () =>
      h.client.closePr({ ...base, idempotencyKey: "close" }, "The requested change is no longer needed");
    const decide = () => h.secondTab().decide({ ...base, idempotencyKey: "approve", decision: "approve" });
    const results = await Promise.all(closeFirst ? [close(), decide()] : [decide(), close()]);
    expect(results.map((r) => r.kind)).toEqual(["recorded", "stale"]);
    const next = await h.client.snapshot(h.projectId);
    expect(next.streamSeq).toBe(s.streamSeq + 1);
  }
});
it("never re-emits an older storage snapshot", async () => {
  const h = createHarness();
  const s = await h.client.snapshot(h.projectId);
  const seen: number[] = [];
  const stop = h.client.subscribe(h.projectId, s.streamSeq, (v) => seen.push(v.streamSeq));
  await h.createStreamGap();
  await h.emitOlderStorage();
  expect(seen).toEqual([s.streamSeq + 2]);
  stop();
});
it("provides compiled, blocked, and unknown-token context with project isolation", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const traces = await Promise.all(
    snapshot.stageRuns.map((run) => h.client.context(h.projectId, run.data.stage_run_id)),
  );
  const attempts = traces.flatMap((trace) => trace.attempts);
  expect(attempts.some((a) => a.status === "compiled" && a.estimatedTokens !== null)).toBe(true);
  expect(attempts.some((a) => a.status === "blocked" && a.blockedItems.length)).toBe(true);
  expect(attempts.some((a) => a.inputTokens === null)).toBe(true);
  await expect(h.client.context(h.foreignProjectId, snapshot.stageRuns[0].data.stage_run_id)).rejects.toThrow(
    "project_unavailable",
  );
  expect(h.client.outputUrl(h.projectId, "run", 1, "digest")).toContain("/attempts/1/outputs/digest");
  expect((await h.client.agents()).stages).toHaveLength(21);
});
it("offers a sample skill and downloadable sample output", async () => {
  const h = createHarness();
  const registry = await h.client.agents();
  expect(registry.stages.some((stage) => stage.skills.some((skill) => skill.available))).toBe(true);
  const snapshot = await h.client.snapshot(h.projectId);
  const traces = await Promise.all(
    snapshot.stageRuns.map((run) => h.client.context(h.projectId, run.data.stage_run_id)),
  );
  const output = traces.flatMap((trace) => trace.attempts).flatMap((attempt) => attempt.outputs)[0];
  expect(output).toBeDefined();
  expect(h.client.outputUrl(h.projectId, snapshot.stageRuns[0].data.stage_run_id, 1, output.sha256)).toMatch(
    /^data:text\/plain/,
  );
});

it("provides sealed, refused and waiting reports and scopes reads", async () => {
  const h = createHarness();
  const requests = (await h.client.snapshot(h.projectId)).requests;
  for (const [key, state] of [
    ["REQ-071", "sealed"],
    ["REQ-073", "refused"],
    ["REQ-079", "waiting"],
  ] as const) {
    const request = requests.find((r) => r.data.key === key)!;
    expect((await h.client.testReport(h.projectId, request.data.request_id)).state).toBe(state);
  }
  await expect(h.client.testReport(h.foreignProjectId, requests[0].data.request_id)).rejects.toThrow();
  await expect(h.client.testReport(h.projectId, "missing")).rejects.toThrow();
});
it("provides routes and role choices consistent with sample accounts", async () => {
  const h = createHarness();
  const runtime = await h.client.runtime();
  const accounts = await h.client.accounts();
  expect(runtime.roles).toHaveLength(6);
  for (const role of runtime.roles) {
    expect(role.choices.length).toBeGreaterThan(0);
    for (const choice of role.choices) {
      const account = accounts.clis
        .find((group) => group.cli === choice.cli)
        ?.accounts.find((a) => a.id === choice.account?.id);
      expect(account?.label).toBe(choice.account?.label);
      expect(
        account?.models.some((model) => model.model === choice.model && model.status === "available"),
      ).toBe(true);
    }
  }
});
it("resets stored state with the old gate runtime shape", async () => {
  const { projects, DATASET_VERSION } = await import("./dataset");
  const { repositorySeed } = await import("./repository-seed");
  const stored = structuredClone(projects);
  const gate = stored.flatMap((project) => project.gates).find((item) => item.runtime)!;
  Object.assign(gate, { runtime: { default: "claude", fallback: null, available: true, reason: null } });
  const h = createHarness();
  h.setRaw(JSON.stringify({ version: DATASET_VERSION, projects: stored, repositories: repositorySeed() }));
  expect((await h.client.snapshot(h.projectId)).notice).toBe("reset");
});

it("exposes library trace per attempt and verify evidence", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const traces = await Promise.all(
    snapshot.stageRuns.map((run) => h.client.context(h.projectId, run.data.stage_run_id)),
  );
  const attempts = traces.flatMap((trace) => trace.attempts);
  expect(attempts.some((a) => a.library.length && a.libraryOmitted.length)).toBe(true);
  expect(attempts.some((a) => a.library.some((item) => item.revokedRights))).toBe(true);
  expect(attempts.some((a) => !a.library.length && !a.libraryOmitted.length)).toBe(true);
  const verify = snapshot.artifacts.find(
    (a) => a.content.kind === "verify" && a.content.value.library?.length,
  );
  expect(verify?.content.kind).toBe("verify");
  if (verify?.content.kind !== "verify") throw Error();
  expect(verify.content.value.library?.map((c) => c.state)).toEqual([
    "passed",
    "failed",
    "sample_only",
    "tool_missing",
  ]);
  expect(verify.content.value.library_omitted?.length).toBeGreaterThan(0);
});

it("applies the Library owner and unavailable switches through StudioClient", async () => {
  const readonly = createHarness({ libraryOwner: false });
  expect(await readonly.client.libraryInstalled()).toEqual({ kind: "not_found" });
  const unavailable = createHarness({ libraryUnavailable: true });
  expect(await unavailable.client.libraryPolicy()).toEqual({
    kind: "unavailable",
    code: "library_unavailable",
  });
});

it("keeps confirmation evidence for real execution in demo data", async () => {
  const { client } = createHarness();
  const current = await client.setting("execution");
  const input = {
    key: "execution" as const,
    value: "claude",
    revision: current.revision,
    etag: current.etag,
  };
  expect((await client.changeSetting({ ...input, idempotencyKey: "unconfirmed" })).kind).toBe("conflict");
  expect(
    (await client.changeSetting({ ...input, idempotencyKey: "confirmed", realExecutionConfirmed: true }))
      .kind,
  ).toBe("recorded");
  const saved = await client.setting("execution");
  expect(saved.changes?.[0]?.who).toBeTruthy();
  expect(saved.changes?.[0]?.when).toBeTruthy();
});
