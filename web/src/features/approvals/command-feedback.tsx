"use client";
import { EvidenceLink } from "./evidence-link";
import { useStudio } from "@/lib/studio-provider";
import { useRef, useEffect } from "react";
import { useT } from "@/lib/i18n/provider";
import { Button } from "@/components/ui/button";
import type { BlockedReason, CommandResult } from "@/lib/studio-client";
import { sameOriginStatusUrl } from "@/lib/studio-client";
export type Feedback = CommandResult<unknown> | { kind: "unknown" } | null;
export function findingLink(reason: BlockedReason) {
  switch (reason) {
    case "blocking_findings":
      return "#security";
    case "review_required":
      return "#review";
    case "verify_required":
      return "#verify";
    case "browser_qa_required":
      return "#browser-qa";
    case "design_threads_open":
      return "#design-comments";
    case "design_check_required":
      return "#design-check";
    case "merge_protection_required":
      return "#merge-protection";
    default:
      return "#evidence";
  }
}
export function Blockers({ reasons, requestId }: { reasons: readonly BlockedReason[]; requestId?: string }) {
  const t = useT();
  const { snapshot } = useStudio();
  const security = snapshot?.artifacts.findLast(
    (a) => (!requestId || a.data.request_id === requestId) && a.content.kind === "security",
  )?.content;
  const finding =
    security?.kind === "security"
      ? security.value.findings.findIndex(
          (f) => f.status === "open" && (f.severity === "high" || f.severity === "critical"),
        )
      : -1;
  return reasons.length ? (
    <div className="rounded border border-warning bg-warning-surface p-3 text-sm">
      <p>{t("approvals.blocked")}</p>
      <ul className="list-inside list-disc">
        {reasons.map((reason) => (
          <li key={reason}>
            <EvidenceLink
              target={
                reason === "blocking_findings" && finding !== undefined && finding >= 0
                  ? `security-finding-${finding}`
                  : findingLink(reason).slice(1)
              }
            >
              {t(`approvals.block.${reason}`)}
            </EvidenceLink>
            {reason === "blocking_findings" &&
              security?.kind === "security" &&
              security.value.findings.map((finding, index) =>
                finding.status === "open" &&
                (finding.severity === "high" || finding.severity === "critical") ? (
                  <p key={index}>
                    <EvidenceLink target={`security-finding-${index}`}>
                      {finding.rule} · {finding.file}:{finding.line}
                    </EvidenceLink>
                  </p>
                ) : null,
              )}
          </li>
        ))}
      </ul>
    </div>
  ) : null;
}
export function CommandFeedback({
  result,
  onRetry,
  onCheck,
  showFollow = true,
}: {
  result: Feedback;
  onRetry?(): void;
  onCheck?(): void;
  showFollow?: boolean;
}) {
  const t = useT();
  const focus = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (result) focus.current?.focus();
  }, [result]);
  if (!result) return null;
  let statusUrl: string | null = null;
  if (result.kind === "pending" && typeof window !== "undefined") {
    try {
      statusUrl = sameOriginStatusUrl(result.statusUrl, window.location.origin);
    } catch {
      statusUrl = null;
    }
  }
  return (
    <div
      ref={focus}
      tabIndex={-1}
      role="status"
      className="space-y-3 rounded border border-border p-3 text-sm"
    >
      <p>
        {t(
          result.kind === "pending"
            ? "approvals.pendingResult"
            : result.kind === "blocked"
              ? "approvals.blocked"
              : `approvals.${result.kind}`,
        )}
      </p>
      {result.kind === "blocked" && <Blockers reasons={result.reasons} />}
      {result.kind === "unknown" && (
        <>
          <Button variant="outline" onClick={onCheck}>
            {t("approvals.checkAgain")}
          </Button>
          <Button variant="outline" onClick={onRetry}>
            {t("approvals.retryIntent")}
          </Button>
        </>
      )}
      {result.kind === "pending" && showFollow && statusUrl && (
        <a
          href={statusUrl}
          className="text-link underline"
          onClick={(e) => {
            if (onCheck) {
              e.preventDefault();
              onCheck();
            }
          }}
        >
          {t("approvals.follow")}
        </a>
      )}
    </div>
  );
}
