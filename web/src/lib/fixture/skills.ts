import type { components } from "@/generated/api";
import type { Storage } from "./storage";
import type { Selection } from "../skill-add";
import type { SkillsClient } from "../skills";
import { registry } from "../registry";
type Skill = components["schemas"]["SkillPageSkillView"];
export function skillsFixture(
  projects: { projectId: string; projectName: string }[],
  canRead: (id: string) => boolean,
  storage: Storage,
): SkillsClient {
  const entries = Object.entries(registry.stages);
  const ai = entries.find(([, s]) => s.kind === "llm")![0];
  const code = entries.find(([, s]) => s.kind !== "llm")![0];
  const empty = { packages: [], files: [], request: [], signals: [] };
  const data: {
    id: string;
    summary: string;
    source: Skill["source"];
    available: boolean;
    conditions: Skill["uses"][number]["conditions"];
    reason: string | null;
    stage: string;
  }[] = [
    ...[
      [
        "api-design-principles",
        "Use when designing new REST or GraphQL APIs, reviewing API specifications or setting API design standards.",
        "plan",
        { ...empty, request: ["api"] },
      ],
      [
        "supabase-postgres-best-practices",
        "Use before changing anything in a Postgres database (tables, types, migrations, indexes) and when diagnosing slow queries or locking.",
        "plan",
        { ...empty, request: ["db"] },
      ],
      [
        "frontend-design",
        "Use when building new UI or reshaping an existing one; covers aesthetic direction and typography, and avoids templated defaults.",
        "ui_design",
        empty,
      ],
      [
        "shadcn",
        "Use when adding, fixing, styling or composing shadcn/ui components, or in a project with a components.json file.",
        "ui_prototype",
        { ...empty, signals: ["components.json"] },
      ],
      [
        "vercel-react-best-practices",
        "Use when writing, reviewing or refactoring React or Next.js code where rendering, data fetching or bundle size matters.",
        "implement",
        { ...empty, packages: ["react", "next"], files: ["**/*.tsx", "**/*.jsx"] },
      ],
      [
        "prisma-client-api",
        "Use when writing Prisma Client queries, filters, transactions or client configuration.",
        "review",
        { ...empty, packages: ["@prisma/client"], files: ["**/*.ts"] },
      ],
    ].map(([id, summary, stage, conditions]) => ({
      id: id as string,
      summary: summary as string,
      stage: stage as string,
      conditions: conditions as Skill["uses"][number]["conditions"],
      source: "builtin" as const,
      available: true,
      reason: null,
    })),
    {
      id: "package-guide",
      summary: "Package guidance",
      source: "root",
      available: true,
      conditions: { ...empty, packages: ["unlisted-package"] },
      reason: "deps_any",
      stage: ai,
    },
    {
      id: "signal-guide",
      summary: "Signal guidance",
      source: "root",
      available: true,
      conditions: { ...empty, signals: ["example-signal"] },
      reason: "signals_any",
      stage: ai,
    },
    {
      id: "file-guide",
      summary: "File guidance",
      source: "root",
      available: true,
      conditions: { ...empty, files: ["src/**"] },
      reason: null,
      stage: ai,
    },
    {
      id: "request-guide",
      summary: "Request guidance",
      source: "root",
      available: true,
      conditions: { ...empty, request: ["other"] },
      reason: null,
      stage: ai,
    },
    {
      id: "missing-guide",
      summary: "Unavailable guidance",
      source: "root",
      available: false,
      conditions: empty,
      reason: "unavailable",
      stage: ai,
    },
    {
      id: "repo-guide",
      summary: "Project guidance",
      source: "repository",
      available: true,
      conditions: empty,
      reason: "replaced_by_repo",
      stage: ai,
    },
    {
      id: "unused-guide",
      summary: "Declared guidance",
      source: "root",
      available: true,
      conditions: empty,
      reason: "unused",
      stage: code,
    },
  ];
  const skills: Skill[] = data.map((d) => ({
    id: d.id,
    summary: d.summary,
    source: d.source,
    available: d.available,
    requires: [],
    scope:
      d.id === "repo-guide"
        ? {
            place: "repository",
            projects: projects
              .slice(0, 2)
              .map((p, i) => ({ projectId: p.projectId, folder: i ? "apps/web" : "" })),
          }
        : {
            place: "aegisflow",
            projects: d.id === "package-guide" ? projects.slice(0, 2).map((p) => p.projectId) : "all",
          },
    uses: [
      {
        stageId: d.stage,
        state:
          d.reason === "unused"
            ? "unused"
            : Object.values(d.conditions).some((v) => v.length)
              ? "when"
              : "always",
        conditions: d.conditions,
      },
    ],
  }));
  const stages = entries.map(([id, stage]) => ({
    id,
    name: stage.label,
    usesAi: stage.kind === "llm",
    skillIds: data.filter((d) => d.stage === id).map((d) => d.id),
  }));
  return {
    async skills(projectId) {
      const project =
        projectId === null ? null : projects.find((p) => p.projectId === projectId && canRead(projectId));
      if (projectId !== null && !project) return { kind: "not_found" };
      const additions: { name: string; summary: string; selection: Selection }[] = JSON.parse(
        storage.getItem("aegisflow-added-skills") ?? "[]",
      );
      const visible = additions.filter(
        (a) =>
          a.selection.target.place === "aegisflow" &&
          (projectId === null ||
            a.selection.target.projects === "all" ||
            a.selection.target.projects.includes(projectId)),
      );
      const addedSkills = visible.map((a) => ({
        id: a.name,
        summary: a.summary,
        source: "root" as const,
        available: true,
        requires: [],
        scope: a.selection.target,
        uses: a.selection.stages.map((stageId) => ({
          stageId,
          state: "always" as const,
          conditions: {
            packages: a.selection.when.filter((c) => c.kind === "package").flatMap((c) => c.values),
            files: a.selection.when.filter((c) => c.kind === "file").flatMap((c) => c.values),
            request: a.selection.when.filter((c) => c.kind === "request_type").flatMap((c) => c.values),
            signals: [],
          },
        })),
      }));
      return {
        kind: "done",
        value: {
          version: null,
          limit: 6,
          stages: stages.map((s) => ({
            ...s,
            skillIds: [
              ...s.skillIds,
              ...visible.filter((a) => a.selection.stages.includes(s.id)).map((a) => a.name),
            ],
          })),
          skills: [...skills, ...addedSkills],
          stacks: [
            { id: "react", skillIds: ["vercel-react-best-practices"] },
            { id: "prisma", skillIds: ["prisma-client-api"] },
            { id: "other", skillIds: ["package-guide"] },
          ],
          project: project
            ? {
                id: project.projectId,
                name: project.projectName,
                scannedAt: null,
                stages: stages.map((s) => ({
                  stageId: s.id,
                  skills: data
                    .filter((d) => d.stage === s.id)
                    .map((d) => ({
                      id: d.id,
                      state:
                        d.reason && d.reason !== "replaced_by_repo"
                          ? ("off" as const)
                          : d.conditions.files.length || d.conditions.request.length
                            ? ("depends" as const)
                            : ("on" as const),
                      reason: d.reason,
                    })),
                })),
              }
            : null,
        },
      };
    },
  };
}
