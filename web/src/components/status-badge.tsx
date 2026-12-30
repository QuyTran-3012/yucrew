"use client";
import {
  Ban,
  CircleCheck,
  CircleDashed,
  CircleMinus,
  CircleX,
  Clock,
  GitMerge,
  GitPullRequest,
  ListChecks,
  LoaderCircle,
  OctagonAlert,
  Pause,
  UserCheck,
  type LucideIcon,
} from "lucide-react";
import type {
  OperationStatus,
  RepositoryStatus,
  RequestStatus,
  StageRunStatus,
  TaskStatus,
} from "@/generated/contracts";
import { useT } from "@/lib/i18n/provider";
import type { MessageKey } from "@/lib/i18n/en";
type Code =
  | OperationStatus
  | RepositoryStatus
  | RequestStatus
  | StageRunStatus
  | TaskStatus
  | "approved_waiting_github"
  | "reconciliation_required"
  | "merged_unverified"
  | "outdated"
  | "simulated"
  | "waiting_answer";
type Tone = "neutral" | "info" | "success" | "warning" | "danger";
const map: Record<Code, [MessageKey, Tone, LucideIcon]> = {
  planning: ["planning", "neutral", ListChecks],
  planned: ["planned", "neutral", CircleDashed],
  queued: ["queued", "neutral", Clock],
  running: ["running", "info", LoaderCircle],
  waiting_approval: ["waiting_approval", "warning", UserCheck],
  waiting_answer: ["waiting_answer", "warning", UserCheck],
  succeeded: ["succeeded", "success", CircleCheck],
  completed: ["completed", "success", CircleCheck],
  failed: ["failed", "danger", CircleX],
  blocked: ["blocked", "danger", OctagonAlert],
  paused: ["paused", "neutral", Pause],
  skipped: ["skipped", "neutral", CircleMinus],
  cancelled: ["cancelled", "neutral", Ban],
  pr_open: ["pr_open", "info", GitPullRequest],
  merged: ["merged", "success", GitMerge],
  approved_waiting_github: ["approved_waiting_github", "info", Clock],
  reconciliation_required: ["reconciliation_required", "warning", OctagonAlert],
  merged_unverified: ["merged_unverified", "warning", OctagonAlert],
  outdated: ["outdated", "warning", Clock],
  simulated: ["simulated", "neutral", CircleDashed],
  registered: ["registered", "neutral", CircleDashed],
  checking: ["checking", "info", LoaderCircle],
  permission_denied: ["permission_denied", "danger", Ban],
  cloning: ["cloning", "info", LoaderCircle],
  clone_failed: ["clone_failed", "danger", CircleX],
  ready: ["ready", "success", CircleCheck],
  syncing: ["syncing", "info", LoaderCircle],
  sync_failed: ["sync_failed", "danger", CircleX],
  disabled: ["disabled", "neutral", Pause],
  archived: ["archived", "neutral", Ban],
  unknown: ["unknown", "warning", OctagonAlert],
};
const tones: Record<Tone, string> = {
  neutral: "bg-muted text-muted-foreground",
  info: "bg-info-surface text-info",
  success: "bg-success-surface text-success",
  warning: "bg-warning-surface text-warning",
  danger: "bg-danger-surface text-danger",
};
function known(code: string): code is Code {
  return Object.hasOwn(map, code);
}
export function StatusBadge({ code, live = false, label }: { code: string; live?: boolean; label?: string }) {
  const t = useT();
  const entry = known(code) ? map[code] : undefined;
  const Icon = entry?.[2] ?? CircleDashed;
  return (
    <span
      className={`inline-flex shrink-0 whitespace-nowrap items-center gap-1 rounded border border-border px-2 py-1 text-xs ${tones[entry?.[1] ?? "neutral"]} ${code === "skipped" || code === "simulated" ? "border-dashed" : ""}`}
    >
      <Icon
        aria-hidden="true"
        size={14}
        className={["running", "checking", "cloning", "syncing"].includes(code) && live ? "animate-spin" : ""}
      />
      {label ?? (entry ? t(entry[0]) : code)}
    </span>
  );
}
