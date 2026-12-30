import { createRef } from "react";
import { AttemptDetail } from "./attempt-detail";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createFixtureClient } from "@/lib/fixture/fixture-client";
import type { ControlResult } from "@/lib/studio-client";
import { stageLabel, stageWithOutput } from "@/lib/registry";
import { RunDetail } from "./run-detail";

function fixture() {
  const values = new Map<string, string>();
  let serial = 0;
  return createFixtureClient({
    storage: {
      getItem: (key) => values.get(key) ?? null,
      setItem: (key, value) => {
        values.set(key, value);
      },
    },
    locks: { request: async (_name, callback) => callback() },
    clock: () => new Date().toISOString(),
    id: () => `test-${++serial}`,
    online: () => true,
    onStorage: () => () => {},
  });
}
function show(client: ReturnType<typeof fixture>, key: string) {
  return render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <RunDetail requestKey={key} />
      </StudioProvider>
    </LocaleProvider>,
  );
}
afterEach(() => {
  cleanup();
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});
it.each([
  [
    "en",
    "This project has no test suite YuCrew can run (pytest, node:test or Vitest). Add one, then retry.",
    false,
  ],
  [
    "vi",
    "Project này chưa có bộ kiểm thử YuCrew có thể chạy (pytest, node:test hoặc Vitest). Hãy thêm một bộ, rồi thử lại.",
    false,
  ],
  [
    "en",
    "This project has no test suite YuCrew can run (pytest, node:test or Vitest). Add one, then retry.",
    true,
  ],
  [
    "vi",
    "Project này chưa có bộ kiểm thử YuCrew có thể chạy (pytest, node:test hoặc Vitest). Hãy thêm một bộ, rồi thử lại.",
    true,
  ],
] as const)(
  "explains the missing test suite on the run in %s (manager: %s)",
  async (locale, text, manager) => {
    localStorage.setItem("aegisflow.locale", locale);
    const client = fixture();
    const snapshot = await client.snapshot("fixture-workspace");
    const attempt = snapshot.attempts[0];
    attempt.data.error_kind = "environment_missing";
    if (manager) {
      const run = snapshot.stageRuns.find((item) => item.data.stage_run_id === attempt.data.stage_run_id)!;
      const request = snapshot.requests.find((item) => item.data.request_id === run.data.request_id)!;
      request.data.status = "blocked";
      request.blockedReason = "manager_fixing";
    }
    snapshot.events.push({
      project_id: snapshot.projectId,
      schema_version: "1",
      stream_seq: snapshot.streamSeq + 1,
      type: "stage.failed",
      payload: { attemptId: attempt.data.attempt_id, detail: "no_test_suite" },
    });
    render(
      <LocaleProvider>
        <StudioProvider client={client}>
          <AttemptDetail
            attempt={attempt}
            stage={
              snapshot.stageRuns.find((run) => run.data.stage_run_id === attempt.data.stage_run_id)!.data
                .stage_id
            }
            snapshot={snapshot}
            headingRef={createRef()}
            title="Attempt"
          />
        </StudioProvider>
      </LocaleProvider>,
    );
    expect(screen.getByText(text)).toBeVisible();
    expect(screen.queryByText("no_test_suite")).not.toBeInTheDocument();
  },
);

