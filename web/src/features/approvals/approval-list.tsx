"use client";
import Link from "next/link";
import { useState } from "react";
import type { ManagerQuestionList } from "@/lib/manager-work";
import { ChevronRight, FileText, Layers, GitPullRequest, AlertTriangle } from "lucide-react";
import { IconTile } from "@/components/icon-tile";
import { AsyncState } from "@/components/async-state";
import { PageHeader } from "@/components/page-header";

import { TimeAgo } from "@/components/time-ago";
import { useStudio } from "@/lib/studio-provider";
import { useT } from "@/lib/i18n/provider";
import type { GateView } from "@/lib/studio-client";
import { Section } from "./evidence";
import { QuestionCard } from "@/features/runs/question-card";
import { useManagerQuestions } from "@/lib/use-manager-questions";
import { useLocale } from "@/lib/i18n/provider";
export function ApprovalList({ filter }: { filter: string | null }) {
  const { snapshot, status, refresh, lastSyncedAt, client } = useStudio();
  const questions = useManagerQuestions();
  const [answeredItems, setAnsweredItems] = useState<ManagerQuestionList["items"]>([]);
  const displayedQuestions = [
    ...questions.filter(
      (item) =>
        !answeredItems.some(
          (answered) => answered.projectId === item.projectId && answered.question.id === item.question.id,
        ),
    ),
    ...answeredItems,
  ];
  const { locale } = useLocale();
  const t = useT();
  const valid = filter === null || filter === "plan" || filter === "design" || filter === "pr";
  function gates(items: GateView[]) {
    return items.length ? (
      <ul className="divide-y divide-border">
        {items.map((g) => {
          const pr = snapshot?.artifacts.findLast(
            (a) =>
              a.data.request_id === g.requestId && a.content.kind === "pr" && a.data.created_at <= g.openedAt,
          )?.content;
          const r = snapshot?.requests.find((r) => r.data.request_id === g.requestId);
          return (
            <li key={g.gateRunId}>
              <Link
                href={`/approvals/${encodeURIComponent(g.gateRunId)}`}
                className="flex min-w-0 items-center gap-3 rounded-[10px] py-4 hover:bg-secondary"
              >
                <IconTile
                  icon={g.gate === "plan" ? FileText : g.gate === "design" ? Layers : GitPullRequest}
                  tone={g.gate === "plan" ? "brand" : g.gate === "design" ? "info" : "success"}
                />
                <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                  <span className="block text-sm font-semibold">
                    {t(`approvals.${g.gate}`)} · {r?.data.key}
                    {g.gate === "pr" && ` #${pr?.kind === "pr" ? pr.value.number : t("approvals.noData")}`}
                  </span>
                  <span className="block text-xs text-muted-foreground">
                    {g.gate !== "pr" && `v${g.targetRevision} · `}
                    {r?.title}
                    {g.state !== "pending" && (
                      <>
                        {" "}
                        ·{" "}
                        {t(
                          g.state === "closed"
                            ? "approvals.closed"
                            : g.decision === "approve"
                              ? "approvals.approved"
                              : "approvals.rejected",
                        )}
                      </>
                    )}
                  </span>
                </span>
                <span className="text-muted-foreground">
                  <TimeAgo value={g.openedAt} compact />
                </span>
                <ChevronRight size={18} aria-hidden="true" />
              </Link>
            </li>
          );
        })}
      </ul>
    ) : (
      <p>{t("approvals.none")}</p>
    );
  }
  const all = snapshot?.gates.filter((g) => !filter || g.gate === filter) ?? [];
  const pending = all.filter((g) => g.state === "pending" && !g.closedAt);
  return (
    <div className="space-y-6">
      <PageHeader title={t("approvals.title")} description={t("approvals.description")} />
      <nav aria-label={t("approvals.gate")} className="flex flex-wrap gap-1 rounded-[10px] bg-secondary p-1">
        {[null, "plan", "design", "pr"].map((f) => (
          <Link
            key={f ?? "all"}
            aria-current={filter === f ? "page" : undefined}
            className="rounded-[10px] px-4 py-2 text-sm text-muted-foreground aria-[current=page]:bg-selected aria-[current=page]:text-foreground"
            href={f ? `/approvals?gate=${f}` : "/approvals"}
          >
            {t(f === "plan" || f === "design" || f === "pr" ? `approvals.${f}` : "approvals.all")}
          </Link>
        ))}
      </nav>
      <AsyncState status={status} onRetry={refresh} lastSyncedAt={lastSyncedAt}>
        {valid ? (
          <>
            <Section
              title={t("approvals.pending")}
              action={
                <span className="rounded-md bg-warning-surface px-2 py-1 text-xs text-warning">
                  {t("approvals.pendingCount", {
                    count: pending.length + (filter === null ? questions.length : 0),
                  })}
                </span>
              }
            >
              {filter === null &&
                displayedQuestions.map((item) => (
                  <div key={`${item.projectId}:${item.question.id}`} className="space-y-3">
                    <Link
                      href={`/runs/${encodeURIComponent(item.requestKey)}?project=${encodeURIComponent(item.projectId)}`}
                      className="block text-link underline"
                    >
                      {locale === "vi" ? "Xem run" : "View run"} · {item.requestKey} · {item.title} ·{" "}
                      {item.projectName}
                    </Link>
                    <QuestionCard
                      question={item.question}
                      onUnavailable={() => setAnsweredItems((items) => [...items, item])}
                      onRecorded={(answer) =>
                        setAnsweredItems((items) => [
                          ...items,
                          { ...item, question: { ...item.question, answered: answer } },
                        ])
                      }
                      projectId={item.projectId}
                      requestId={item.requestId}
                      sendAnswer={status === "ready" ? client?.answerManagerQuestion : undefined}
                      refreshQuestion={async () =>
                        (await client?.managerWork({ projectId: item.projectId, requestId: item.requestId }))
                          ?.question ?? null
                      }
                    />
                  </div>
                ))}
              {(pending.length > 0 || filter !== null || displayedQuestions.length === 0) &&
                gates(pending.sort((a, b) => a.openedAt.localeCompare(b.openedAt)))}
            </Section>
            <Section title={t("approvals.issues")}>
              <ul className="space-y-3">
                {snapshot?.requests
                  .filter(
                    (r) =>
                      r.data.status === "failed" ||
                      snapshot.gates.some(
                        (g) =>
                          g.requestId === r.data.request_id && g.state === "pending" && g.blockers.length,
                      ),
                  )
                  .map((r) => {
                    const security = snapshot.artifacts.findLast(
                      (a) => a.data.request_id === r.data.request_id && a.content.kind === "security",
                    );
                    const findings =
                      security?.content.kind === "security"
                        ? security.content.value.findings.filter((f) => f.status === "open")
                        : [];
                    const severity = (["critical", "high", "medium", "low"] as const).find((level) =>
                      findings.some((f) => f.severity === level),
                    );
                    return (
                      <li key={r.data.key}>
                        <Link
                          className="block rounded-[10px] border border-danger bg-danger-surface p-3 text-sm text-danger"
                          href={`/requests/${r.data.key}`}
                        >
                          <span className="flex items-center gap-2">
                            <AlertTriangle size={18} aria-hidden="true" />
                            <strong>
                              {t(severity ? "approvals.securityBlock" : "approvals.failedIssue")}
                            </strong>
                            {severity && (
                              <span className="rounded-md border border-danger px-2 py-0.5 text-xs">
                                {t(`approvals.${severity}`)}
                              </span>
                            )}
                            <ChevronRight size={18} aria-hidden="true" className="ml-auto" />
                          </span>
                          <span className="mt-1 block text-xs">
                            {r.data.key} · {r.title}
                          </span>
                        </Link>
                      </li>
                    );
                  })}
              </ul>
            </Section>
            <Section title={t("approvals.history")}>
              {gates(
                all
                  .filter((g) => g.state !== "pending" || !!g.closedAt)
                  .sort((a, b) => b.openedAt.localeCompare(a.openedAt)),
              )}
            </Section>
          </>
        ) : (
          <p>
            {t("approvals.notFound")}{" "}
            <Link href="/approvals" className="text-link underline">
              {t("approvals.back")}
            </Link>
          </p>
        )}
      </AsyncState>
    </div>
  );
}
