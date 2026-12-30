"use client";
import Link from "next/link";
import { Sparkles, Terminal } from "lucide-react";
import { IconTile } from "@/components/icon-tile";
import { TimeAgo } from "@/components/time-ago";
import { codeLabel } from "@/lib/code-labels";
import { useLocale, useT } from "@/lib/i18n/provider";
import type { StudioSnapshot } from "@/lib/studio-client";

function decisionText(
  { code, cause, action }: StudioSnapshot["managerDecisions"][number],
  t: ReturnType<typeof useT>,
  locale: "en" | "vi",
) {
  if (code === "blocking_findings") return t("overview.decision.blocking_findings");
  if (code === "verification_retry") return t("overview.decision.verification_retry");
  if (code === "approval_carryover") return t("overview.decision.approval_carryover");
  if (code === "usage_partial") return t("overview.decision.usage_partial");
  if (cause === action) return `${codeLabel(action, locale)}.`;
  return `${codeLabel(cause, locale)}: ${codeLabel(action, locale).toLocaleLowerCase(locale)}.`;
}

export function Manager({ snapshot }: { snapshot: StudioSnapshot }) {
  const t = useT();
  const { locale } = useLocale();
  const card = "min-w-0 rounded-[14px] border border-border bg-card p-5";
  const decisions = snapshot.managerDecisions
    .filter((decision) => decision.code !== "route_chosen")
    .sort((a, b) => a.at.localeCompare(b.at))
    .slice(-5)
    .reverse();
  const latest = decisions.slice(0, 2);
  const earlier = decisions.slice(2);
  const decisionTitle = (code: string) => {
    if (code === "blocking_findings") return t("overview.decisionTitle.blocking_findings");
    if (code === "verification_retry") return t("overview.decisionTitle.verification_retry");
    if (code === "approval_carryover") return t("overview.decisionTitle.approval_carryover");
    if (code === "usage_partial") return t("overview.decisionTitle.usage_partial");
    return codeLabel(code, locale);
  };
  const renderDecision = (decision: StudioSnapshot["managerDecisions"][number]) => {
    const request = snapshot.requests.find((item) => item.data.request_id === decision.requestId);
    return (
      <Link
        className="flex min-w-0 gap-3 rounded-lg p-2 no-underline hover:bg-muted"
        href={`/requests/${encodeURIComponent(request?.data.key ?? "")}`}
        key={`${decision.requestId}-${decision.at}`}
      >
        <IconTile icon={decision.code === "verification_retry" ? Terminal : Sparkles} tone="info" size="sm" />
        <span className="min-w-0">
          <span className="block text-sm font-semibold [overflow-wrap:anywhere]">
            {decisionTitle(decision.code)}
          </span>
          <span className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
            <span>{request?.data.key ?? t("overview.noData")}</span>
            <span aria-hidden="true">·</span>
            <span>{t("overview.retriesLeft", { count: decision.remainingRetries })}</span>
            <span aria-hidden="true">·</span>
            <TimeAgo value={decision.at} compact />
          </span>
          <span className="mt-1 block text-xs text-muted-foreground [overflow-wrap:anywhere]">
            {decisionText(decision, t, locale)}
          </span>
        </span>
      </Link>
    );
  };
  return (
    <section className={card}>
      <div className="mb-4 flex items-center gap-3">
        <IconTile icon={Sparkles} tone="brand" />
        <h2 className="text-base font-semibold">{t("manager")}</h2>
      </div>
      {latest.length ? (
        <div className="grid gap-2 sm:grid-cols-2">{latest.map(renderDecision)}</div>
      ) : (
        <p className="text-sm text-muted-foreground">{t("overview.none")}</p>
      )}
      {earlier.length ? (
        <details className="mt-3 border-t border-border pt-3 text-sm">
          <summary className="cursor-pointer text-muted-foreground">
            {t("overview.earlier", { count: earlier.length })}
          </summary>
          <div className="mt-2 grid gap-2">{earlier.map(renderDecision)}</div>
        </details>
      ) : null}
    </section>
  );
}
