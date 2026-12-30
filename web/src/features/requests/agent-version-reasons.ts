import type { MessageKey } from "@/lib/i18n/en";

// Lý do request bị chặn vì phiên bản agent đã ghim; trang request và trang lượt chạy dùng chung.
export const agentVersionReasons: Record<string, MessageKey> = {
  agent_version_unknown: "requests.reason.agent_version_unknown",
  snapshot_missing: "requests.reason.snapshot_missing",
  snapshot_corrupt: "requests.reason.snapshot_corrupt",
  snapshot_invalid: "requests.reason.snapshot_corrupt",
  snapshot_incompatible: "requests.reason.snapshot_incompatible",
};
