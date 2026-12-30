import { Button } from "@/components/ui/button";
import { useOptionalAsk, type AskRequest } from "./ask-provider";

type Props = {
  locale: "en" | "vi";
  action: "today" | "error" | "role" | "changes" | "draft";
  name?: string;
  stageId?: string;
  projectId?: string | null;
  disabled?: boolean;
};
const labels = {
  en: {
    today: "Summarize today",
    error: "Explain this error",
    role: "Why did this change?",
    changes: "Explain changes",
    draft: "Draft with AI",
  },
  vi: {
    today: "Tóm tắt hôm nay",
    error: "Giải thích lỗi này",
    role: "Vì sao thay đổi?",
    changes: "Giải thích thay đổi",
    draft: "Soạn bằng AI",
  },
};
export function AskButton({ locale, action, name, stageId, projectId, disabled }: Props) {
  const ask = useOptionalAsk();
  if (!ask) return null;
  const label = labels[locale][action];
  const text =
    action === "error"
      ? `${label}: ${name}`
      : action === "role"
        ? `${label} ${name}`
        : action === "changes"
          ? locale === "vi"
            ? `Giải thích bản nháp của ${name}`
            : `Explain the draft of ${name}`
          : label;
  const request: AskRequest =
    action === "draft"
      ? { projectId: null, draftStage: { id: stageId!, name: name! } }
      : {
          projectId: action === "role" ? (projectId ?? null) : null,
          ask: {
            kind: action === "today" ? "chat" : "explain",
            screen: action === "role" ? "fleet" : action === "changes" ? `registry:${stageId}` : "manager",
            text,
          },
        };
  const accessible = action === "error" || action === "role" ? `${label}: ${name}` : label;
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={disabled}
      aria-label={accessible}
      onClick={() => ask.openAsk(request)}
    >
      <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor">
        <path d="M12 3l2 6 6 3-6 3-2 6-2-6-6-3 6-3z" />
      </svg>
      {label}
    </Button>
  );
}
