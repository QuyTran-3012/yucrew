"use client";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import type { KnowledgeAction, KnowledgeResult, KnowledgeSeen } from "@/lib/studio-client";
import { short, useMessages, visible } from "./parts";

export type Verb = Exclude<KnowledgeAction["action"], "draft">;
export type Send = (input: DistributiveOmit<KnowledgeAction>) => Promise<KnowledgeResult>;
type DistributiveOmit<T> = T extends unknown ? Omit<T, "idempotencyKey"> : never;
type Outcome = { kind: "stale" | "unknown" | "processing" } | { kind: "refused"; code: string };

export function CommandDialog({
  verb,
  name,
  seen,
  sourceRevision,
  measured,
  noStack,
  command,
  reload,
  close,
}: {
  verb: Verb;
  name: { title: string; number: number };
  seen: Omit<KnowledgeSeen, "idempotencyKey">;
  sourceRevision: number;
  measured: boolean;
  noStack: boolean;
  command: Send;
  reload: () => void;
  close: (recorded: boolean) => void;
}) {
  const { m, why, fill } = useMessages();
  const [reason, setReason] = useState<"rights" | "outdated" | null>(null);
  const [accepted, setAccepted] = useState(false);
  const [incomplete, setIncomplete] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [pending, setPending] = useState(false);
  const lock = useRef(false);
  const [opener] = useState(() => document.activeElement as HTMLElement | null);
  const revoking = verb === "revoke_version" || verb === "revoke_source";
  const unmeasured = verb === "publish" && !measured;
  // Kết quả chưa rõ: gửi lại đúng nội dung cũ, nên không cho đổi lựa chọn.
  const unknown = outcome?.kind === "unknown" || outcome?.kind === "processing";
  const labels = {
    submit: m.submit,
    approve: m.approve,
    publish: m.publish,
    share: m.share,
    revoke_version: m.revokeVersion,
    revoke_source: m.revokeSource,
  };
  const notes = { submit: m.submitNote, approve: m.approveNote, publish: m.publishNote, share: m.shareNote };

  function leave(recorded: boolean) {
    close(recorded);
    if (unknown) reload();
    queueMicrotask(() => opener?.focus());
  }
  async function confirm() {
    if (lock.current) return;
    if ((revoking && !reason) || (unmeasured && !accepted)) {
      setIncomplete(true);
      return;
    }
    lock.current = true;
    setPending(true);
    setIncomplete(false);
    try {
      const input =
        verb === "revoke_version" || verb === "revoke_source"
          ? { ...seen, action: verb, reason: reason! }
          : verb === "publish"
            ? { ...seen, action: verb, sourceRevision, acceptUnmeasured: unmeasured }
            : { ...seen, action: verb };
      const result = await command(input);
      if (result.kind === "recorded") {
        reload();
        leave(true);
        return;
      }
      if (result.kind === "pending") setOutcome({ kind: "processing" });
      else {
        setOutcome(result);
        reload();
      }
    } catch {
      setOutcome({ kind: "unknown" });
    } finally {
      lock.current = false;
      setPending(false);
    }
  }
  return (
    <Dialog open onOpenChange={(open) => !open && leave(false)}>
      <DialogContent className="max-h-[90dvh] w-[calc(100vw-2rem)] space-y-3 overflow-y-auto sm:w-full">
        <DialogTitle className="text-base font-semibold [overflow-wrap:anywhere]">
          {fill(m.dialogTitle, {
            action: labels[verb],
            title: visible(name.title),
            number: name.number,
            digest: short(seen.digest),
          })}
        </DialogTitle>
        <DialogDescription>
          {verb === "revoke_version" || verb === "revoke_source" ? m.reason : notes[verb]}
        </DialogDescription>
        {revoking && (
          <fieldset className="space-y-2">
            <legend className="sr-only">{m.reason}</legend>
            {(["rights", "outdated"] as const).map((value) => (
              <label key={value} className="flex items-start gap-2">
                <input
                  type="radio"
                  name="reason"
                  className="mt-1 accent-primary"
                  checked={reason === value}
                  disabled={unknown}
                  onChange={() => setReason(value)}
                />
                <span>
                  <span className="font-medium">{m[value]}</span>
                  <span className="block text-muted-foreground">
                    {value === "rights" ? m.rightsNote : m.outdatedNote}
                  </span>
                </span>
              </label>
            ))}
          </fieldset>
        )}
        {unmeasured && (
          <label className="flex items-center gap-2">
            <Checkbox
              checked={accepted}
              disabled={unknown}
              onChange={(event) => setAccepted(event.target.checked)}
            />
            {m.notMeasuredConfirm}
          </label>
        )}
        {incomplete && <p role="alert">{revoking ? m.reasonRequired : m.notMeasuredRequired}</p>}
        {outcome?.kind === "stale" && <p role="alert">{m.stale}</p>}
        {outcome?.kind === "unknown" && <p role="alert">{m.unknown}</p>}
        {outcome?.kind === "processing" && <p role="alert">{m.processing}</p>}
        {outcome?.kind === "refused" && (
          <p role="alert">
            {outcome.code === "index_failed" && noStack ? m.noStackIndex : why(outcome.code)}
          </p>
        )}
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" onClick={() => leave(false)}>
            {m.cancel}
          </Button>
          <Button disabled={pending} onClick={() => void confirm()}>
            {pending ? m.sending : unknown ? m.retrySame : m.confirm}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