it("explains the current blocked attempt even when its event is outside the snapshot", async () => {
  const client = fixture();
  const snapshot = await client.snapshot("fixture-workspace");
  const attempt = snapshot.attempts[0];
  const run = snapshot.stageRuns.find((item) => item.data.stage_run_id === attempt.data.stage_run_id)!;
  const request = snapshot.requests.find((item) => item.data.request_id === run.data.request_id)!;
  attempt.data.error_kind = "environment_missing";
  run.data.status = "failed";
  request.data.status = "blocked";
  request.blockedReason = "no_test_suite";
  request.currentStageId = run.data.stage_id as typeof request.currentStageId;
  snapshot.events = [];
  snapshot.attempts = [attempt];
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <AttemptDetail
          attempt={attempt}
          stage={run.data.stage_id}
          snapshot={snapshot}
          headingRef={createRef()}
          title="Attempt"
        />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    screen.getByText(
      "This project has no test suite YuCrew can run (pytest, node:test or Vitest). Add one, then retry.",
    ),
  ).toBeVisible();
});
it("renders every resolved step in order for each workflow", async () => {
  const client = fixture();
  const snapshot = await client.snapshot("fixture-workspace");
  for (const key of ["REQ-071", "REQ-072", "REQ-074", "REQ-077", "REQ-078"]) {
    const request = snapshot.requests.find((v) => v.data.key === key)!;
    const view = show(client, key);
    await screen.findByRole("heading", { name: new RegExp(key) });
    const list = screen.getByRole("list", { name: "Timeline" });
    const text = list.textContent ?? "";
    let position = -1;
    for (const step of request.steps) {
      const next = text.indexOf(stageLabel(step.stageId, "en"), position + 1);
      expect(next).toBeGreaterThan(position);
      position = next;
    }
    view.unmount();
  }
});
it("separates task and request verify, and marks the worker without a model", async () => {
  const client = fixture();
  show(client, "REQ-072");
  await screen.findByRole("heading", { name: /REQ-072/ });
  for (const header of screen.getAllByRole("button", { name: /^TASK-/, expanded: false }))
    fireEvent.click(header);
  const buttons = screen.getAllByRole("button", { name: /Verify ·/ });
  expect(buttons.some((v) => v.getAttribute("aria-label")?.includes("TASK-"))).toBe(true);
  expect(buttons.some((v) => v.getAttribute("aria-label")?.includes("Request"))).toBe(true);
  fireEvent.click(buttons[0]);
  const details = screen.getByRole("complementary");
  expect(within(details).getByText("Worker")).toBeInTheDocument();
  expect(within(details).queryByText(/Model:/)).not.toBeInTheDocument();
});
it("supports browser back when selecting attempts", async () => {
  const client = fixture();
  show(client, "REQ-071");
  await screen.findByRole("heading", { name: /REQ-071/ });
  const first = screen.getByRole("button", { name: /Plan · Request · Attempt 1/ });
  const second = screen.getByRole("button", { name: /Plan · Request · Attempt 2/ });
  fireEvent.click(first);
  fireEvent.click(second);
  expect(second).toHaveAttribute("aria-pressed", "true");
  window.history.back();
  await waitFor(() => expect(first).toHaveAttribute("aria-pressed", "true"));
});
it("uses Vietnamese in the trace", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const client = fixture();
  show(client, "REQ-071");
  expect(await screen.findByRole("heading", { name: "Dòng thời gian" })).toBeInTheDocument();
  expect(screen.getByText("Dùng lại bản chuẩn đã duyệt.")).toBeInTheDocument();
});

function switchedTrace(locale: "en" | "vi") {
  localStorage.setItem("aegisflow.locale", locale);
  const client = fixture();
  const snapshotPromise = client.snapshot("fixture-workspace");
  return snapshotPromise.then((source) => {
    const snapshot = structuredClone(source);
    const request = snapshot.requests.find((item) => item.data.key === "REQ-071")!;
    const run = snapshot.stageRuns.find((item) => item.data.request_id === request.data.request_id)!;
    const attempts = snapshot.attempts.filter((item) => item.data.stage_run_id === run.data.stage_run_id);
    const first = attempts[0];
    first.data.cli = "claude";
    first.data.error_kind = "quota";
    const second = structuredClone(first);
    second.data.attempt_id = `${first.data.attempt_id}-codex`;
    second.data.generation = first.data.generation + 1;
    second.data.cli = "codex";
    second.data.error_kind = null;
    second.startedAt = new Date(Date.parse(first.startedAt) + 1000).toISOString();
    second.endedAt = second.startedAt;
    snapshot.attempts = snapshot.attempts.filter((item) => item !== first);
    snapshot.attempts.push(first, second);
    client.snapshot = async () => structuredClone(snapshot);
    return { client, first, second };
  });
}

it.each([
  [
    "en",
    "Switched from claude to codex because claude ran out of quota.",
    "Out of quota. The next attempt used codex.",
  ],
  [
    "vi",
    "Đã chuyển từ claude sang codex vì claude đã hết hạn mức.",
    "Đã hết hạn mức. Lượt thử tiếp theo dùng codex.",
  ],
] as const)("explains a CLI switch in %s", async (locale, secondText, firstText) => {
  const { client } = await switchedTrace(locale);
  show(client, "REQ-071");
  await screen.findByRole("heading", { name: /REQ-071/ });
  const first = screen.getAllByRole("button", { name: /claude/ })[0];
  const second = screen.getAllByRole("button", { name: /codex/ })[0];
  fireEvent.click(second);
  expect(await screen.findByText(secondText)).toBeInTheDocument();
  fireEvent.click(first);
  expect(await screen.findByText(firstText)).toBeInTheDocument();
});

