"use client";
import Link from "next/link";
import { Alert } from "@/components/ui/alert";
import { buttonVariants } from "@/components/ui/button";
import { useT } from "@/lib/i18n/provider";

export const versionErrors = [
  "snapshot_incompatible",
  "snapshot_missing",
  "snapshot_corrupt",
  "snapshot_invalid",
];
export function AgentVersionNotice({ state }: { state: string | null | undefined }) {
  const t = useT();
  if (!state || !versionErrors.includes(state)) return null;
  return (
    <Alert>
      <p>{t("agentVersion.unavailable")}</p>
      <p className="text-xs">{state}</p>
      <Link className={buttonVariants({ variant: "outline", size: "sm" })} href="/workspace/agents">
        {t("agentVersion.review")}
      </Link>
    </Alert>
  );
}
