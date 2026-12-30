"use client";
import { useEffect, useState } from "react";
import { useStudio } from "./studio-provider";
import type { ManagerQuestionList } from "./manager-work";

export const managerQuestionsChanged = "aegisflow-manager-questions-changed";
export function useManagerQuestions() {
  const { client, snapshot, projectId } = useStudio();
  const [value, setValue] = useState<{ client: typeof client; items: ManagerQuestionList["items"] }>({
    client: null,
    items: [],
  });
  useEffect(() => {
    let active = true;
    const load = () => {
      if (client)
        void client.managerQuestions().then(
          (result) => {
            if (active)
              setValue({ client, items: result?.items.filter((item) => !item.question.answered) ?? [] });
          },
          () => {},
        );
    };
    load();
    window.addEventListener(managerQuestionsChanged, load);
    return () => {
      active = false;
      window.removeEventListener(managerQuestionsChanged, load);
    };
  }, [client, snapshot, projectId]);
  return value.client === client ? value.items : [];
}