it.each([
  ["en", "already_switched", "The CLI switch was refused because this stage already switched CLI."],
  ["vi", "not_enabled", "Không chuyển CLI vì CLI dự phòng chưa được bật."],
  ["en", "future_reason", "The CLI switch was refused."],
  ["vi", "future_reason", "Không chuyển CLI."],
] as const)("explains a refused CLI switch in %s", async (locale, code, message) => {
  const { client, first } = await switchedTrace(locale);
  first.switchRefused = code;
  show(client, "REQ-071");
  await screen.findByRole("heading", { name: /REQ-071/ });
  fireEvent.click(screen.getAllByRole("button", { name: /claude/ })[0]);
  expect(await screen.findByText(message)).toBeInTheDocument();
});
it("advances the approved small change until the PR gate and keeps focus", async () => {
  const client = fixture();
  const snapshot = await client.snapshot("fixture-workspace");
  const request = snapshot.requests.find((v) => v.data.key === "REQ-071")!;
  const gate = snapshot.gates.find((g) => g.requestId === request.data.request_id && g.state === "pending")!;
  const decision = await client.decide({
    projectId: snapshot.projectId,
    requestId: request.data.request_id,
    gateRunId: gate.gateRunId,
    gate: gate.gate,
    revision: gate.revision,
    etag: gate.etag,
    digest: gate.digest,
    decision: "approve",
    idempotencyKey: "approve-plan",
  });
  expect(decision.kind).toBe("recorded");
  show(client, "REQ-071");
  const button = await screen.findByRole("button", { name: "Simulate next step" });
  for (let i = 0; i < 30; i++) {
    const s = await client.snapshot("fixture-workspace");
    if (
      s.gates.some((g) => g.requestId === request.data.request_id && g.state === "pending" && g.gate === "pr")
    )
      break;
    const before = s.streamSeq;
    button.focus();
    fireEvent.click(button);
    await waitFor(async () =>
      expect((await client.snapshot("fixture-workspace")).streamSeq).toBeGreaterThan(before),
    );
    await waitFor(() => expect(button).toHaveTextContent("Simulate next step"));
    expect(button).toHaveFocus();
  }
  const final = await client.snapshot("fixture-workspace");
  expect(
    final.gates.some(
      (g) => g.requestId === request.data.request_id && g.gate === "pr" && g.state === "pending",
    ),
  ).toBe(true);
  await waitFor(() => expect(button).toHaveAttribute("aria-disabled", "true"));
  expect(button).toHaveFocus();
});
it.each<[ControlResult, string]>([
  [{ kind: "pending", statusUrl: "/commands/1" } as const, "Step pending."],
  [{ kind: "conflict", code: "conflict" } as const, "The command conflicts with an earlier command."],
  [{ kind: "stale", currentRevision: 2 } as const, "The request changed. Review the latest version."],
  [{ kind: "precondition_required", reloadUrl: "/runs" } as const, "The request needs to be reloaded."],
  [{ kind: "blocked", reasons: ["budget_exhausted"] }, "Budget exhausted"],
])("explains command result %s", async (result, message) => {
  const client = fixture();
  client.simulation = { reset: async () => {}, advance: async () => result };
  show(client, "REQ-072");
  fireEvent.click(await screen.findByRole("button", { name: "Simulate next step" }));
  expect(await screen.findByText(message, { exact: false })).toBeInTheDocument();
});
it("checks a pending command through the client", async () => {
  const client = fixture();
  let followed = false;
  client.simulation = {
    reset: async () => {},
    advance: async () => ({ kind: "pending", statusUrl: "/commands/1" }),
  };
  client.getCommandStatus = async () => {
    followed = true;
    return { kind: "blocked", reasons: ["budget_exhausted"] };
  };
  show(client, "REQ-072");
  fireEvent.click(await screen.findByRole("button", { name: "Simulate next step" }));
  fireEvent.click(await screen.findByRole("button", { name: "Check status" }));
  expect(await screen.findByText(/Budget exhausted/)).toBeInTheDocument();
  expect(followed).toBe(true);
});
it("retries an unknown result with the same key", async () => {
  const client = fixture();
  const keys: string[] = [];
  client.simulation = {
    reset: async () => {},
    advance: async (input) => {
      keys.push(input.idempotencyKey);
      if (keys.length === 1) throw new Error("lost");
      return { kind: "blocked", reasons: ["budget_exhausted"] };
    },
  };
  show(client, "REQ-072");
  const button = await screen.findByRole("button", { name: "Simulate next step" });
  fireEvent.click(button);
  expect(await screen.findByText(/Result unknown/)).toBeInTheDocument();
  fireEvent.click(button);
  await screen.findByText(/Budget exhausted/);
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBe(keys[1]);
});
it("shows known partial request usage without calling it complete", async () => {
  const client = fixture();
  client.budget = async () => ({ funds: [], time: null });
  show(client, "REQ-079");
  await screen.findByRole("heading", { name: /REQ-079/ });
  expect(
    within(screen.getByRole("heading", { name: "Budget · Request" }).parentElement!).getByText(/^At least /),
  ).toBeInTheDocument();
});
it("renders all workflow variants from the client, with and without UI when supported", async () => {
  const client = fixture();
  const source = await import("@/lib/registry");
  for (const name of Object.keys(source.registry.workflows).filter(source.isRequestable)) {
    for (const touchesUi of [false, true]) {
      if (name === "ui-feature" && !touchesUi) continue;
      const created = await client.createRequest({
        projectId: "fixture-workspace",
        idempotencyKey: `new-${name}-${touchesUi}`,
        title: `Example ${name}`,
        workflow: name,
        touchesUi,
      });
      expect(created.kind).toBe("recorded");
      if (created.kind !== "recorded") throw new Error("request was not created");
      const snapshot = await client.snapshot("fixture-workspace");
      const request = snapshot.requests.find((item) => item.data.key === created.value.key)!;
      const view = show(client, request.data.key);
      await screen.findByRole("heading", { name: new RegExp(request.data.key) });
      const text = screen.getByRole("list", { name: "Timeline" }).textContent ?? "";
      let position = -1;
      for (const step of request.steps) {
        const next = text.indexOf(source.stageLabel(step.stageId, "en"), position + 1);
        expect(next).toBeGreaterThan(position);
        position = next;
      }
      view.unmount();
    }
  }
});
it.each([
  ["missing", null, "No data"],
  ["partial", [{ provider: "test", input_total: 100, output_total: null }], "At least"],
  ["complete", [{ provider: "test", input_total: 100, output_total: 20 }], "120"],
  ["zero", [{ provider: "test", input_total: 0, output_total: 0 }], "0"],
  [
    "duplicates",
    [
      { provider: "test", provider_call_id: "same", input_total: 100, output_total: 20 },
      { provider: "test", provider_call_id: "same", input_total: 100, output_total: 20 },
    ],
    "120",
  ],
])("shows %s usage in the request budget", async (_label, usage, expected) => {
  const client = fixture();
  client.budget = async () => ({ funds: [], time: null });
  const snapshot = await client.snapshot("fixture-workspace");
  const request = snapshot.requests.find((r) => r.data.key === "REQ-071")!;
  const runs = snapshot.stageRuns.filter(
    (r) => r.data.request_id === request.data.request_id && r.data.stage_id === stageWithOutput("plan"),
  );
  const attempts = snapshot.attempts.filter((a) =>
    runs.some((r) => r.data.stage_run_id === a.data.stage_run_id),
  );
  attempts.forEach((attempt, index) => {
    attempt.usage = index === 0 ? usage : [];
  });
  snapshot.attempts = snapshot.attempts.filter((a) => !attempts.includes(a) || a === attempts[0]);
  client.snapshot = async () => structuredClone(snapshot);
  show(client, "REQ-071");
  const heading = await screen.findByRole("heading", { name: "Budget · Request" });
  expect(heading.parentElement).toHaveTextContent(expected);
});

