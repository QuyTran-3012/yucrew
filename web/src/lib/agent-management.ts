import type { components } from "../generated/api";
export type Fleet = components["schemas"]["Fleet"];
export type SystemHealth = components["schemas"]["SystemHealth"];
export type AgentRegistry = components["schemas"]["RegistryView"];
export interface AgentManagementClient {
  /** Bỏ trống: mọi project mà người dùng còn quyền đọc. */
  fleet(projectId?: string): Promise<Fleet>;
  systemHealth(): Promise<SystemHealth>;
  agentRegistry(): Promise<{ value: AgentRegistry; etag: string | null }>;
}

export type DraftChanges = components["schemas"]["Changes-Input"];
export type AgentDraft = components["schemas"]["AgentDraftView"];
export type DraftPage = components["schemas"]["AgentDraftPage"];
export type WriteResult<T> =
  | { kind: "recorded"; value: T }
  | { kind: "stale"; currentRevision: number }
  | { kind: "conflict"; code: string }
  | { kind: "refused"; code: string }
  | { kind: "not_found" }
  | { kind: "result_unknown" };
type DraftVersion = { id: string; revision: number; etag: string; key: string };
export interface AgentDraftsClient {
  agentDrafts(cursor?: string): Promise<DraftPage>;
  agentDraft(id: string): Promise<AgentDraft>;
  createDraft(input: { stageId: string; changes: DraftChanges; key: string }): Promise<DraftResult>;
  editDraft(input: DraftVersion & { changes: DraftChanges }): Promise<DraftResult>;
  discardDraft(input: DraftVersion): Promise<DraftResult>;
  rebaseDraft(input: DraftVersion): Promise<DraftResult>;
  checkDraft(input: DraftVersion): Promise<DraftResult>;
}

export type DraftResult = WriteResult<{ id: string; revision: number }>;
export type ActivationResult = WriteResult<{ revision: number }>;
type Activate = components["schemas"]["ActivateBody"] & { id: string; etag: string; key: string };
type Installed = components["schemas"]["InstalledBody"] & { etag: string; key: string };
type Rollback = components["schemas"]["RollbackBody"] & { etag: string; key: string };
export interface AgentActivationClient {
  activateDraft(input: Activate): Promise<ActivationResult>;
  useInstalled(input: Installed): Promise<ActivationResult>;
  rollbackAgents(input: Rollback): Promise<ActivationResult>;
  agentHistory(
    cursor?: string,
  ): Promise<{ value: components["schemas"]["HistoryPage"]; etag: string | null }>;
}

export type Suggestion = components["schemas"]["SuggestionView"];
export type SuggestionPage = components["schemas"]["SuggestionPage"];
export interface AgentSuggestionsClient {
  agentSuggestions(input: { stage?: string | null; cursor?: string | null }): Promise<SuggestionPage>;
  draftSuggestion(input: DraftVersion): Promise<DraftResult>;
  dismissSuggestion(input: DraftVersion): Promise<DraftResult>;
}
