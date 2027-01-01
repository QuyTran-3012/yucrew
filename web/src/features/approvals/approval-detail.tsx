"use client";
import { useProjectLink } from "@/lib/use-project-link";
import { useEffect, useState } from "react";
import Link from "next/link";
import { AsyncState } from "@/components/async-state";
import { Sha } from "@/components/sha";
import { PageHeader } from "@/components/page-header";
import { useStudio } from "@/lib/studio-provider";
import { useLocale, useT } from "@/lib/i18n/provider";
import { formatDateTime } from "@/lib/format";
import type { GateView, StudioSnapshot } from "@/lib/studio-client";
import { Conflicts } from "./conflicts";
import { ApprovalFrame } from "./approval-frame";
import { DecisionBar } from "./decision-bar";
import { PlanEvidence } from "./plan-evidence";
import { DesignEvidence } from "./design-evidence";
import { PrEvidence } from "./pr-evidence";
import { PreviousChanges } from "./previous-changes";
import { RevisionChanges } from "./revision-changes";
import { ClosePr } from "./close-pr";
import { PreviewPanel } from "./preview-panel";
import { Section, type ReviewData } from "./evidence";
import { DesignView } from "@/features/system-design/design-view";
import { messages as designMessages } from "@/features/system-design/messages";
import { DesignReviewView } from "@/features/system-design/design-review";
import { systemDesignEvidence } from "./evidence";
import { reviewBlockers } from "./review-blockers";
function view(snapshot: StudioSnapshot, gate: GateView): ReviewData | null {
  const request = snapshot.requests.find((r) => r.data.request_id === gate.requestId);
  return request ? { snapshot, gate, request } : null;
}
export function ApprovalDetail({ id }: { id: string }) {
  useProjectLink();
  const { snapshot, status, refresh, lastSyncedAt } = useStudio();
  const t = useT();
  const gate = snapshot?.gates.find((g) => g.gateRunId === id);
  const data = snapshot && gate ? view(snapshot, gate) : null;
  return (
    <AsyncState status={status} onRetry={refresh} lastSyncedAt={lastSyncedAt}>
      {data ? (
        <Review key={`${id}-${data.gate.projectId}`} initial={data} />
      ) : (
        <div className="space-y-4">
          <PageHeader title={t("approvals.title")} />
          <p>{t("approvals.notFound")}</p>
          <Link className="text-link underline" href="/approvals">
            {t("approvals.back")}
          </Link>
        </div>
      )}
    </AsyncState>
  );
}
function Review({ initial }: { initial: ReviewData }) {
  const { client, snapshot, status, refresh, lastSyncedAt } = useStudio();
  const t = useT();
  const { locale } = useLocale();
  const [review, setReview] = useState(initial);
  const [comment, setComment] = useState("");
  const [comments, setComments] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [recorded, setRecorded] = useState(false);
  const [generation, setGeneration] = useState(0);
  useEffect(() => {
    if (review.gate.gate !== "pr" || !client) return;
    let live = true;
    void client.getDelivery(review.gate.projectId, review.gate.requestId).then(
      (delivery) => {
        if (live) setReview((value) => ({ ...value, delivery }));
      },
      () => {
        if (live) setReview((value) => ({ ...value, delivery: null }));
      },
    );
    return () => {
      live = false;
    };
    // snapshot đổi sau mỗi sự kiện: trạng thái đóng hoặc hợp nhất phải theo kịp.
  }, [client, snapshot, review.gate.gate, review.gate.projectId, review.gate.requestId]);
  const currentGate = snapshot?.gates.find((g) => g.gateRunId === review.gate.gateRunId);
  const latestGate =
    snapshot?.gates.findLast(
      (g) => g.requestId === review.gate.requestId && g.gate === review.gate.gate && g.state === "pending",
    ) ?? currentGate;
  const latest = snapshot && latestGate ? view(snapshot, latestGate) : null;
  const stale =
    !recorded &&
    !!currentGate &&
    (currentGate.etag !== review.gate.etag ||
      currentGate.digest !== review.gate.digest ||
      currentGate.state !== review.gate.state ||
      latestGate?.gateRunId !== review.gate.gateRunId);
  const liveGate = recorded && currentGate ? currentGate : review.gate;
  // Lý do chặn theo snapshot mới nhất: một góp ý vừa mở không đổi digest nhưng phải khóa nút duyệt.
  const reviewed = { ...review, gate: { ...review.gate, blockers: (currentGate ?? review.gate).blockers } };
  const gate: GateView = { ...liveGate, blockers: reviewBlockers(reviewed) };
  const combined = [
    comment,
    ...Object.entries(comments)
      .filter(([, value]) => value.trim())
      .map(([name, value]) => `${name}: ${value}`),
  ]
    .filter(Boolean)
    .join("\n\n");
  async function reviewLatest() {
    if (!client) return;
    try {
      const fresh = await client.snapshot(review.gate.projectId);
      const gate =
        fresh.gates.findLast(
          (g) =>
            g.requestId === review.gate.requestId && g.gate === review.gate.gate && g.state === "pending",
        ) ?? fresh.gates.find((g) => g.gateRunId === review.gate.gateRunId);
      const next = gate ? view(fresh, gate) : null;
      if (next) {
        setReview(next);
        setRecorded(false);
        setGeneration((value) => value + 1);
      }
      await refresh();
    } catch {
      await refresh();
    }
  }
  const disabled = busy || stale || recorded || status !== "ready" || review.gate.state !== "pending";
  const props = {
    review,
    comments,
    onComment: (name: string, value: string) => setComments((previous) => ({ ...previous, [name]: value })),
    disabled,
  };
  const systemDesign = review.gate.gate === "plan" ? systemDesignEvidence(review) : null;
  const receiptGate = recorded ? currentGate : review.gate;
  const preview = review.gate.state === "pending" && !review.gate.closedAt && (
    <PreviewPanel
      projectId={review.gate.projectId}
      requestId={review.gate.requestId}
      available={!disabled && !!currentGate && currentGate.state === "pending" && !currentGate.closedAt}
    />
  );
  return (
    <ApprovalFrame
      review={review}
      changes={!stale && <PreviousChanges review={review} />}
      aside={
        <>
          {receiptGate?.state === "decided" && (
            <Section title={t("approvals.result")}>
              {
                <div className="space-y-3 [&_span.inline-flex]:items-center [&_code]:self-center">
                  <p>
                    {t(receiptGate.decision === "approve" ? "approvals.approved" : "approvals.rejected")} ·{" "}
                    {receiptGate.actor === "owner" ? t("approvals.owner") : t("approvals.noData")}
                  </p>
                  <time dateTime={receiptGate.decidedAt}>
                    {formatDateTime(
                      receiptGate.decidedAt,
                      locale,
                      Intl.DateTimeFormat().resolvedOptions().timeZone,
                    )}
                  </time>
                  {receiptGate.gate !== "pr" && (
                    <p>
                      {t("approvals.revision")} {receiptGate.targetRevision}
                    </p>
                  )}
                  {receiptGate.comment && (
                    <p className="whitespace-pre-wrap">
                      {receiptGate.comment === "library_update_required"
                        ? designMessages[locale].stopped
                        : receiptGate.comment}
                    </p>
                  )}
                </div>
              }
            </Section>
          )}
          {review.request.carryovers
            .filter((c) => c.data.gate === review.gate.gate)
            .map((carry, index) => (
              <Section key={index} title={t("approvals.baseline")}>
                <p>{t("approvals.carryover")}</p>
                <p>
                  {t("approvals.fromBase")}: <Sha value={carry.data.from_base_sha} />
                </p>
                <p>
                  {t("approvals.toBase")}: <Sha value={carry.data.to_base_sha} />
                </p>
              </Section>
            ))}
          {review.gate.gate === "pr" && review.gate.state === "pending" && (
            <ClosePr
              review={review}
              disabled={disabled}
              onRecorded={() => {
                setRecorded(true);
                void refresh();
              }}
            />
          )}
        </>
      }
      decision={
        <div className="sticky bottom-0 z-10 space-y-3">
          {stale && latest && <RevisionChanges before={review} after={latest} />}
          {status === "offline" && (
            <p role="status">
              {t("approvals.offline", {
                time: lastSyncedAt
                  ? new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit" }).format(
                      new Date(lastSyncedAt),
                    )
                  : t("approvals.noData"),
              })}
            </p>
          )}
          <DecisionBar
            key={generation}
            approval={gate}
            review={review}
            sha={
              review.gate.state === "decided"
                ? ((review.gate.gate === "pr"
                    ? review.gate.approval.head_sha
                    : review.gate.approval.base_sha) ?? review.request.baseSha)
                : review.gate.gate === "pr"
                  ? review.request.headSha
                  : (review.request.plans.find((p) => p.data.digest === review.gate.digest)?.data.base_sha ??
                    review.request.baseSha)
            }
            comment={combined}
            onComment={(value) => {
              setComment(value);
              setComments({});
            }}
            stale={stale}
            closePending={
              review.delivery?.close.state === "intended" || review.delivery?.close.state === "unknown"
            }
            onDecide={() => {
              setRecorded(true);
              void refresh();
            }}
            onReviewLatest={() => void reviewLatest()}
            onBusy={setBusy}
          />
        </div>
      }
    >
      {review.gate.gate === "plan" ? (
        <>
          {systemDesign && (
            <DesignView
              locale={locale}
              design={systemDesign.design}
              diagram={
                client
                  ? { client, projectId: review.gate.projectId, artifactId: systemDesign.artifactId }
                  : undefined
              }
            />
          )}
          {systemDesign && (systemDesign.review || review.request.designReview.state === "unreviewed") && (
            <DesignReviewView
              locale={locale}
              design={systemDesign.design}
              review={systemDesign.review}
              repairRoundExhausted={review.request.designReview.leftAfterRepair}
            />
          )}
          <PlanEvidence
            {...props}
            lead={<Conflicts projectId={review.gate.projectId} requestId={review.gate.requestId} />}
          />
        </>
      ) : review.gate.gate === "design" ? (
        <DesignEvidence {...props} lead={preview} />
      ) : (
        <PrEvidence review={recorded && snapshot ? { ...review, snapshot } : review} lead={preview} />
      )}
    </ApprovalFrame>
  );
}
