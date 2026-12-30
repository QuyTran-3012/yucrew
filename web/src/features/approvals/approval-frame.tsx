"use client";
import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { StatusBadge } from "@/components/status-badge";
import { workflowLabel } from "@/lib/registry";
import type { ReactNode } from "react";
import { useT } from "@/lib/i18n/provider";
import { TimeAgo } from "@/components/time-ago";
import { PageHeader } from "@/components/page-header";

import { Sha } from "@/components/sha";
import { Section, artifact, type ReviewData } from "./evidence";
import { BaseCommit } from "@/features/requests/base-commit";
export function ApprovalFrame({
  review,
  children,
  decision,
  aside,
  changes,
}: {
  review: ReviewData;
  children: ReactNode;
  decision: ReactNode;
  aside: ReactNode;
  changes?: ReactNode;
}) {
  const t = useT();

  const { gate, request } = review;
  const pr = artifact(review, "pr");
  const number = pr?.kind === "pr" ? pr.value.number : null;
  const base =
    gate.state === "decided"
      ? gate.approval.base_sha
      : gate.gate === "plan"
        ? request.plans.find((p) => p.data.digest === gate.digest)?.data.base_sha
        : request.baseSha;
  return (
    <div className="space-y-6 [overflow-wrap:anywhere] [&_span.inline-flex]:items-center [&_code]:self-center">
      <Link href="/approvals" className="inline-flex items-center gap-1 text-sm text-muted-foreground">
        <ArrowLeft size={16} aria-hidden="true" /> {t("approvals.back")}
      </Link>
      <PageHeader
        title={`${request.data.key} · ${gate.gate === "pr" ? `${t("approvals.pr")} #${number ?? t("approvals.noData")}` : `${t(`approvals.${gate.gate}`)} v${gate.targetRevision}`}`}
        description={request.title}
      />
      <div className="flex flex-wrap gap-2">
        <span className="rounded bg-secondary px-2 py-1 text-xs">{workflowLabel(request.workflow)}</span>
        <StatusBadge code={gate.state === "pending" ? "waiting_approval" : "completed"} />
      </div>
      {request.description && (
        <p className="line-clamp-3 text-sm text-muted-foreground" title={request.description}>
          {request.description}
        </p>
      )}
      {gate.gate === "plan" && <BaseCommit request={request} sha={base ?? request.baseSha} />}
      <div className="grid min-w-0 items-start gap-6 min-[1200px]:grid-cols-[minmax(0,1.65fr)_minmax(320px,1fr)]">
        <aside
          aria-label={t("approvals.sidebar")}
          className="order-1 grid min-w-0 grid-cols-2 gap-4 min-[1200px]:order-2 min-[1200px]:block min-[1200px]:space-y-5 [&>section:first-child]:col-span-2"
        >
          <Section title={t("approvals.context")}>
            <dl className="grid gap-2 text-sm [&>div]:grid [&>div]:grid-cols-[minmax(90px,1fr)_minmax(0,2fr)] [&>div]:items-baseline [&_dd]:text-right [&_dt]:text-xs [&_dd>span]:items-center [&_dd>span>code]:self-center">
              <div>
                <dt className="text-muted-foreground">{t("approvals.request")}</dt>
                <dd>
                  <Link className="text-link underline" href={`/requests/${request.data.key}`}>
                    {request.data.key}
                  </Link>
                </dd>
              </div>
              <div>
                <dt className="text-muted-foreground">{t("approvals.gate")}</dt>
                <dd>{t(`approvals.${gate.gate}`)}</dd>
              </div>
              {gate.gate !== "pr" && (
                <div>
                  <dt className="text-muted-foreground">{t("approvals.revision")}</dt>
                  <dd>{gate.targetRevision}</dd>
                </div>
              )}
              <div>
                <dt className="text-muted-foreground">{t("approvals.digest")}</dt>
                <dd>
                  <Sha value={gate.digest} />
                </dd>
              </div>
              <div>
                <dt className="text-muted-foreground">{t("approvals.base")}</dt>
                <dd>{base ? <Sha value={base} /> : t("approvals.noData")}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground">{t("approvals.head")}</dt>
                <dd>
                  {gate.state === "decided" ? (
                    gate.approval.head_sha ? (
                      <Sha value={gate.approval.head_sha} />
                    ) : (
                      t("approvals.noData")
                    )
                  ) : (
                    <Sha value={request.headSha} />
                  )}
                </dd>
              </div>
              <div>
                <dt className="text-muted-foreground">{t("approvals.opened")}</dt>
                <dd>
                  <TimeAgo value={gate.openedAt} compact />
                </dd>
              </div>
              {gate.state !== "decided" && (
                <div>
                  <dt className="text-muted-foreground">{t("approvals.result")}</dt>
                  <dd>{t(gate.state === "closed" ? "approvals.closed" : "approvals.pendingState")}</dd>
                </div>
              )}
            </dl>
            <h3 className="text-xs text-muted-foreground">{t("approvals.why")}</h3>
            <p className="text-sm">
              {t(
                gate.gate === "plan"
                  ? "approvals.whyPlan"
                  : gate.gate === "design"
                    ? "approvals.whyDesign"
                    : "approvals.whyPr",
              )}
            </p>
          </Section>
          {aside}
        </aside>
        <div className="order-2 min-w-0 space-y-5 min-[1200px]:order-1">
          {changes}
          <div
            id="evidence"
            role="region"
            tabIndex={0}
            aria-label={t("approvals.evidence")}
            className="space-y-5"
          >
            {children}
          </div>
          {decision}
        </div>
      </div>
    </div>
  );
}
