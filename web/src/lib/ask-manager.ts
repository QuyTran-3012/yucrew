import type { components } from "../generated/api";
import type { WriteResult } from "./agent-management";
type S = components["schemas"];
export type AskState = S["AskState"];
export type AskConversationPage = S["AskConversationList"];
export type AskConversation = S["AskConversationView"];
export type AskQuestion = S["AskQuestionView"];
export type AskBlock = S["AskAnswerView"]["blocks"][number];
export type AskSchedule = S["AskScheduleView"];
export type Asked = { conversationId: string; questionId: string; state: string };
export type AskFollower = {
  state(v: { state: string; reason: string | null }): void;
  block(index: number, block: AskBlock): void;
  answer(q: AskQuestion): void;
  hidden(): void;
  closed(): void;
  lost(): void;
};
export interface AskManagerClient {
  askCalls(input: {
    status: "pending" | "held" | "settled";
    cursor: string | null;
  }): Promise<S["AskCallPage"]>;
  resolveAskCall(input: {
    callId: string;
    actualTokens: number | null;
    key: string;
  }): Promise<import("./studio-client").CommandResult<unknown>>;
  askState(): Promise<AskState>;
  askConversations(input: { projectId: string | null; cursor: string | null }): Promise<AskConversationPage>;
  askConversation(id: string): Promise<AskConversation | null>;
  startAsk(input: S["AskStart"] & { key: string }): Promise<WriteResult<Asked>>;
  askMore(input: S["AskQuestion"] & { conversationId: string; key: string }): Promise<WriteResult<Asked>>;
  quickAsk(input: S["AskQuick"] & { key: string }): Promise<WriteResult<Asked>>;
  createReport(input: S["AskReport"] & { key: string }): Promise<WriteResult<Asked>>;
  stopAsk(input: {
    questionId: string;
    key: string;
  }): Promise<WriteResult<{ questionId: string; state: string }>>;
  deleteAsk(input: { conversationId: string; key: string }): Promise<WriteResult<{ conversationId: string }>>;
  useAskDraft(input: {
    questionId: string;
    block: number;
    key: string;
  }): Promise<WriteResult<{ id: string; revision: number }>>;
  askMarkdown(questionId: string): Promise<{ name: string; text: string }>;
  askSchedule(projectId: string | null): Promise<{ value: AskSchedule; etag: string | null }>;
  saveAskSchedule(
    input: S["AskScheduleBody"] & { projectId: string | null; etag: string | null; key: string },
  ): Promise<WriteResult<{ revision: number }>>;
  followAsk(questionId: string, on: AskFollower): () => void;
}
