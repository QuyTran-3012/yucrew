import type { Acceptance, DesignStack, Plan, PlanTask, SystemDesign } from "@/generated/contracts";
import type { RequestView, StudioSnapshot } from "../../studio-client";
import { digest, requireSha, type FixtureSnapshot } from "../state";
import { latestArtifact } from "../artifacts";

// Image web chỉ có `web/`, nên phiên bản chép từ mẫu next-web 1.0.1; scaffold.test.ts giữ hai nơi khớp nhau.
export const templateDependencies = { next: "16.4.6", react: "19.3.1", "react-dom": "19.3.1" } as const;

function stack(name: keyof typeof templateDependencies): DesignStack {
  return {
    id: `stack-${name}`,
    name,
    version: templateDependencies[name],
    in_library: false,
    library_id: null,
    reason: "Use the exact dependency version in the agreed template.",
  };
}
export const scaffoldDesign: SystemDesign = {
  scope: "full",
  designer: "Claude",
  change_reason: null,
  stack: [stack("next"), stack("react"), stack("react-dom")],
  components: [{ id: "component-web", name: "Web app", responsibility: "Render the template page." }],
  connections: [],
  data: [],
  api: [],
  layout: [{ id: "layout-app", path: "src/app", responsibility: "Template app entry point." }],
  decisions: [
    {
      id: "decision-template",
      choice: "Keep the agreed template unchanged.",
      alternatives: "Generate app-specific code now.",
      reason: "App-specific features follow in a separate feature request.",
    },
  ],
  assumptions: [
    {
      id: "assumption-features",
      text: "App-specific features will be requested after the scaffold is built.",
    },
  ],
};

export function scaffoldAcceptance(): Acceptance {
  return {
    criteria: [
      {
        id: "AC-1",
        text: "The scaffold matches the agreed template preview.",
        expected: "The agreed template checks pass.",
        how_to_check: "test",
        evidence_source: "scaffold-check",
        check_revision: 1,
        required: true,
        scope: "request",
        producer: "worker",
        test: { suite: "unit", test_id: "scaffold-check" },
        manual: null,
        metric: null,
      },
    ],
  };
}

export function scaffoldPlan(s: StudioSnapshot, r: RequestView, revision: number): Plan {
  const preview = (s as FixtureSnapshot).scaffoldPreview;
  const rows = preview?.plan ?? [
    {
      key: "base",
      title: "Project base",
      allowedFiles: ["src/app/page.tsx", "src/features/index.ts", "src/shared/index.ts"],
      dependencies: [],
      checks: ["build"],
    },
  ];
  const keys = new Map(rows.map((row, index) => [row.key, `TASK-${String(index + 1).padStart(3, "0")}`]));
  const mapped = rows.map((row, index): PlanTask => {
    const [firstFile, ...otherFiles] = row.allowedFiles;
    if (!firstFile) throw new Error("invalid_template_plan");
    return {
      key: keys.get(row.key)!,
      title: row.title,
      goal: "Build the files from the agreed template preview.",
      risk: "low",
      depends_on: row.dependencies.map((key) => keys.get(key)!),
      allowed_files: [firstFile, ...otherFiles],
      tests: row.checks.map(
        (check) =>
          preview?.permissions.commands.find((command) => command.name === check)?.argv.join(" ") ??
          `npm run ${check}`,
      ),
      criteria: index === 0 ? ["AC-1"] : [],
      skills: [],
      touches_ui: false,
      touches_backend: false,
      ui: null,
    };
  });
  const [first, ...rest] = mapped;
  if (!first) throw new Error("invalid_template_plan");
  const tasks: Plan["tasks"] = [first, ...rest];
  const design = latestArtifact(s, r, "system_design");
  if (design?.content.kind === "system_design" && design.content.value.decisions.length)
    tasks.push({
      key: `TASK-${String(tasks.length + 1).padStart(3, "0")}`,
      title: "Record the approved design decisions",
      goal: "Save the approved design decisions in the repository.",
      risk: "low",
      depends_on: [tasks[0].key],
      allowed_files: ["docs/architecture/design-decisions.md"],
      tests: [],
      criteria: [],
      skills: [],
      touches_ui: false,
      touches_backend: false,
      ui: null,
      design_refs: design.content.value.decisions.map((decision) => decision.id),
    });
  const contents = {
    version: revision,
    workflow: r.workflow,
    base_sha: requireSha(r.baseSha),
    config_digest: digest("scaffold-config"),
    acceptance_digest: latestArtifact(s, r, "acceptance")?.data.sha256 ?? digest(scaffoldAcceptance()),
    baseline_digest: null,
    required_suites: ["unit"],
    missing_skills: [],
    suggested_type: null,
    tasks,
    ...(design ? { design_digest: design.data.sha256 } : {}),
  };
  return { ...contents, digest: digest(contents) };
}
