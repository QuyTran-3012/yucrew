import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import type { components } from "@/generated/api";
import { formatDateTime } from "@/lib/format";
import { activationMessages, validReason } from "./activation-messages";
type Item = components["schemas"]["aegisflow__context__agent_activation__HistoryItem"];
type Result = { done: boolean; ask?: "edits" | "evaluation"; problem?: string };
type Props = {
  items: Item[];
  currentVersion: string | null;
  hasMore: boolean;
  disabled: boolean;
  moreDisabled?: boolean;
  locale: "en" | "vi";
  onMore: () => void;
  onRollback: (input: { version: string; reason: string }) => Promise<Result>;
  onUseInstalled: (input: {
    reason: string;
    discardEdits: boolean;
    confirmUnevaluated: boolean;
  }) => Promise<Result>;
  lost?: boolean;
  onResend?: () => void;
  onCancel?: () => void;
  outcome?: Result | null;
};
export function RegistryHistory({
  items,
  currentVersion,
  hasMore,
  disabled,
  moreDisabled = disabled,
  locale,
  onMore,
  onRollback,
  onUseInstalled,
  lost = false,
  onResend,
  onCancel,
  outcome,
}: Props) {
  const m = activationMessages[locale];
  const [target, setTarget] = useState<string | null>(null);
  const [installed, setInstalled] = useState(false);
  const [reason, setReason] = useState("");
  const [discard, setDiscard] = useState(false);
  const [evaluation, setEvaluation] = useState(false);
  const [askedEdits, setAskedEdits] = useState(false);
  const [askedEvaluation, setAskedEvaluation] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    if (!outcome) return;
    let live = true;
    void Promise.resolve().then(() => {
      if (!live) return;
      if (outcome.done) {
        setTarget(null);
        setInstalled(false);
      }
      if (outcome.ask === "edits") setAskedEdits(true);
      if (outcome.ask === "evaluation") setAskedEvaluation(true);
      setProblem(outcome.problem ?? null);
    });
    return () => {
      live = false;
    };
  }, [outcome]);
  const open = (version: string | null, useInstalled: boolean) => {
    setReason("");
    setAskedEdits(false);
    setAskedEvaluation(false);
    setProblem(null);
    setDiscard(false);
    setEvaluation(false);
    setTarget(version);
    setInstalled(useInstalled);
  };
  const close = () => {
    setTarget(null);
    setInstalled(false);
    onCancel?.();
  };
  return (
    <Card className="space-y-4 p-5">
      <h3 className="text-lg font-semibold">{m.history}</h3>
      {items.length === 0 ? (
        <p>{m.empty}</p>
      ) : (
        <div role="region" aria-label={m.history} tabIndex={0} className="overflow-x-auto">
          <Table className="[&_td]:px-3 [&_td]:py-2 [&_td]:whitespace-nowrap [&_th]:px-3 [&_th]:text-left [&_th]:whitespace-nowrap">
            <thead>
              <TableRow>
                {[
                  m.revision,
                  m.version,
                  m.library,
                  m.action,
                  m.actor,
                  m.date,
                  m.evaluation,
                  m.reason,
                  m.rollback,
                ].map((label) => (
                  <TableHead key={label}>{label}</TableHead>
                ))}
              </TableRow>
            </thead>
            <tbody>
              {items.map((item) => (
                <TableRow key={item.revision}>
                  <TableCell>{item.revision}</TableCell>
                  <TableCell>{item.version.slice(0, 12)}</TableCell>
                  <TableCell>{item.libraryVersion ?? m.noLibrary}</TableCell>
                  <TableCell>
                    {item.action === "activate"
                      ? locale === "vi"
                        ? "Đã duyệt"
                        : "Approved"
                      : item.action === "rollback"
                        ? locale === "vi"
                          ? "Đã quay lại"
                          : "Rolled back"
                        : item.action}
                  </TableCell>
                  <TableCell>{item.actorName}</TableCell>
                  <TableCell>
                    {formatDateTime(item.time, locale, Intl.DateTimeFormat().resolvedOptions().timeZone)}
                  </TableCell>
                  <TableCell>
                    {item.unevaluated === null ? m.missing : item.unevaluated ? m.unevaluated : m.evaluated}
                  </TableCell>
                  <TableCell className="min-w-60 !whitespace-normal">{item.reason}</TableCell>
                  <TableCell>
                    {item.libraryRevoked ? (
                      m.libraryRevoked
                    ) : item.version === currentVersion ? (
                      <Badge>{m.inUse}</Badge>
                    ) : !item.rollbackAvailable ? (
                      m.unavailable
                    ) : (
                      <Button variant="outline" disabled={disabled} onClick={() => open(item.version, false)}>
                        {m.rollback}
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </tbody>
          </Table>
        </div>
      )}
      {hasMore && (
        <Button variant="outline" disabled={moreDisabled} onClick={onMore}>
          {m.more}
        </Button>
      )}{" "}
      <Button variant="outline" disabled={disabled} onClick={() => open(null, true)}>
        {m.installed}
      </Button>
      <Dialog
        open={installed || target !== null}
        onOpenChange={(value) => {
          if (!value) close();
        }}
      >
        <DialogContent className="space-y-4">
          <DialogTitle asChild>
            <h3 className="text-lg font-semibold">{installed ? m.installed : m.rollback}</h3>
          </DialogTitle>
          <DialogDescription>{m.rollbackInfo}</DialogDescription>
          <label className="block space-y-1">
            <span>{m.reason}</span>
            <Textarea
              className="w-full"
              value={reason}
              disabled={disabled || lost}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          {installed && (askedEdits || askedEvaluation) && (
            <>
              {askedEdits && (
                <label className="flex items-center gap-2">
                  <Checkbox
                    disabled={disabled || lost}
                    checked={discard}
                    onChange={(e) => setDiscard(e.target.checked)}
                  />
                  {m.discard}
                </label>
              )}
              {askedEvaluation && (
                <label className="flex items-center gap-2">
                  <Checkbox
                    disabled={disabled || lost}
                    checked={evaluation}
                    onChange={(e) => setEvaluation(e.target.checked)}
                  />
                  {m.installedEval}
                </label>
              )}
            </>
          )}
          {(lost || problem) && (
            <p role="alert">
              {lost
                ? locale === "en"
                  ? "The answer was lost. Send the same command again."
                  : "Mất phản hồi. Hãy gửi lại đúng lệnh này."
                : problem}
            </p>
          )}
          {lost ? (
            <Button disabled={disabled} onClick={onResend}>
              {locale === "en" ? "Send again" : "Gửi lại"}
            </Button>
          ) : (
            <Button
              variant="outline"
              disabled={
                disabled ||
                !validReason(reason) ||
                (askedEdits && !discard) ||
                (askedEvaluation && !evaluation)
              }
              onClick={async () => {
                const result = installed
                  ? await onUseInstalled({ reason, discardEdits: discard, confirmUnevaluated: evaluation })
                  : target
                    ? await onRollback({ version: target, reason })
                    : { done: false };
                if (result.done) close();
                if (result.ask === "edits") setAskedEdits(true);
                if (result.ask === "evaluation") setAskedEvaluation(true);
                setProblem(result.problem ?? null);
              }}
            >
              {installed ? m.installed : m.rollback}
            </Button>
          )}
          <DialogClose asChild>
            <Button variant="outline">{m.cancel}</Button>
          </DialogClose>
        </DialogContent>
      </Dialog>
    </Card>
  );
}
