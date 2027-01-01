import { registry } from "../registry";
import type { ServiceId, SystemClient, SystemView } from "../system";
export function systemFixture(owner = true, scenario?: string): SystemClient {
  const ids: ServiceId[] = ["database", "api", "web", "proxy", "worker", "timer", "preview"];
  const now = new Date().toISOString();
  const since = (minutes: number) => new Date(Date.now() - minutes * 60000).toISOString();
  const view: SystemView = {
    checkedAt: scenario === "error" ? since(2) : now,
    stale: scenario === "stale" || scenario === "error",
    install: { kind: "compose", canManage: true },
    services: ids.map((id) => ({
      id,
      state: scenario === "error" && id === "timer" ? "failed" : "running",
      since: since(180),
      restarts: scenario === "error" && id === "timer" ? 4 : 0,
      image: null,
      version: "1.0",
      cpuPercent: id === "worker" ? 12 : id === "database" ? 3 : 1,
      memoryBytes:
        { worker: 410, database: 180, web: 150, api: 220, proxy: 40, timer: 40, preview: 40 }[id] * 1000000,
      lastExit: scenario === "error" && id === "timer" ? { at: since(3), code: 1 } : null,
      actions:
        id === "database"
          ? ["logs"]
          : id === "worker" || id === "timer" || id === "preview"
            ? ["logs", "restart", "stop"]
            : ["logs", "restart"],
      pending: null,
    })),
    boxes:
      scenario === "empty"
        ? []
        : [
            {
              runId: "run",
              requestId: "request",
              requestKey: "REQ-012",
              projectId: "project",
              stageId: Object.entries(registry.stages).find(
                ([, stage]) => stage.role === "developer" && stage.scope === "task",
              )![0],
              taskKey: null,
              accountLabel: "Codex 2",
              model: "gpt-6.1-terra",
              since: since(6),
            },
            {
              runId: "run-2",
              requestId: "request-2",
              requestKey: "REQ-011",
              projectId: "project",
              stageId: Object.entries(registry.stages).find(([, stage]) => stage.role === "reviewer")![0],
              taskKey: null,
              accountLabel: "Claude 1",
              model: "claude-sonnet-5-6",
              since: since(1),
            },
          ],
    boxLimit: 4,
    backups: [],
    paused: false,
    pauseReason: null,
    restoredAt: null,
    restoreReview: { requestsWithOpenPullRequests: 0, requestsWithUnfinishedGithubOperations: 0 },
    storage: { imagesBytes: 9800000000, dataBytes: 1200000000, cleanableBytes: 3100000000 },
    tools: ["codex", "claude", "gitleaks", "semgrep", "browser"].map((id) => ({
      id: id as SystemView["tools"][number]["id"],
      version: (
        {
          codex: "0.171",
          claude: "2.1.332",
          gitleaks: null,
          semgrep: null,
          browser: null,
        } as Record<string, string | null>
      )[id],
      state: "ready",
    })),
    revision: 1,
    etag: '"1"',
  };
  const allowed = () => {
    if (!owner) throw new Error("not_allowed");
  };
  return {
    system: async () => (owner ? { kind: "done", value: view } : { kind: "not_allowed" }),
    systemCheck: async () => {
      allowed();
      return { commandId: "check" };
    },
    systemAction: async () => {
      allowed();
      return { commandId: "action" };
    },
    systemLogs: async () => {
      allowed();
      return { lines: [{ at: now, stream: "stdout", text: "Ready" }], cut: false };
    },
    systemCleanup: async () => {
      allowed();
      return {
        digest: "fixture",
        items: [{ id: "item", kind: "image", name: "Unused image", bytes: 1200000, createdAt: now }],
      };
    },
    systemClean: async () => {
      allowed();
      return { commandId: "clean" };
    },
    systemCommand: async () => {
      allowed();
      return { state: "done", code: null, progress: null, report: null };
    },
    systemBackup: async () => {
      allowed();
      return { commandId: "backup" };
    },
    systemBackupCheck: async () => {
      allowed();
      return { commandId: "backup-check" };
    },
    systemResume: async () => {
      allowed();
      return { resumed: true };
    },
  };
}
