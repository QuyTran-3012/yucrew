import { useCallback, useEffect, useRef, useState } from "react";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import type { AskBlock, AskQuestion } from "@/lib/ask-manager";
import type { components } from "@/generated/api";

type S = components["schemas"];
type Input = { kind: S["AskQuestion"]["kind"]; text: string; screen: string; again?: boolean };
type Report = Pick<S["AskReport"], "kind" | "requestKey">;
export function hiddenQuestion(q: AskQuestion): AskQuestion {
  return { ...q, hidden: true, text: null, answer: null };
}
const isOpen = (q: AskQuestion) => !q.hidden && ["queued", "running"].includes(q.state);
/** Bản đọc có thể cũ hơn luồng đang chạy: giữ câu đã có khối hoặc đã kết thúc trên màn hình. */
function newest(shown: AskQuestion[], read: AskQuestion[]): AskQuestion[] {
  return read.map((q) => {
    const old = shown.find((item) => item.id === q.id);
    return old && isOpen(q) && (!isOpen(old) || old.answer) ? old : q;
  });
}
export function useChat({ projectId }: { projectId: string | null }) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [questions, setQuestions] = useState<AskQuestion[]>([]);
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState<{
    kind: "refused" | "conflict" | "not_found" | "stale" | "result_unknown" | "unavailable" | "gone";
    code: string | null;
  } | null>(null);
  const [connecting, setConnecting] = useState(false);
  const [completed, setCompleted] = useState(0);
  const [retry, setRetry] = useState<(() => void) | null>(null);
  const generation = useRef(0);
  const followGeneration = useRef(0);
  const cancel = useRef<(() => void) | null>(null);
  const busy = useRef(false);
  const reset = useCallback(() => {
    generation.current++;
    followGeneration.current++;
    cancel.current?.();
    cancel.current = null;
    setConnecting(false);
    setConversationId(null);
    setQuestions([]);
    setFailure(null);
    busy.current = false;
    setPending(false);
    setRetry(null);
  }, []);
  useEffect(() => {
    // Đồng bộ cuộc chat với project đang chọn.
    reset();
    const currentGeneration = generation;
    const currentFollowGeneration = followGeneration;
    return () => {
      currentGeneration.current++;
      currentFollowGeneration.current++;
      cancel.current?.();
      cancel.current = null;
    };
  }, [projectId, reset]);
  const follow = useCallback(
    (cid: string, qid: string) => {
      if (!client) return;
      cancel.current?.();
      const gen = ++followGeneration.current;
      const valid = () => followGeneration.current === gen;
      let events = 0;
      let announced = false;
      const complete = () => {
        if (!announced && valid()) {
          announced = true;
          setCompleted((n) => n + 1);
        }
      };
      setConnecting(false);
      const update = (fn: (q: AskQuestion) => AskQuestion) => {
        if (valid()) {
          events++;
          setConnecting(false);
          setQuestions((qs) => qs.map((q) => (q.id === qid ? fn(q) : q)));
        }
      };
      const end = () => {
        if (valid()) {
          cancel.current?.();
          cancel.current = null;
          followGeneration.current++;
          setConnecting(false);
        }
      };
      cancel.current = client.followAsk(qid, {
        state: ({ state, reason }) => {
          update((q) => ({ ...q, state, reason }));
          if (!["queued", "running"].includes(state)) complete();
        },
        block: (index: number, block: AskBlock) =>
          update((q) => {
            if (q.hidden) return q;
            const answer = q.answer ?? { blocks: [], sources: [], results: [], asOf: null, noSource: true };
            const blocks = [...answer.blocks];
            blocks[index] = block;
            return { ...q, answer: { ...answer, blocks } };
          }),
        answer: (q) => {
          update(() => q);
          complete();
          end();
        },
        hidden: () => {
          update(hiddenQuestion);
          end();
        },
        closed: end,
        lost: () => {
          if (!valid()) return;
          setConnecting(true);
          const lostAt = ++events;
          void client
            .askConversation(cid)
            .then((c) => {
              if (!valid() || events !== lostAt) return;
              if (!c) {
                reset();
                return;
              }
              const q = c.questions.find((item) => item.id === qid);
              if (!q) {
                reset();
                return;
              }
              if (!isOpen(q)) {
                update(() => (q.hidden ? hiddenQuestion(q) : q));
                complete();
                end();
              }
            })
            .catch(() => {
              /* Chờ lần kết nối kế tiếp. */
            });
        },
      });
    },
    [client, reset],
  );
  const write = useCallback(
    async (
      send: (key: string) => ReturnType<NonNullable<typeof client>["startAsk"]>,
      key = crypto.randomUUID(),
      recorded?: { conversationId: string; questionId: string },
    ) => {
      if (busy.current || !client) return;
      busy.current = true;
      setPending(true);
      setFailure(null);
      setRetry(null);
      const gen = generation.current;
      let saved = recorded;
      try {
        if (!saved) {
          const result = await send(key);
          if (generation.current !== gen) return;
          if (result.kind !== "recorded") {
            setFailure({ kind: result.kind, code: "code" in result ? result.code : null });
            if (result.kind === "result_unknown")
              setRetry(() => () => {
                void write(send, key);
              });
            return result.kind;
          }
          saved = result.value;
        }
        const { conversationId: cid, questionId } = saved;
        const conversation = await client.askConversation(cid);
        if (generation.current !== gen) return;
        if (!conversation) {
          reset();
          return;
        }
        setConversationId(cid);
        setQuestions((shown) => newest(shown, conversation.questions));
        const q = conversation.questions.find((item) => item.id === questionId);
        if (q && isOpen(q)) follow(cid, questionId);
        else if (q) setCompleted((n) => n + 1);
      } catch {
        if (generation.current === gen) {
          setFailure({ kind: "result_unknown", code: null });
          const resume = saved;
          setRetry(() => () => {
            void write(send, key, resume);
          });
        }
      } finally {
        if (generation.current === gen) {
          busy.current = false;
          setPending(false);
        }
      }
    },
    [client, follow, reset],
  );
  const ask = useCallback(
    (input: Input) =>
      write((key) => {
        const body = { kind: input.kind, text: input.text, again: input.again ?? false, language: locale };
        return conversationId
          ? client!.askMore({ ...body, conversationId, key })
          : client!.startAsk({ ...body, screen: input.screen, projectId, key });
      }),
    [client, conversationId, locale, projectId, write],
  );
  const quick = useCallback(
    (name: S["AskQuick"]["name"]) =>
      write((key) => client!.quickAsk({ name, projectId, conversationId, language: locale, key })),
    [client, conversationId, locale, projectId, write],
  );
  const report = useCallback(
    (input: Report) => write((key) => client!.createReport({ ...input, projectId, language: locale, key })),
    [client, locale, projectId, write],
  );
  const open = useCallback(
    async (id: string) => {
      reset();
      if (!client) return;
      const gen = generation.current;
      try {
        const c = await client.askConversation(id);
        if (generation.current !== gen) return;
        if (!c) {
          setFailure({ kind: "gone", code: null });
          return;
        }
        setConversationId(id);
        setQuestions(c.questions);
        const q = c.questions.find(isOpen);
        if (q) follow(id, q.id);
      } catch {
        if (generation.current === gen) setFailure({ kind: "unavailable", code: null });
      }
    },
    [client, follow, reset],
  );
  const stop = useCallback(
    async function stopQuestion(questionId: string, key = crypto.randomUUID()) {
      if (busy.current || !client) return;
      busy.current = true;
      setPending(true);
      setFailure(null);
      setRetry(null);
      const gen = generation.current;
      try {
        const r = await client.stopAsk({ questionId, key });
        if (generation.current !== gen) return;
        if (r.kind !== "recorded") {
          setFailure({ kind: r.kind, code: "code" in r ? r.code : null });
          if (r.kind === "result_unknown")
            setRetry(() => () => {
              void stopQuestion(questionId, key);
            });
        }
      } catch {
        if (generation.current === gen) {
          setFailure({ kind: "result_unknown", code: null });
          setRetry(() => () => {
            void stopQuestion(questionId, key);
          });
        }
      } finally {
        if (generation.current === gen) {
          busy.current = false;
          setPending(false);
        }
      }
    },
    [client],
  );
  return {
    conversationId,
    completed,
    questions,
    pending,
    failure,
    connecting,
    retry,
    ask,
    quick,
    report,
    open,
    stop,
    reset,
  };
}
