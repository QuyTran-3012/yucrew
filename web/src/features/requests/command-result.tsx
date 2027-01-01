"use client";
import { versionErrors } from "@/components/agent-version-notice";
import { Button } from "@/components/ui/button";
import { useT } from "@/lib/i18n/provider";
import type { CommandResult } from "@/lib/studio-client";

export function CommandResultMessage({
  result,
  pending,
  follow,
}: {
  result: CommandResult<unknown> | "unknown" | null;
  pending: boolean;
  follow: () => void;
}) {
  const t = useT();
  return (
    <div role="status">
      {result === "unknown" ? (
        t("requests.failed")
      ) : result?.kind === "recorded" ? (
        t("requests.recorded")
      ) : result?.kind === "pending" ? (
        <>
          {t("requests.pending")}{" "}
          <Button variant="link" className="underline" disabled={pending} onClick={follow}>
            {t("requests.follow")}
          </Button>
        </>
      ) : result?.kind === "blocked" && result.reasons.some((reason) => versionErrors.includes(reason)) ? (
        t("agentVersion.unavailable")
      ) : result?.kind === "blocked" ? (
        `${t("requests.blocked")}: ${result.reasons.map((reason) => t(`runs.block.${reason}`)).join(", ")}`
      ) : result?.kind === "conflict" ? (
        t("requests.conflict")
      ) : result?.kind === "stale" ? (
        t("requests.stale")
      ) : result?.kind === "precondition_required" ? (
        t("requests.precondition")
      ) : null}
    </div>
  );
}
