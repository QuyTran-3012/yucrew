import { useCallback, useEffect, useRef, useState } from "react";
import type { StudioClient } from "@/lib/studio-client";
import type { SystemView } from "@/lib/system";
export function useSystemRefresh(client: StudioClient | null, onUnavailable: () => void) {
  const [view, setView] = useState<SystemView | null>(null);
  const [state, setState] = useState("loading");
  const [old, setOld] = useState<string | null>(null);
  const mounted = useRef(true);
  const last = useRef<SystemView | null>(null);
  const refreshing = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const refresh = useCallback(async () => {
    if (!client || refreshing.current || document.hidden) return 5000;
    refreshing.current = true;
    try {
      const result = await client.system();
      if (result.kind !== "done") {
        onUnavailable();
        last.current = null;
        setView(null);
        setOld(null);
        setState(result.kind);
        return 30000;
      }
      const changed = !last.current || last.current.revision !== result.value.revision;
      last.current = result.value;
      setView(result.value);
      setState("ready");
      setOld(null);
      return changed ? 5000 : 30000;
    } catch {
      setOld((previous) => previous ?? new Date().toISOString());
      setState((current) => (current === "loading" ? "error" : current));
      return 5000;
    } finally {
      refreshing.current = false;
    }
  }, [client, onUnavailable]);
  useEffect(() => {
    let active = true;
    let generation = 0;
    mounted.current = true;
    const tick = async (current: number) => {
      if (refreshing.current) {
        if (active && current === generation && !document.hidden)
          timer.current = setTimeout(() => void tick(current), 100);
        return;
      }
      const delay = await refresh();
      if (active && current === generation && !document.hidden)
        timer.current = setTimeout(() => void tick(current), delay);
    };
    const visible = () => {
      generation++;
      if (timer.current) clearTimeout(timer.current);
      timer.current = null;
      if (!document.hidden) {
        if (refreshing.current) {
          timer.current = setTimeout(() => void tick(generation), 100);
        } else void tick(generation);
      }
    };
    void tick(generation);
    document.addEventListener("visibilitychange", visible);
    return () => {
      active = false;
      mounted.current = false;
      generation++;
      if (timer.current) clearTimeout(timer.current);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [refresh]);
  return { view, state, old, refresh, mounted };
}
