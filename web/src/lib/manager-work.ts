export type FixState = "fixing" | "resolved" | "asking" | "stopped";
export type FixAction =
  | "retry_with_guidance"
  | "stronger_model"
  | "other_cli"
  | "back_to_task"
  | "split_tasks"
  | "prepare_environment"
  | "rerun_check"
  | "wait_and_check"
  | "ask_owner";
export type ManagerFix = {
  id: string;
  at: string;
  endedAt: string | null;
  state: FixState;
  source: "rule" | "llm";
  taskKey: string | null;
  stageId: string | null;
  runId: string | null;
  errorKind: string;
  cause: string | null;
  action: FixAction;
  targetTaskKey: string | null;
  guidance: string | null;
  evidence: { path: string | null; line: number | null; text: string }[];
  account: { id: string; label: string | null; cli: "claude" | "codex"; model: string } | null;
  tokens: number | null;
  current: { runId: string; taskKey: string | null; stageId: string } | null;
};
export type ManagerQuestion = {
  id: string;
  revision: number;
  etag: string;
  at: string;
  taskKey: string | null;
  stuck: string;
  tried: string[];
  question: string;
  options: { id: string; label: string; effect: string; needsApproval: boolean }[];
  stillRunning: string[];
  answered: { optionId: string | null; text: string | null; at: string } | null;
  canAnswer: boolean;
};
export type ManagerWork = {
  enabled: boolean;
  used: number;
  limit: number;
  perTask: number;
  fixes: ManagerFix[];
  question: ManagerQuestion | null;
};

export type ManagerQuestionList = {
  items: {
    projectId: string;
    projectName: string;
    requestId: string;
    requestKey: string;
    title: string;
    question: ManagerQuestion;
  }[];
};
export type ManagerAnswer = {
  projectId: string;
  requestId: string;
  questionId: string;
  revision: number;
  etag: string;
  optionId: string | null;
  text: string | null;
};
export interface ManagerClient {
  managerWork(input: { projectId: string; requestId: string }): Promise<ManagerWork | null>;
  managerQuestions(): Promise<ManagerQuestionList | null>;
  answerManagerQuestion(
    input: ManagerAnswer,
    key: string,
  ): Promise<import("./accounts").AccountResult<{ revision: number }>>;
}
