import type { components } from "@/generated/api";

type Schemas = components["schemas"];
export type SystemService = Schemas["SystemService"];
export type ServiceId = SystemService["id"];
export type Action = SystemService["actions"][number];
export type AgentBox = Schemas["AgentBox"];
export type SystemView = Schemas["SystemView"];
export type Logs = Schemas["SystemLogs"];
export type Cleanup = Schemas["SystemCleanupList"];
export type Command = Schemas["SystemCommandStatus"];
export type SystemBackup = Schemas["SystemBackup"];
export type SystemResumeRequest = Schemas["SystemResumeRequest"];
export interface SystemClient {
  system(): Promise<{ kind: "done"; value: SystemView } | { kind: "not_supported" | "not_allowed" }>;
  systemCheck(key: string): Promise<Schemas["SystemCommandReceipt"]>;
  systemAction(
    id: ServiceId,
    action: Exclude<Action, "logs">,
    mode: Schemas["SystemCommandRequest"]["mode"],
    etag: string,
    key: string,
  ): Promise<Schemas["SystemCommandReceipt"]>;
  systemLogs(id: ServiceId, lines: 200 | 500 | 1000): Promise<Logs>;
  systemCleanup(): Promise<Cleanup>;
  systemClean(
    digest: Schemas["SystemCleanupRequest"]["digest"],
    ids: Schemas["SystemCleanupRequest"]["ids"],
    key: string,
  ): Promise<Schemas["SystemCommandReceipt"]>;
  systemCommand(id: string): Promise<Command>;
  systemBackup(etag: string, key: string): Promise<Schemas["SystemCommandReceipt"]>;
  systemBackupCheck(etag: string, key: string): Promise<Schemas["SystemCommandReceipt"]>;
  systemResume(etag: string, key: string, body: SystemResumeRequest): Promise<Schemas["SystemResumeReceipt"]>;
}
