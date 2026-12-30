"use client";
import { useCallback, useRef, useState } from "react";
import { useT } from "@/lib/i18n/provider";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { DecisionInput } from "@/lib/studio-client";
import { useWritable } from "@/components/async-state";
import {
  Dialog,
  DialogTrigger,
  DialogContent,
  DialogTitle,
  DialogDescription,
  DialogClose,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { SimulatedBadge } from "@/components/simulated-badge";
import { CommandFeedback, type Feedback } from "./command-feedback";
import type { ReviewData } from "./evidence";
import { mergeReasonText } from "../runs/merge-status";
import { useLocale } from "@/lib/i18n/provider";
type CloseInput = Omit<DecisionInput, "decision" | "gate"> & { gate: "pr"; reason: string };
export function ClosePr({
  review,
  disabled,
  onRecorded,
}: {
  review: ReviewData;
  disabled: boolean;
  onRecorded(): void;
}) {
  const t = useT();
  const { locale } = useLocale();
  const { client, refresh } = useStudio();
  const writable = useWritable();
  const [reason, setReason] = useState("");
  const [error, setError] = useState(false);
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<Feedback>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const lock = useRef(false);
  const intent = useRef<Omit<CloseInput, "idempotencyKey"> | null>(null);
  const send = useCallback(
    (input: CloseInput) => {
      if (!client) throw new Error("client_unavailable");
      return client.closePr(input, input.reason);
    },
    [client],
  );
  const close = useCommandIntent<CloseInput, { requestId: string; revision: number }>(send);
  const locked =
    disabled ||
    review.delivery?.close.state === "intended" ||
    review.delivery?.close.state === "unknown" ||
    !writable ||
    pending ||
    result?.kind === "pending" ||
    result?.kind === "recorded" ||
    result?.kind === "conflict" ||
    result?.kind === "stale" ||
    result?.kind === "precondition_required" ||
    result?.kind === "unknown";
  async function submit(input: Omit<CloseInput, "idempotencyKey">) {
    if (lock.current) return;
    lock.current = true;
    setPending(true);
    intent.current = input;
    try {
      const value = await close(input);
      setResult(value);
      if (value.kind === "recorded") onRecorded();
    } catch {
      setResult({ kind: "unknown" });
    } finally {
      lock.current = false;
      setPending(false);
    }
  }
  function confirm() {
    if (!reason.trim()) {
      setError(true);
      field.current?.focus();
      return;
    }
    if (locked) return;
    void submit({
      projectId: review.gate.projectId,
      requestId: review.gate.requestId,
      gateRunId: review.gate.gateRunId,
      gate: "pr",
      revision: review.gate.revision,
      etag: review.gate.etag,
      digest: review.gate.digest,
      reason,
    });
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      {review.delivery?.close.state === "intended" && <p role="status">{t("approvals.closingOnGithub")}</p>}
      {review.delivery?.close.state === "unknown" && <p role="status">{t("approvals.closeUnknown")}</p>}
      {review.delivery?.close.state === "failed" && review.delivery.close.code && (
        <p role="alert">
          {t("approvals.closeRefused", { reason: mergeReasonText(review.delivery.close.code, locale) })}
        </p>
      )}
      <Dialog>
        <DialogTrigger asChild>
          <Button variant="destructive" disabled={locked}>
            {t("approvals.closePr")}
          </Button>
        </DialogTrigger>
        <DialogContent>
          <DialogTitle>
            {t("approvals.closePr")} · {review.request.data.key}
          </DialogTitle>
          <DialogDescription>
            {t("approvals.closeDescription", { request: review.request.data.key })}
          </DialogDescription>
          <div className="my-4 space-y-3">
            <label htmlFor="close-reason">{t("approvals.reason")}</label>
            <Textarea
              className="block w-full"
              id="close-reason"
              ref={field}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              disabled={pending}
              aria-invalid={error}
              aria-describedby={error ? "close-reason-error" : undefined}
            />
            {disabled && (
              <p role="alert" className="text-warning">
                {t("approvals.stale")}
              </p>
            )}
            {error && (
              <p id="close-reason-error" className="text-danger">
                {t("approvals.reasonRequired")}
              </p>
            )}
            <CommandFeedback
              result={result}
              onRetry={() => {
                if (intent.current) void submit(intent.current);
              }}
              onCheck={() => {
                if (result?.kind === "pending" && client)
                  void client
                    .getCommandStatus(result.statusUrl)
                    .then((value) => {
                      setResult(value);
                      if (value.kind === "recorded") onRecorded();
                    })
                    .catch(() => setResult({ kind: "unknown" }));
                else void refresh();
              }}
            />
            {result?.kind === "recorded" && <p>{t("approvals.closeRecorded")}</p>}
            <div className="flex flex-wrap items-center gap-3">
              <DialogClose asChild>
                <Button variant="outline" disabled={pending}>
                  {t("approvals.cancel")}
                </Button>
              </DialogClose>
              <Button variant="destructive" disabled={locked} onClick={confirm}>
                {pending ? t("approvals.submitting") : t("approvals.closePr")}
              </Button>
              {(client?.simulation || review.delivery?.mode === "simulated") && <SimulatedBadge />}
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
