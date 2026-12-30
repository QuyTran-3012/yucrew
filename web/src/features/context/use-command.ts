import { useRef, useState } from "react";
import type { WriteResult } from "@/lib/agent-management";

export type Answer<T> = Exclude<WriteResult<T>, { kind: "result_unknown" }> | { kind: "failed" };
export function useCommand() {
  const [busy, setBusy] = useState(false);
  const [lost, setLost] = useState(false);
  const retry = useRef<(() => Promise<void>) | null>(null);
  async function run<T>(
    command: () => Promise<WriteResult<T>>,
    onAnswer: (a: Answer<T>) => Promise<void> | void,
  ) {
    const execute = async () => {
      setBusy(true);
      try {
        let answer: WriteResult<T> | { kind: "failed" };
        try {
          answer = await command();
        } catch {
          answer = { kind: "failed" };
        }
        if (answer.kind === "result_unknown") {
          retry.current = execute;
          setLost(true);
        } else {
          retry.current = null;
          setLost(false);
          await onAnswer(answer);
        }
      } finally {
        setBusy(false);
      }
    };
    await execute();
  }
  async function resend() {
    await retry.current?.();
  }
  return { busy, lost, run, resend };
}
