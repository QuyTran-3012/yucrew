"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import type { RequestView, UsageBudget } from "@/lib/studio-client";
import { useStudio } from "@/lib/studio-provider";

export function useRequestBudget(request: RequestView) {
  const { client, projectId, snapshot } = useStudio();
  const id = request.data.request_id;
  const [result, setResult] = useState<{ projectId: string; id: string; budget: UsageBudget } | null>(null);
  const [reloadCount, setReloadCount] = useState(0);
  const lastFetch = useRef(0);
  const sequence = useRef(0);
  const reload = useCallback(() => setReloadCount((n) => n + 1), []);

  useEffect(() => {
    let active = true;
    const fetchBudget = () => {
      const current = ++sequence.current;
      lastFetch.current = Date.now();
      client?.budget(projectId, id).then(
        (budget) => {
          if (active && current === sequence.current) {
            setResult({ projectId, id, budget });
          }
        },
        () => {
          if (active && current === sequence.current) {
            setResult(null);
          }
        },
      );
    };
    fetchBudget();
    return () => {
      active = false;
    };
  }, [client, projectId, id, request.revision, reloadCount]);

  useEffect(() => {
    if (!snapshot) return;
    const timer = window.setTimeout(reload, Math.max(0, 5000 - (Date.now() - lastFetch.current)));
    return () => window.clearTimeout(timer);
  }, [snapshot, reload]);

  return {
    budget: result?.projectId === projectId && result.id === id ? result.budget : null,
    reload,
  };
}
