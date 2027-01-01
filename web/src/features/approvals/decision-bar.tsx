"use client";
import Link from "next/link";
import { artifact, systemDesignEvidence, type ReviewData } from "./evidence";
import { useCallback, useEffect, useRef, useState } from "react";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { DecisionInput, GateView } from "@/lib/studio-client";
import { OutsideStackChoice, type OutsideStackDecision } from "@/features/system-design/outside-stack-choice";
import { messages as designMessages } from "@/features/system-design/messages";
import { DesignReturn, type DesignReturnTarget } from "@/features/system-design/design-return";
import { useLocale, useT } from "@/lib/i18n/provider";
import { useWritable } from "@/components/async-state";
import { shortSha } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { SimulatedBadge } from "@/components/simulated-badge";
import { Blockers, CommandFeedback, type Feedback } from "./command-feedback";
export function DecisionBar({
  approval,
  review,
  sha,
  comment,
  onComment,
  stale,
  onDecide,
  onReviewLatest,
  onBusy,
  closePending,
}: {
  approval: GateView;
  review: ReviewData;
  sha: string | null;
  comment: string;
  onComment(value: string): void;
  stale: boolean;
  onDecide(): void;
  onReviewLatest(): void;
  onBusy(value: boolean): void;
  closePending: boolean;
}) {
  const { client, refresh, snapshot } = useStudio();
  const pr = artifact(review, "pr");
  const merged =
    snapshot?.requests.find((r) => r.data.request_id === approval.requestId)?.merge?.state === "merged";
  const number = pr?.kind === "pr" ? pr.value.number : null;
  const writable = useWritable();
  const t = useT();
  const { locale } = useLocale();
  const hasSystemDesign = approval.gate === "plan" && !!systemDesignEvidence(review);
  const [outsideChoice, setOutsideChoice] = useState<OutsideStackDecision | null>(null);
  const [replacement, setReplacement] = useState("");
  const outsideStacks = approval.outsideStacks ?? [];
  const dm = designMessages[locale];
  const [returning, setReturning] = useState(false);
  const [target, setTarget] = useState<DesignReturnTarget>("design");
  const [reason, setReason] = useState("");
  const [result, setResult] = useState<Feedback>(null);
  const [pending, setPending] = useState(false);
  const [slow, setSlow] = useState(false);
  const [decision, setDecision] = useState<DecisionInput["decision"] | null>(null);
  const [focused, setFocused] = useState(false);
  const [error, setError] = useState(false);
  const field = useRef<HTMLTextAreaElement>(null);
  const busy = useRef(false);
  const lastIntent = useRef<Omit<DecisionInput, "idempotencyKey"> | null>(null);
  const send = useCallback(
    (input: DecisionInput) => {
      if (!client) throw new Error("client_unavailable");
      return client.decide(input);
    },
    [client],
  );
  const decide = useCommandIntent<DecisionInput, { decisionId: string }>(send);
  useEffect(() => {
    if (!pending && result?.kind !== "pending") return;
    const timer = setTimeout(() => setSlow(true), 10000);
    return () => clearTimeout(timer);
  }, [pending, result]);
  const locked =
    closePending ||
    stale ||
    !writable ||
    pending ||
    approval.state !== "pending" ||
    result?.kind === "pending" ||
    result?.kind === "recorded" ||
    result?.kind === "conflict" ||
    result?.kind === "stale" ||
    result?.kind === "precondition_required" ||
    result?.kind === "unknown";
  async function submit(input: Omit<DecisionInput, "idempotencyKey">) {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    onBusy(true);
    setSlow(false);
    lastIntent.current = input;
    setDecision(input.decision);
    try {
      const value = await decide(input);
      setResult(value);
      if (value.kind === "recorded") onDecide();
      if (value.kind === "stale" || value.kind === "precondition_required") await refresh();
    } catch {
      setResult({ kind: "unknown" });
    } finally {
      busy.current = false;
      setPending(false);
      onBusy(false);
    }
  }
  function choose(
    decision: DecisionInput["decision"],
    returnTarget?: DesignReturnTarget,
    returnReason?: string,
  ) {
    if (locked) return;
    if (decision === "request_changes" && !returnReason && !comment.trim()) {
      setError(true);
      field.current?.focus();
      return;
    }
    setError(false);
    void submit({
      projectId: approval.projectId,
      requestId: approval.requestId,
      gateRunId: approval.gateRunId,
      gate: approval.gate,
      revision: approval.revision,
      etag: approval.etag,
      digest: approval.digest,
      decision,
      ...(decision === "approve" && outsideStacks.length && outsideChoice
        ? {
            outsideStackChoice: outsideChoice,
            ...(outsideChoice === "change" ? { stackReplacement: replacement.trim() } : {}),
          }
        : {}),
      ...(returnReason ? { comment: returnReason, revise: returnTarget } : comment.trim() ? { comment } : {}),
    });
  }
  const blockers = [
    ...new Set([...approval.blockers, ...(result?.kind === "blocked" ? result.reasons : [])]),
  ];
  const reload =
    stale ||
    result?.kind === "conflict" ||
    result?.kind === "stale" ||
    result?.kind === "precondition_required";
  return (
    <section
      aria-label={t("approvals.context")}
      className="sticky bottom-3 z-10 space-y-2 rounded-[14px] border border-input bg-card p-3 shadow-overlay [&_code]:self-center [&_span.inline-flex]:items-center"
    >
      {approval.state === "pending" && outsideStacks.length > 0 && (
        <div className="space-y-3">
          <OutsideStackChoice
            locale={locale}
            value={outsideChoice}
            onChange={setOutsideChoice}
            canImportLibrary={approval.canImportLibrary}
            disabled={locked}
            packageName={outsideStacks.map((item) => `${item.name} ${item.version}`).join(", ")}
          />
          {outsideChoice === "change" && (
            <label className="block space-y-2 text-sm">
              <span>{dm.replacement}</span>
              <Textarea
                value={replacement}
                maxLength={600}
                disabled={locked}
                onChange={(e) => setReplacement(e.target.value)}
              />
            </label>
          )}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
          <span>
            {t(`approvals.${approval.gate}`)}{" "}
            {approval.gate === "pr" ? `#${number ?? t("approvals.noData")}` : `v${approval.targetRevision}`}
          </span>
          <span className="inline-flex items-center gap-2">
            {sha ? <code>{shortSha(sha)}</code> : <span aria-label={t("noData")}>—</span>}
          </span>
        </div>
        {approval.state === "pending" && result?.kind !== "recorded" ? (
          <>
            <div className="flex min-w-0 flex-1 basis-60 flex-wrap items-end gap-3">
              <div className="min-w-24 flex-1">
                <label htmlFor="approval-comment" className="sr-only">
                  {t("approvals.comment")}
                </label>
                <Textarea
                  rows={1}
                  placeholder={t("approvals.comment")}
                  onFocus={() => setFocused(true)}
                  onBlur={() => setFocused(false)}
                  ref={field}
                  id="approval-comment"
                  value={comment}
                  disabled={pending || result?.kind === "pending"}
                  aria-invalid={error}
                  aria-describedby={error ? "approval-comment-error" : undefined}
                  onChange={(e) => {
                    setError(false);
                    onComment(e.target.value);
                  }}
                  className={`block w-full field-sizing-content max-h-[calc(6lh+1rem)] resize-y py-2 ${focused ? "min-h-20" : ""}`}
                />
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  variant="outline"
                  disabled={locked}
                  onClick={() => (hasSystemDesign ? setReturning(true) : choose("request_changes"))}
                >
                  {pending ? t("approvals.submitting") : t("approvals.requestChanges")}
                </Button>
                <Button
                  disabled={
                    locked ||
                    blockers.length > 0 ||
                    (outsideStacks.length > 0 &&
                      (!outsideChoice || (outsideChoice === "change" && !replacement.trim())))
                  }
                  onClick={() => choose("approve")}
                >
                  {outsideStacks.length && outsideChoice === "change"
                    ? dm.confirmReturn
                    : outsideStacks.length && outsideChoice === "wait"
                      ? dm.stopRequest
                      : pending
                        ? t("approvals.submitting")
                        : approval.gate === "pr"
                          ? t("approvals.approvePr", { number: number ?? t("approvals.noData") })
                          : t("approvals.approve", {
                              object: t(
                                approval.gate === "plan"
                                  ? "approvals.objectPlan"
                                  : approval.gate === "design"
                                    ? "approvals.objectDesign"
                                    : "approvals.objectPr",
                              ),
                              revision: approval.targetRevision,
                            })}
                </Button>
                {review.delivery?.mode !== "real" && (client?.simulation || snapshot?.simulated) && (
                  <SimulatedBadge />
                )}
              </div>
            </div>
            {error && (
              <p id="approval-comment-error" className="text-sm text-danger">
                {t("approvals.commentRequired")}
              </p>
            )}
            <Blockers reasons={blockers} requestId={approval.requestId} />
          </>
        ) : (
          <p>
            {t(
              approval.state === "closed"
                ? "approvals.closed"
                : approval.state === "decided" && approval.decision === "request_changes"
                  ? "approvals.rejected"
                  : "approvals.approved",
            )}
          </p>
        )}
      </div>
      {returning && !locked && (
        <div className="space-y-2">
          <DesignReturn
            locale={locale}
            value={target}
            reason={reason}
            onChange={setTarget}
            onReasonChange={setReason}
            onSubmit={(value, text) => choose("request_changes", value, text)}
          />
          <Button variant="ghost" onClick={() => setReturning(false)}>
            {locale === "vi" ? "Hủy" : "Cancel"}
          </Button>
        </div>
      )}
      {(result?.kind === "recorded" || approval.state === "decided") && (
        <div className="space-y-2 text-sm">
          <p>
            {outsideChoice === "wait"
              ? dm.stopped
              : outsideChoice === "change"
                ? dm.reviseDesignEffect
                : t(
                    (approval.state === "decided" ? approval.decision : decision) === "request_changes"
                      ? approval.gate === "plan"
                        ? "approvals.nextPlan"
                        : approval.gate === "design"
                          ? "approvals.nextDesign"
                          : "approvals.nextPr"
                      : approval.gate === "pr"
                        ? merged
                          ? "approvals.merged"
                          : "approvals.nextGithub"
                        : approval.gate === "design"
                          ? "approvals.nextImplement"
                          : ["small-change", "scaffold"].includes(review.request.workflow)
                            ? "approvals.nextImplement"
                            : "approvals.nextDesignReady",
                  )}
          </p>
          <Link href={`/runs/${review.request.data.key}`} className="text-link underline">
            {t("approvals.trace")}
          </Link>
          {snapshot?.gates
            .filter(
              (g) =>
                g.requestId === approval.requestId &&
                g.state === "pending" &&
                !g.closedAt &&
                g.gateRunId !== approval.gateRunId,
            )
            .map((g) => (
              <Link
                key={g.gateRunId}
                href={`/approvals/${encodeURIComponent(g.gateRunId)}`}
                className="ml-3 text-link underline"
              >
                {t("approvals.nextApproval")}
              </Link>
            ))}
        </div>
      )}
      {stale && (
        <p role="alert" className="text-sm text-warning">
          {t("approvals.stale")}
        </p>
      )}
      {reload && (
        <Button
          variant="outline"
          disabled={pending}
          onClick={() => {
            setResult(null);
            onReviewLatest();
          }}
        >
          {t("approvals.reviewLatest")}
        </Button>
      )}
      <CommandFeedback
        result={result}
        showFollow={slow}
        onRetry={() => {
          if (lastIntent.current) void submit(lastIntent.current);
        }}
        onCheck={() => {
          if (result?.kind === "pending" && client)
            void client
              .getCommandStatus(result.statusUrl)
              .then((value) => {
                setResult(value);
                if (value.kind === "recorded") onDecide();
              })
              .catch(() => setResult({ kind: "unknown" }));
          else void refresh();
        }}
      />
      {pending && slow && (
        <a
          href={`?follow=${encodeURIComponent(approval.gateRunId)}`}
          className="text-sm text-link underline"
          onClick={(e) => {
            e.preventDefault();
            void refresh();
          }}
        >
          {t("approvals.follow")}
        </a>
      )}
    </section>
  );
}
