"use client";
import { useCallback, useRef, useState } from "react";
import type { RepositoryAction } from "@/generated/contracts";
import type { RepositoryResult, RepositoryView, Versioned } from "@/lib/studio-client";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import { useT } from "@/lib/i18n/provider";
import { useWritable } from "@/components/async-state";
import { SimulatedAction } from "@/components/simulated-badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { CommandFeedback } from "./command-result";
type Input = Versioned & { repositoryId: string; action: RepositoryAction };
const labels = {
  "check-access": "repositories.check",
  clone: "repositories.clone",
  sync: "repositories.sync",
  disable: "repositories.disable",
  enable: "repositories.enable",
  archive: "repositories.archive",
} as const;
export function RepositoryActions({
  repository,
  onChange,
}: {
  repository: RepositoryView;
  onChange: () => void;
}) {
  const { client } = useStudio();
  const writable = useWritable();
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<RepositoryResult | null>(null);
  const [submittedRevision, setSubmittedRevision] = useState<number | null>(null);
  const [lastAction, setLastAction] = useState<RepositoryAction | null>(null);
  const [unknown, setUnknown] = useState(false);
  const [confirming, setConfirming] = useState<"disable" | "archive" | null>(null);
  const lastInput = useRef<Omit<Input, "idempotencyKey"> | null>(null);
  const send = useCallback(
    (input: Input) => {
      if (!client) throw new Error("client_unavailable");
      return client.repositoryCommand(input);
    },
    [client],
  );
  const command = useCommandIntent<Input, { repositoryId: string; operationId?: string }, RepositoryResult>(
    send,
  );
  const binding = repository.data;
  const primaryAction =
    binding.status === "disabled"
      ? "enable"
      : binding.permissions.can_read !== true
        ? "check-access"
        : !repository.clonePath || binding.status === "clone_failed"
          ? "clone"
          : "sync";
  const running = ["checking", "cloning", "syncing"].includes(binding.status);
  const locked =
    busy ||
    !writable ||
    running ||
    result?.kind === "stale" ||
    result?.kind === "precondition_required" ||
    result?.kind === "conflict";
  async function act(action: RepositoryAction) {
    if (busy) return;
    const body =
      unknown && lastInput.current
        ? lastInput.current
        : {
            projectId: binding.project_id,
            repositoryId: binding.repository_id,
            revision: binding.revision,
            etag: repository.etag,
            action,
          };
    lastInput.current = body;
    setLastAction(body.action);
    setSubmittedRevision(body.revision);
    setBusy(true);
    setUnknown(false);
    try {
      const response = await command(body);
      setResult(response);
      setConfirming(null);
      onChange();
    } catch {
      setUnknown(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card className="space-y-4 rounded-[14px] p-5">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-base font-semibold">{t("repositories.actions")}</h2>
        <SimulatedAction />
      </div>
      <p className="text-xs text-muted-foreground">
        {t("repositories.revision")}: {binding.revision} · {t("repositories.epoch")}: {binding.epoch}
      </p>
      <div className="flex flex-wrap gap-3">
        {(["check-access", "clone", "sync", "enable"] as const)
          .filter((action) => action !== "enable" || binding.status === "disabled")
          .map((action) => (
            <div key={action} className="flex flex-wrap items-center gap-2">
              <Button
                variant={!confirming && action === primaryAction ? "default" : "outline"}
                disabled={
                  locked ||
                  binding.status === "archived" ||
                  (binding.status === "disabled" && action !== "enable") ||
                  (action === "sync" && (!repository.clonePath || binding.status === "clone_failed"))
                }
                onClick={() => void act(action)}
              >
                {t(busy ? "repositories.busy" : labels[action])}
              </Button>
            </div>
          ))}
      </div>
      <div className="flex flex-wrap gap-3 border-t border-border pt-4">
        {(["disable", "archive"] as const).map((action) => (
          <Dialog
            key={action}
            open={confirming === action}
            onOpenChange={(open) => {
              if (!busy) setConfirming(open ? action : null);
            }}
          >
            <div className="flex flex-wrap items-center gap-2">
              <DialogTrigger asChild>
                <Button
                  variant="outline"
                  disabled={
                    locked ||
                    binding.status === "archived" ||
                    (action === "disable" && binding.status === "disabled")
                  }
                >
                  {t(labels[action])}
                </Button>
              </DialogTrigger>
            </div>
            <DialogContent>
              <DialogTitle className="text-xl font-semibold">{t(labels[action])}</DialogTitle>
              <DialogDescription className="mt-3 text-sm wrap-anywhere">
                {t(action === "disable" ? "repositories.disableHelp" : "repositories.archiveHelp", {
                  repository: binding.url.replace("https://github.com/", ""),
                })}
              </DialogDescription>
              {repository.activeRequestKeys.length ? (
                <ul className="my-4 max-h-48 list-inside list-disc overflow-y-auto text-sm">
                  {repository.activeRequestKeys.map((key) => (
                    <li key={key}>{key}</li>
                  ))}
                </ul>
              ) : (
                <p className="my-4 text-sm text-muted-foreground">{t("repositories.noneRunning")}</p>
              )}
              <div className="flex flex-wrap justify-end gap-2">
                <DialogClose asChild>
                  <Button variant="outline" disabled={busy}>
                    {t("repositories.cancel")}
                  </Button>
                </DialogClose>
                <SimulatedAction />
                <Button disabled={busy || !writable} onClick={() => void act(action)}>
                  {t(
                    busy
                      ? "repositories.busy"
                      : action === "disable"
                        ? "repositories.confirmDisable"
                        : "repositories.confirmArchive",
                  )}
                </Button>
              </div>
            </DialogContent>
          </Dialog>
        ))}
      </div>
      {!repository.clonePath && (
        <p className="text-sm text-muted-foreground">{t("repositories.reason.clone_required")}</p>
      )}
      {unknown && lastAction && (
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" disabled={busy || !writable} onClick={() => void act(lastAction)}>
            {t("repositories.retrySameKey")}
          </Button>
        </div>
      )}
      <CommandFeedback
        result={
          result?.kind === "pending" &&
          !running &&
          submittedRevision !== null &&
          binding.revision > submittedRevision + 1
            ? { kind: "recorded", value: { repositoryId: binding.repository_id } }
            : result
        }
        unknown={unknown}
        onRefresh={() => {
          setResult(null);
          onChange();
        }}
      />
    </Card>
  );
}
