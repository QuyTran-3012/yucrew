"use client";
import { Button } from "@/components/ui/button";
import { useEffect, useState } from "react";
import { useT } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";

export function ResetNotice() {
  const { client, snapshot } = useStudio();
  const t = useT();
  const [dismissed, setDismissed] = useState<string | null>(null);
  useEffect(() => {
    if (snapshot?.notice === "reset") client?.acknowledgeNotice?.();
  }, [client, snapshot]);
  const key = snapshot ? `${snapshot.projectId}:${snapshot.streamSeq}` : null;
  if (snapshot?.notice !== "reset" || dismissed === key) return null;
  return (
    <div
      role="status"
      className="mb-4 flex items-center justify-between gap-4 rounded-lg border border-warning bg-warning-surface p-4 text-sm"
    >
      <p>{t("resetNotice")}</p>
      <Button variant="link" type="button" className="underline" onClick={() => setDismissed(key)}>
        {t("dismiss")}
      </Button>
    </div>
  );
}
