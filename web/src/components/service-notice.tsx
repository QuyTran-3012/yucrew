"use client";
import { useEffect, useState } from "react";
import { useT } from "@/lib/i18n/provider";
import type { ServiceHealth } from "@/lib/studio-client";
import { useStudio } from "@/lib/studio-provider";

export function ServiceNotice() {
  const { client } = useStudio();
  const [health, setHealth] = useState<ServiceHealth | null>(null);
  const t = useT();
  useEffect(() => {
    if (!client) return;
    let active = true;
    let pending = false;
    let refresh = false;
    async function poll() {
      if (!active || document.visibilityState !== "visible") return;
      if (pending) {
        refresh = true;
        return;
      }
      pending = true;
      try {
        const value = await client!.serviceHealth();
        if (active) setHealth(value);
      } catch {
        // Giữ trạng thái đã biết.
      } finally {
        pending = false;
        if (refresh) {
          refresh = false;
          void poll();
        }
      }
    }
    function visible() {
      if (document.visibilityState === "visible") void poll();
    }
    void poll();
    const timer = window.setInterval(() => void poll(), 15000);
    document.addEventListener("visibilitychange", visible);
    return () => {
      active = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [client]);
  if (!health || (health.worker === "ok" && !health.servicePaused)) return null;
  return (
    <div className="mb-4 pr-shell-controls">
      <div role="status" className="rounded-lg border border-warning bg-warning-surface p-4 text-sm">
        {health.worker !== "ok" && <p>{t("workerLost")}</p>}
        {health.servicePaused && <p>{t("servicePaused")}</p>}
      </div>
    </div>
  );
}
