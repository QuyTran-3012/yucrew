import type { AgentManagementClient, Fleet, SystemHealth } from "../agent-management";
import { registry } from "../registry";
import { pendingGates, type StudioSnapshot } from "../studio-client";

const roles = [
  "manager",
  "planner",
  "developer",
  "designer",
  "tester",
  "verification",
  "reviewer",
  "analyst",
  "worker",
];
const reports = new Set(["verify", "design_check", "browser_qa", "security"]);
function roleOf(id: string): string | null {
  const stage = registry.stages[id as keyof typeof registry.stages];
  if (!stage) return null;
  if (stage.kind === "deterministic")
    return [...stage.outputs, ...(stage.conditional_outputs ?? []).flatMap((v) => v.outputs)].some((v) =>
      reports.has(v.name),
    )
      ? "verification"
      : "worker";
  return roles.includes(stage.role) ? stage.role : null;
}
export function agentManagementFixture(
  snapshots: () => StudioSnapshot[],
  clock: () => string,
  agentVersionState: import("../studio-client").Portfolio["agentVersionState"] = "ok",
): AgentManagementClient & {
  setRegistry(value: Awaited<ReturnType<AgentManagementClient["agentRegistry"]>>): void;
} {
  let saved: Awaited<ReturnType<AgentManagementClient["agentRegistry"]>> | undefined;
  return {
    setRegistry(value) {
      saved = structuredClone(value);
    },
    async fleet(projectId) {
      const visible = snapshots().filter((s) => projectId === undefined || s.projectId === projectId);
      const asOf = clock(),
        now = Date.parse(asOf),
        week = 7 * 86400000;
      const entries = visible.flatMap((s) =>
        s.attempts
          .map((attempt) => ({
            attempt,
            run: s.stageRuns.find((r) => r.data.stage_run_id === attempt.data.stage_run_id),
          }))
          .filter((v) => v.run),
      );
      const recent = entries.filter(
        ({ attempt }) =>
          attempt.endedAt === null ||
          (Date.parse(attempt.endedAt) >= now - 2 * week && Date.parse(attempt.endedAt) < now),
      );
      const empty = { valid: 0, passed: 0, rate: null };
      const rows: Fleet["rows"] = roles.flatMap((role) => {
        const group = recent.filter(({ run }) => run && roleOf(run.data.stage_id) === role);
        if (role !== "manager" && !group.length) return [];
        return [
          {
            role,
            sources: group.some(({ attempt }) => {
              const t = Date.parse(attempt.endedAt ?? attempt.startedAt);
              return t >= now - week && t < now;
            })
              ? ["simulated"]
              : [],
            state: group.some(({ attempt }) => attempt.endedAt === null) ? "running" : "idle",
            current: { ...empty },
            previous: { ...empty },
            change: null,
            tokens24h: 0,
            cost24h: {},
            missingUsage24h: 0,
            decisions7d:
              role === "manager"
                ? visible
                    .flatMap((s) => s.managerDecisions)
                    .filter((d) => Date.parse(d.at) >= now - week && Date.parse(d.at) < now).length
                : null,
          },
        ];
      });
      return {
        asOf,
        rows,
        unknownStages: recent.filter(
          ({ run }) => run && !registry.stages[run.data.stage_id as keyof typeof registry.stages],
        ).length,
      };
    },
    async systemHealth() {
      const checkedAt = clock(),
        all = snapshots();
      const definitions: [
        SystemHealth["groups"][number]["id"],
        SystemHealth["groups"][number]["scope"],
        string,
        SystemHealth["groups"][number]["state"],
        string,
      ][] = [
        ["workflow", "system", "/runs", "ok", "ready"],
        ["approvals", "projects", "/approvals", "ok", "waiting"],
        ["cost", "projects", "/cost", "attention", "usage_unknown"],
        ["github", "projects", "/workspace/repositories", "down", "operations_failed"],
        ["templates", "system", "/workspace/repositories", "no_data", "no_operation"],
        ["cli", "system", "/workspace/runtime", "ok", "ready"],
        ["sandbox", "system", "/workspace/runtime", "ok", "ready"],
        ["rules_skills", "system", "/workspace/agents", "ok", "ready"],
        ["evaluation", "system", "/evaluations", "no_data", "no_run"],
        ["knowledge", "projects", "/knowledge", "no_data", "no_knowledge"],
        ["quality", "projects", "/admin/guardrails", "no_data", "no_attempt"],
      ];
      const sampleParams: Record<string, Record<string, string | number | null>> = {
        workflow: { running: 2, queued: 1 },
        cli: { count: 3 },
        sandbox: { used: 2, total: 3 },
        rules_skills: { skills: 12, unavailable: 0 },
      };
      const gates = all.flatMap((s) => pendingGates(s).map((g) => ({ s, g })));
      return {
        checkedAt,
        groups: definitions.map(([id, scope, target, state, reasonCode]) => ({
          id,
          scope,
          target,
          state,
          reasonCode: id === "approvals" && !gates.length ? "none" : reasonCode,
          params:
            id === "approvals" && gates.length
              ? { count: gates.length, oldestAt: gates.map(({ g }) => g.openedAt).sort()[0] }
              : (sampleParams[id] ?? {}),
          checkedAt,
        })),
        decisions: all
          .flatMap((s) =>
            s.managerDecisions.flatMap((d) => {
              const request = s.requests.find((r) => r.data.request_id === d.requestId);
              return d.cause === "route" || !request
                ? []
                : [
                    {
                      at: d.at,
                      projectId: s.projectId,
                      projectName: s.projectName,
                      requestId: d.requestId,
                      requestKey: request.data.key,
                      code: d.code,
                      action: d.action,
                      rule: null,
                      stageRunId: null,
                    },
                  ];
            }),
          )
          .sort((a, b) => b.at.localeCompare(a.at))
          .slice(0, 5),
        limits: {
          projectDayTokensMin: 100000,
          projectDayTokensMax: 100000,
          globalDayTokens: null,
          warningPercent: 80,
          sandboxSlots: 3,
          fixRoundsAfterTests: 2,
          fixRoundsAfterReview: 1,
          quotaFirstWaitMinutes: 30,
          quotaRetryWaitMinutes: 60,
        },
      };
    },
    async agentRegistry() {
      if (saved) return structuredClone(saved);
      const stages = Object.entries(registry.stages).map(([id, stage]) => {
        const editable = stage.kind === "llm",
          route = registry.route_rules?.roles[stage.role];
        return {
          id,
          label: stage.label,
          kind: stage.kind,
          role: stage.role,
          editable,
          contentMissing: false,
          versionNumber: editable ? 1 : null,
          readOnly: {
            write: stage.write_mode === "isolated_copy" ? "isolated_copy" : editable ? "output_only" : "none",
            writeMode: stage.write_mode,
            network: "none",
            sandbox: editable,
            tools: editable
              ? ["read_file", "run_command", ...(stage.write_mode === "isolated_copy" ? ["write_file"] : [])]
              : [],
            commands: editable ? "sandbox_free" : "none",
            requiredInputs: [...stage.inputs],
            optionalInputs: [...(stage.optional_inputs ?? [])],
            outputs: [...stage.outputs, ...(stage.conditional_outputs ?? []).flatMap((v) => v.outputs)].map(
              (v) => ({ ...v }),
            ),
          },
          settings:
            editable && stage.budget
              ? {
                  prompt: `Sample instructions for ${stage.label}.\nRead the declared inputs, then write: ${[
                    ...stage.outputs,
                    ...(stage.conditional_outputs ?? []).flatMap((v) => v.outputs),
                  ]
                    .map((v) => v.name)
                    .join(", ")}.\n`,
                  skills: [
                    {
                      id: "sample-guidelines",
                      summary: "Sample skill used by the demo data.",
                      available: true,
                      reason: null,
                      enabled: stage.write_mode === "isolated_copy",
                    },
                    {
                      id: "sample-missing",
                      summary: "Sample skill that is not installed.",
                      available: false,
                      reason: "root_missing",
                      enabled: false,
                    },
                  ],
                  cliOrder: [...(route?.cli ?? [])],
                  modelTier: route?.tier ?? stage.model_tier ?? "cheap",
                  tokenLimit: stage.budget.max_tokens ?? null,
                  minutes: stage.budget.max_minutes,
                }
              : null,
          limits: editable
            ? {
                requestTokenLimit: null,
                promptCharacters: 6000,
                minutesMin: 1,
                minutesMax: 180,
                clis: ["claude", "codex"],
              }
            : null,
        };
      });
      return {
        value: {
          agentVersionState,
          version: registry.digest,
          installedVersion: registry.digest,
          active: false,
          baseChanged: false,
          pointerRevision: 0,
          stages,
        },
        etag: '"fixture:0"',
      };
    },
  };
}