it("shows the saved route and skipped account on an attempt", async () => {
  const client = fixture();
  const snapshot = await client.snapshot("fixture-workspace");
  const request = snapshot.requests.find((item) => item.data.key === "REQ-071")!;
  const run = snapshot.stageRuns.find(
    (item) =>
      item.data.request_id === request.data.request_id && item.data.stage_id === stageWithOutput("plan"),
  )!;
  const first = snapshot.attempts.find((item) => item.data.stage_run_id === run.data.stage_run_id)!;
  client.snapshot = async () => structuredClone(snapshot);
  Object.assign(first, {
    accountLabel: "Work account",
    route: {
      reason: "earlier_unavailable",
      skipped: [{ cli: "claude", accountLabel: "Old account", code: "quota" }],
    },
  });
  show(client, "REQ-071");
  await screen.findByRole("heading", { name: /REQ-071/ });
  fireEvent.click(screen.getByRole("button", { name: /Plan · Request · Attempt 1/ }));
  expect(screen.getByRole("complementary")).toHaveTextContent("Account: Work account");
  expect(screen.getByText(/Earlier choice unavailable/)).toBeVisible();
  expect(screen.getByText(/Old account: Out of quota/)).toBeVisible();
});

it.each([
  ["en", "Reused, no model call"],
  ["vi", "Dùng lại, không gọi model"],
])("marks a reused attempt from its success event in %s", async (locale, text) => {
  localStorage.setItem("aegisflow.locale", locale);
  const client = fixture();
  const snapshot = await client.snapshot("fixture-workspace");
  const attempt = snapshot.attempts[0];
  snapshot.events.push({
    project_id: snapshot.projectId,
    schema_version: "1",
    stream_seq: snapshot.streamSeq + 1,
    type: "stage.succeeded",
    payload: { attemptId: attempt.data.attempt_id, reused: true, reusedAttemptId: "previous" },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <AttemptDetail
          attempt={attempt}
          stage={
            snapshot.stageRuns.find((run) => run.data.stage_run_id === attempt.data.stage_run_id)!.data
              .stage_id
          }
          snapshot={snapshot}
          headingRef={createRef()}
          title="Attempt"
        />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(screen.getByText(text)).toBeInTheDocument();
  expect(screen.queryByText("previous")).not.toBeInTheDocument();
});

it.each([
  ["en", "package_undeclared", "Remove the package"],
  ["vi", "package_undeclared", "Gỡ gói"],
  ["en", "manifest_invalid", "cannot be read"],
  ["vi", "manifest_invalid", "không đọc được"],
  ["en", "manifest_limit", "limit"],
  ["vi", "manifest_limit", "giới hạn"],
  ["en", "package_known", "already known"],
  ["vi", "package_known", "đã biết"],
  ["en", "package_existing", "already in the project"],
  ["vi", "package_existing", "đã có trong project"],
  ["en", "package_duplicate", "listed more than once"],
  ["vi", "package_duplicate", "liệt kê nhiều lần"],
] as const)("shows package error %s %s", async (locale, code, message) => {
  localStorage.setItem("aegisflow.locale", locale);
  const client = fixture();
  const snapshot = await client.snapshot("fixture-workspace");
  const attempt = snapshot.attempts[0];
  attempt.data.error_kind = "artifact_invalid";
  snapshot.events.push({
    project_id: snapshot.projectId,
    schema_version: "1",
    stream_seq: snapshot.streamSeq + 1,
    type: "stage.failed",
    payload: { attemptId: attempt.data.attempt_id, cause: { code, items: ["local in package.json"] } },
  });
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <AttemptDetail
          attempt={attempt}
          stage={
            snapshot.stageRuns.find((run) => run.data.stage_run_id === attempt.data.stage_run_id)!.data
              .stage_id
          }
          snapshot={snapshot}
          headingRef={createRef()}
          title="Attempt"
        />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(screen.getByText((text) => text.includes(message))).toBeVisible();
  expect(screen.getByText("local in package.json")).toBeVisible();
});

it.each([
  ["en", "The Manager split TASK-3 into 2 tasks in version 3."],
  ["vi", "Manager đã chia TASK-3 thành 2 task trong bản 3."],
] as const)("shows split activity in %s", async (locale, text) => {
  localStorage.setItem("aegisflow.locale", locale);
  const client = fixture();
  const snapshot = await client.snapshot("fixture-workspace");
  const request = snapshot.requests.find((item) => item.data.key === "REQ-071")!;
  snapshot.events.push({
    project_id: snapshot.projectId,
    schema_version: "1",
    stream_seq: snapshot.streamSeq + 1,
    type: "manager.task_split",
    payload: {
      requestId: request.data.request_id,
      taskKey: "TASK-3",
      pieceCount: 2,
      planVersion: 3,
      reason: "split",
    },
  });
  vi.spyOn(client, "snapshot").mockResolvedValue(snapshot);
  show(client, "REQ-071");
  expect(await screen.findByText(text)).toBeVisible();
});
