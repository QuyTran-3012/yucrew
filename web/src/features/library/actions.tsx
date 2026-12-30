"use client";
import { useRef, useState } from "react";
import type { components } from "@/generated/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Select, SelectField } from "@/components/ui/select";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { LibraryResult } from "@/lib/library";
import { messages } from "./messages";

type Schema = components["schemas"];
type Operation = "import" | "approve" | "withdraw";
type Props = {
  operation: Operation;
  digest: string;
  revision?: number | null;
  etag?: string | null;
  source?: Schema["LibrarySourceView"] | null;
  refresh: () => void;
  trigger?: boolean;
  showTrigger?: boolean;
  currentState?: string;
  close?: () => void;
};
export function LibraryActions({
  operation,
  digest,
  revision,
  etag,
  source,
  refresh,
  trigger = true,
  showTrigger = true,
  currentState,
  close,
}: Props) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = messages[locale];
  const [open, setOpen] = useState(!trigger);
  const [reason, setReason] = useState<"rights" | "outdated">(
    source?.revokedReason === "outdated" ? "rights" : "outdated",
  );
  const [result, setResult] = useState<LibraryResult<Schema["Revocation"] | Schema["Release"]> | null>(null);
  const [error, setError] = useState(false);
  const [pending, setPending] = useState(false);
  const lock = useRef(false);
  const key = useRef(crypto.randomUUID());
  const label =
    operation === "import" ? m.importLibrary : operation === "approve" ? m.approveLibrary : m.withdrawSource;
  const confirm =
    operation === "import" ? m.confirmImport : operation === "approve" ? m.confirmApprove : m.confirmWithdraw;
  function leave() {
    setOpen(false);
    close?.();
  }
  async function send() {
    if (!client || lock.current) return;
    lock.current = true;
    setPending(true);
    setError(false);
    try {
      const answer =
        operation === "import"
          ? await client.libraryImport({ key: key.current, digest })
          : operation === "approve"
            ? await client.libraryApprove({ key: key.current, digest, revision: revision!, etag: etag! })
            : await client.libraryWithdraw({
                key: key.current,
                sourceDigest: digest,
                revision: source?.revokedRevision ?? null,
                reason,
              });
      setResult(answer);
      if (answer.kind === "done" || answer.kind === "stale") refresh();
      // Chưa rõ máy chủ đã nhận chưa thì gửi lại đúng lệnh cũ.
      if (answer.kind !== "done" && answer.kind !== "unavailable") key.current = crypto.randomUUID();
    } catch {
      setError(true);
    } finally {
      lock.current = false;
      setPending(false);
    }
  }
  return (
    <>
      {trigger && showTrigger && (
        <Button
          size="sm"
          onClick={() => {
            setResult(null);
            setError(false);
            key.current = crypto.randomUUID();
            setOpen(true);
          }}
        >
          {label}
        </Button>
      )}
      {open && (
        <Dialog open onOpenChange={(v) => !v && leave()}>
          <DialogContent className="max-h-[90dvh] w-[calc(100vw-2rem)] space-y-3 overflow-y-auto sm:w-full">
            <DialogTitle className="text-lg font-semibold">{label}</DialogTitle>
            <DialogDescription>
              {operation === "import"
                ? m.importNote
                : operation === "approve"
                  ? m.approveNote
                  : m.withdrawNote}
            </DialogDescription>
            {operation === "import" && (
              <p className="break-all">
                {m.digest}: {digest}
              </p>
            )}
            {operation === "withdraw" && (
              <>
                <p className="break-all">
                  {source?.repository ?? m.noData} · {source?.path ?? m.noData} · {digest}
                </p>
                <SelectField label={m.reason} htmlFor="withdraw-reason" layout="stacked">
                  <Select
                    id="withdraw-reason"
                    value={reason}
                    disabled={error || pending || result?.kind === "unavailable" || result?.kind === "done"}
                    onChange={(e) => setReason(e.target.value as "rights" | "outdated")}
                  >
                    {source?.revokedReason !== "outdated" && (
                      <option value="outdated">{m.outdatedReason}</option>
                    )}
                    <option value="rights">{m.rightsReason}</option>
                  </Select>
                </SelectField>
                <p>{reason === "rights" ? m.rightsNote : m.outdatedNote}</p>
              </>
            )}
            {result?.kind === "done" && (
              <div role="status">
                <p>
                  {operation === "import"
                    ? m.importedDone
                    : operation === "approve"
                      ? m.approvedDone
                      : m.withdrawnDone}
                </p>
                {"items" in result.value && (
                  <p>
                    {m.itemsAffected}: {result.value.items} · {m.attemptsAffected}: {result.value.attempts} ·{" "}
                    {m.copiesAffected}: {result.value.copies}
                  </p>
                )}
              </div>
            )}
            {result?.kind === "stale" && (
              <p role="alert">
                {m.staleMessage} {result.currentRevision ?? m.noData} · {m.current}:{" "}
                {currentState ??
                  (source?.revokedReason
                    ? m[source.revokedReason === "rights" ? "rightsReason" : "outdatedReason"]
                    : m.noData)}
              </p>
            )}
            {result?.kind === "refused" && (
              <div role="alert">
                <p>{m[result.code]}</p>
                {"ids" in result && (
                  <ul>
                    {result.ids.map((id) => (
                      <li key={id} className="break-all">
                        {id}
                      </li>
                    ))}
                  </ul>
                )}
                {"folder" in result && result.folder && <p className="break-all">{result.folder}</p>}
              </div>
            )}
            {result?.kind === "not_allowed" && <p role="alert">{m.notAllowed}</p>}
            {result?.kind === "not_found" && <p role="alert">{m.missing}</p>}
            {result?.kind === "unavailable" && <p role="alert">{m.unavailable}</p>}
            {error && <p role="alert">{m.commandError}</p>}
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" onClick={leave}>
                {result?.kind === "done" ? m.close : m.cancel}
              </Button>
              {result?.kind !== "done" && (
                <Button
                  variant={operation === "withdraw" ? "destructive" : "default"}
                  disabled={pending || (operation === "approve" && (!etag || revision == null))}
                  onClick={() => void send()}
                >
                  {pending ? m.sending : confirm}
                </Button>
              )}
            </div>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}
