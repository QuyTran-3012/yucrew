import { scaffoldPlan } from "./scaffold";
import type { Acceptance, Plan, PlanTask } from "@/generated/contracts";
import type { RequestView, StudioSnapshot } from "../../studio-client";
import { registry } from "../../registry";
import { digest, requireSha } from "../state";
import { taskFiles } from "./diffs";
import { taskTitle } from "./request-details";
export function acceptance(revision: number, currentState?: RequestView["fixtureCurrentState"]): Acceptance {
  const base = {
    check_revision: revision,
    required: true,
    scope: "request",
    producer: "worker",
    manual: null,
    metric: null,
    test: null,
  } as const;
  if (currentState) {
    const criteria = [
      "Only the missing documentation files are written",
      "Equivalent existing documents are preserved and referenced",
      "Claims cite files and lines at the pinned base commit",
      "Existing implementation variants are documented without changing source code",
    ];
    const criterion = (index: number): Acceptance["criteria"][number] => ({
      ...base,
      id: `AC-${index + 1}`,
      text: criteria[index],
      expected: criteria[index],
      how_to_check: "test",
      evidence_source: "current-state",
      test: { suite: "unit", test_id: `current-state-${index + 1}` },
    });
    return { criteria: [criterion(0), criterion(1), criterion(2), criterion(3)] };
  }
  return {
    criteria: [
      {
        ...base,
        id: "AC-1",
        text: "Imported titles render as literal text",
        expected: "HTML remains text",
        how_to_check: "test",
        evidence_source: "note-rendering",
        test: { suite: "unit", test_id: "literal-title" },
      },
      {
        ...base,
        id: "AC-2",
        text: "Arrow keys keep the selected note visible",
        expected: "Focus follows selection",
        how_to_check: "test",
        evidence_source: "note-keyboard",
        test: { suite: "unit", test_id: "keyboard-selection" },
      },
      {
        ...base,
        id: "AC-3",
        text: "Long titles fit the compact viewport",
        expected: "No horizontal overflow",
        how_to_check: "metric",
        evidence_source: "layout-check",
        metric: {
          comparator: "==",
          threshold: 0,
          unit: "px",
          sample: "Long Vietnamese title",
          environment: "Simulated 1024 px viewport",
          measurement_scope: "note list",
        },
      },
      {
        ...base,
        id: "AC-4",
        text: "The note editor remains readable",
        expected: "Owner confirms stable editor layout",
        how_to_check: "manual",
        evidence_source: "simulated-owner-observation",
        manual: {
          authorized_actor: "owner",
          observation: "Simulated: title wraps and editor width stays stable",
          receipt_scope: "head",
        },
      },
    ],
  };
}
export function nextTaskKey(s: StudioSnapshot): string {
  return `TASK-${Math.max(411, ...s.tasks.map((t) => Number(t.data.key.slice(5)))) + 1}`;
}
export function makePlan(
  s: StudioSnapshot,
  request: RequestView,
  revision: number,
  feedback: string | null,
): Plan {
  if (request.workflow === "scaffold" || request.workflow === "scaffold-design")
    return scaffoldPlan(s, request, revision);
  const previous = request.plans.at(-1)?.data;
  const count = request.data.key === "REQ-071" ? (revision % 2 === 1 ? 2 : 3) : (previous?.tasks.length ?? 1);
  const firstKey = previous?.tasks[0].key ?? nextTaskKey(s);
  const makeTask = (key: string, title: string, index: number): PlanTask => ({
    key,
    title,
    goal: `${title}. ${feedback ? `Responding to review: ${feedback}` : "Preserve existing note behavior."}`,
    risk: index === 0 ? "med" : "low",
    depends_on: index === 1 ? [firstKey] : [],
    allowed_files: request.fixtureCurrentState?.write ?? [
      taskFiles(request, index)[0],
      ...taskFiles(request, index).slice(1),
      ...(request.data.key === "REQ-071" && revision === 1 && index === 0
        ? ["src/notes/note-editor.tsx"]
        : []),
    ],
    tests: request.fixtureCurrentState
      ? ["Verify citation paths, lines and base commit; preserve existing documents."]
      : ["npm test -- note-list", "npm run typecheck"],
    criteria:
      index === 0
        ? count === 1
          ? ["AC-1", "AC-2", "AC-3", "AC-4"]
          : ["AC-1", "AC-3", "AC-4"]
        : index === 1
          ? ["AC-2"]
          : ["AC-1", "AC-3"],
    skills: [
      {
        id: request.flags.touches_ui ? "react-accessibility" : "typescript-contracts",
        source: "plan",
        stage: registry.workflows[request.workflow].per_task[0],
        cli: "codex",
        sha256: digest(request.flags.touches_ui ? "react-accessibility-v1" : "typescript-contracts-v1"),
        reason: request.flags.touches_ui
          ? "Preserve keyboard navigation and escape imported text."
          : "Keep data transformations scoped, typed and covered by regression tests.",
      },
    ],
    touches_ui: request.flags.touches_ui,
    touches_backend: request.flags.touches_backend,
    ui: request.flags.touches_ui
      ? {
          routes: ["/notes"],
          states: ["ready", "loading", "empty", "error"],
          preview_files: ["src/notes/preview.tsx"],
          new_components: [],
        }
      : null,
  });
  const first = makeTask(firstKey, taskTitle(request, 0), 0);
  if (request.fixtureCurrentState) {
    first.title = request.title;
    first.goal = request.description ?? request.title;
    first.skills = [];
  }
  if (s.projectId === "fixture-sandbox" && request.flags.design === "full") {
    first.title = "Build order management and record the design decision";
    first.goal = "Implement the order page, API and storage, and record the price decision.";
    first.allowed_files = [...first.allowed_files, "app/**", "docs/architecture/orders.md"];
    first.design_refs = [
      "component-orders-page",
      "component-orders-api",
      "table-orders",
      "table-order-items",
      "endpoint-create-order",
      "endpoint-list-orders",
      "decision-price",
    ];
  }
  const tasks: Plan["tasks"] = [first];
  let keyNumber = Math.max(Number(firstKey.slice(5)), ...s.tasks.map((t) => Number(t.data.key.slice(5))));
  for (let i = 1; i < count; i++) {
    const key = previous?.tasks[i]?.key ?? `TASK-${++keyNumber}`;
    tasks.push(makeTask(key, taskTitle(request, i), i));
  }
  const contents = {
    version: revision,
    acceptance_digest: digest(
      request.workflow === "small-change"
        ? acceptance(revision, request.fixtureCurrentState)
        : (s.artifacts.findLast(
            (a) => a.data.request_id === request.data.request_id && a.content.kind === "acceptance",
          )?.content.value ?? acceptance(revision, request.fixtureCurrentState)),
    ),
    config_digest: digest("notes-config-v1"),
    base_sha: requireSha(request.baseSha),
    ...(s.artifacts.findLast(
      (a) => a.data.request_id === request.data.request_id && a.content.kind === "system_design",
    )
      ? {
          design_digest: s.artifacts.findLast(
            (a) => a.data.request_id === request.data.request_id && a.content.kind === "system_design",
          )!.data.sha256,
        }
      : {}),
    baseline_digest: request.flags.has_approved_baseline ? digest("approved-notes-baseline") : null,
    workflow: request.workflow,
    required_suites: ["unit", "layout-check"],
    missing_skills: [],
    suggested_type: null,
    tasks,
  };
  return { ...contents, digest: digest(contents) };
}
