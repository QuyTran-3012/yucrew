"use client";
import { managerOption, managerText } from "./manager-messages";
import { useId, useRef, useState } from "react";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useLocale } from "@/lib/i18n/provider";
import { CommandFeedback, type Feedback } from "@/features/approvals/command-feedback";
import type { ManagerAnswer, ManagerClient, ManagerQuestion } from "@/lib/manager-work";
import { managerQuestionsChanged } from "@/lib/use-manager-questions";

export function QuestionCard({
  question: initialQuestion,
  projectId,
  requestId,
  sendAnswer,
  refreshQuestion,
  onRecorded,
  onUnavailable,
  heading: Heading = "h2",
}: {
  question: ManagerQuestion;
  projectId?: string;
  requestId?: string;
  sendAnswer?: ManagerClient["answerManagerQuestion"];
  refreshQuestion?: () => Promise<ManagerQuestion | null>;
  onRecorded?: (answer: NonNullable<ManagerQuestion["answered"]>) => void;
  onUnavailable?: () => void;
  heading?: "h2" | "h4";
}) {
  const { locale } = useLocale();
  const l = (en: string, vi: string) => (locale === "vi" ? vi : en);
  const name = useId();
  const [selected, setSelected] = useState<{ kind: "option"; id: string } | { kind: "other" } | null>(null);
  const [text, setText] = useState("");
  const [localAnswer, setLocalAnswer] = useState<ManagerQuestion["answered"]>(null);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [latestQuestion, setLatestQuestion] = useState<ManagerQuestion | null>(null);
  const [missing, setMissing] = useState(false);
  const question =
    latestQuestion && latestQuestion.revision > initialQuestion.revision ? latestQuestion : initialQuestion;
  const [alreadyAnswered, setAlreadyAnswered] = useState(false);
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const intent = useRef<{ body: ManagerAnswer; key: string } | null>(null);
  const answered = question.answered ?? localAnswer;
  const locked =
    pending ||
    feedback?.kind === "unknown" ||
    feedback?.kind === "stale" ||
    feedback?.kind === "conflict" ||
    alreadyAnswered;
  async function check(markUnavailable = true) {
    try {
      const latest = await refreshQuestion?.();
      if (latest) {
        setLatestQuestion(latest);
        if (latest.answered) setLocalAnswer(latest.answered);
        else {
          if (
            feedback?.kind === "unknown" &&
            (latest.revision !== question.revision || latest.etag !== question.etag)
          )
            setFeedback({ kind: "stale", currentRevision: latest.revision });
          window.dispatchEvent(new Event(managerQuestionsChanged));
        }
      } else if (refreshQuestion && markUnavailable) {
        setMissing(true);
        onUnavailable?.();
        window.dispatchEvent(new Event(managerQuestionsChanged));
      }
    } catch {
      setFeedback({ kind: "unknown" });
    }
  }
  async function submit(retry = false) {
    if (busy.current || !sendAnswer) return;
    if (!retry) {
      if (!selected || !projectId || !requestId || (selected.kind === "other" && !text.trim())) return;
      intent.current = {
        body: {
          projectId,
          requestId,
          questionId: question.id,
          revision: question.revision,
          etag: question.etag,
          optionId: selected.kind === "option" ? selected.id : null,
          text: selected.kind === "other" ? text.trim() : null,
        },
        key: crypto.randomUUID(),
      };
    }
    const current = intent.current;
    if (!current) return;
    busy.current = true;
    setPending(true);
    try {
      const result = await sendAnswer(current.body, current.key);
      if (result.kind === "recorded") {
        const recorded = {
          optionId: current.body.optionId,
          text: current.body.text,
          at: new Date().toISOString(),
        };
        setLocalAnswer(recorded);
        onRecorded?.(recorded);
        window.dispatchEvent(new Event(managerQuestionsChanged));
        setFeedback(null);
        void check(false);
      } else if (
        result.kind === "stale" ||
        (result.kind === "refused" && result.code === "already_answered")
      ) {
        if (result.kind === "stale") setFeedback({ kind: "stale", currentRevision: question.revision });
        else setAlreadyAnswered(true);
        await check();
      } else if (result.kind === "refused") {
        setFeedback({ kind: "conflict", code: result.code });
      } else {
        setFeedback({ kind: "unknown" });
      }
    } catch {
      setFeedback({ kind: "unknown" });
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  const answer = answered?.optionId
    ? question.options.find((option) => option.id === answered.optionId)
    : null;
  const approval = l("A new plan version will wait for approval.", "Bản plan mới sẽ chờ bạn duyệt.");
  if (missing && !answered)
    return <p role="status">{l("This question is no longer open.", "Câu hỏi này không còn chờ trả lời.")}</p>;
  return (
    <section className="min-w-0 space-y-4 rounded-xl border border-border bg-card p-5 [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Heading className="text-lg font-semibold">
          {answered
            ? l("Your answer to the Manager", "Câu trả lời của bạn cho Manager")
            : l("The Manager needs your decision", "Manager cần bạn quyết")}
        </Heading>
        <div className="min-w-0 max-w-full [&>span]:max-w-full [&>span]:whitespace-normal [&>span>svg]:shrink-0">
          <StatusBadge
            code={answered ? "succeeded" : "waiting_answer"}
            label={answered ? l("Answered", "Đã trả lời") : undefined}
          />
        </div>
      </div>
      {answered ? (
        <div className="space-y-2">
          <p>
            {l("You chose:", "Bạn chọn:")}{" "}
            <strong>
              {(answer ? managerOption(answer, locale).label : null) ??
                answered.text ??
                l("No data", "Chưa có số liệu")}
            </strong>
          </p>
          {answer && <p>{managerOption(answer, locale).effect}</p>}
          {!answer && (
            <p>
              {l(
                "The Manager will use your answer to decide what happens next.",
                "Manager sẽ dựa vào câu trả lời để quyết định bước tiếp theo.",
              )}
            </p>
          )}
          {answer?.needsApproval && <p>{approval}</p>}
        </div>
      ) : (
        <>
          <dl className="space-y-3">
            <div>
              <dt className="text-sm text-muted-foreground">{l("Stuck on", "Đang vướng")}</dt>
              <dd>
                {question.taskKey && <p>{question.taskKey}</p>}
                <p>{managerText(question.stuck, locale)}</p>
              </dd>
            </div>
            <div>
              <dt className="text-sm text-muted-foreground">{l("Tried", "Đã thử")}</dt>
              <dd>
                <ul className="list-inside list-disc">
                  {question.tried.map((item, i) => (
                    <li key={i}>{managerText(item, locale)}</li>
                  ))}
                </ul>
              </dd>
            </div>
            <div>
              <dt className="text-sm text-muted-foreground">{l("Still running", "Vẫn đang chạy")}</dt>
              <dd>
                {question.stillRunning.length ? (
                  <ul>
                    {question.stillRunning.map((item, i) => (
                      <li key={i}>{item}</li>
                    ))}
                  </ul>
                ) : (
                  l("Nothing", "Không có")
                )}
              </dd>
            </div>
          </dl>
          <fieldset className="space-y-3" disabled={locked}>
            <legend className="mb-2 font-semibold">{managerText(question.question, locale)}</legend>
            {question.options.map((option) => (
              <div key={option.id} className="rounded-md border border-border p-3">
                {question.canAnswer ? (
                  <label className="flex items-start gap-2">
                    <input
                      type="radio"
                      name={name}
                      value={option.id}
                      checked={selected?.kind === "option" && selected.id === option.id}
                      onChange={() => setSelected({ kind: "option", id: option.id })}
                    />
                    <span className="min-w-0 space-y-1">
                      <strong className="block">{managerOption(option, locale).label}</strong>
                      <span className="block">{managerOption(option, locale).effect}</span>
                      {option.needsApproval && (
                        <span className="block text-sm text-muted-foreground">{approval}</span>
                      )}
                    </span>
                  </label>
                ) : (
                  <div className="space-y-1">
                    <strong className="block">{managerOption(option, locale).label}</strong>
                    <p>{managerOption(option, locale).effect}</p>
                    {option.needsApproval && <p className="text-sm text-muted-foreground">{approval}</p>}
                  </div>
                )}
              </div>
            ))}
            {question.canAnswer && (
              <>
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    name={name}
                    checked={selected?.kind === "other"}
                    onChange={() => setSelected({ kind: "other" })}
                  />
                  {l("Something else", "Cách khác")}
                </label>
                {selected?.kind === "other" && (
                  <Textarea
                    className="w-full"
                    aria-label={l("Something else", "Cách khác")}
                    value={text}
                    onChange={(event) => setText(event.target.value)}
                    maxLength={1000}
                  />
                )}
              </>
            )}
          </fieldset>
          {question.canAnswer && (
            <div className="space-y-2">
              <Button
                className="h-auto max-w-full whitespace-normal py-2 text-left"
                disabled={locked || !sendAnswer || !selected || (selected.kind === "other" && !text.trim())}
                onClick={() => void submit()}
              >
                {l("Answer and continue", "Trả lời và chạy tiếp")}
              </Button>
              {pending && <p role="status">{l("Sending answer…", "Đang gửi câu trả lời…")}</p>}
              {alreadyAnswered && (
                <p role="status">
                  {l(
                    "This question has already been answered. Refresh to see the answer.",
                    "Câu hỏi này đã được trả lời. Tải lại để xem câu trả lời.",
                  )}
                </p>
              )}
              {feedback?.kind === "stale" && (
                <Button
                  variant="outline"
                  onClick={() => {
                    setSelected(null);
                    setFeedback(null);
                  }}
                >
                  {l("Review latest", "Xem bản mới nhất")}
                </Button>
              )}
              <CommandFeedback
                result={feedback}
                onCheck={() => void check()}
                onRetry={() => void submit(true)}
              />
            </div>
          )}
        </>
      )}
    </section>
  );
}
