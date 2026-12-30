"use client";
import { useCallback, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useWritable } from "@/components/async-state";
import { StatusBadge } from "@/components/status-badge";
import { useT } from "@/lib/i18n/provider";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { PauseAllPreview, PauseAllResult } from "@/lib/studio-client";

export function PauseAll({ projectId }: { projectId: string }) {
  const t = useT();
  const writable = useWritable();
  const { client, refresh } = useStudio();
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<PauseAllPreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [stale, setStale] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const [refused, setRefused] = useState(false);
  const [pending, setPending] = useState(false);
  const [results, setResults] = useState<PauseAllResult[] | null>(null);
  const lock = useRef(false);
  const send = useCallback(
    (input: { projectId: string; digest: string; idempotencyKey: string }) => {
      if (!client) throw new Error("client_unavailable");
      return client.pauseAll(input);
    },
    [client],
  );
  const command = useCommandIntent<
    { projectId: string; digest: string; idempotencyKey: string },
    { results: PauseAllResult[] }
  >(send);

  async function loadPreview() {
    if (!client) return;
    setLoading(true);
    setLoadError(false);
    try {
      setPreview(await client.pausePreview(projectId));
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }
  function changeOpen(value: boolean) {
    setOpen(value);
    if (!value) queueMicrotask(() => trigger.current?.focus());
    if (value) {
      setPreview(null);
      setResults(null);
      setStale(false);
      setUnknown(false);
      setRefused(false);
      void loadPreview();
    }
  }
  async function confirm() {
    if (!preview || lock.current || !writable) return;
    lock.current = true;
    setPending(true);
    setUnknown(false);
    setRefused(false);
    setStale(false);
    try {
      const value = await command({ projectId, digest: preview.digest });
      if (value.kind === "recorded") {
        setResults(value.value.results);
        await refresh();
      } else if (value.kind === "stale") {
        setStale(true);
        await loadPreview();
      } else if (value.kind === "pending") {
        setUnknown(true);
      } else {
        setRefused(true);
      }
    } catch {
      setUnknown(true);
    } finally {
      lock.current = false;
      setPending(false);
    }
  }
  const count = preview?.requests.length ?? 0;
  return (
    <>
      <Button ref={trigger} variant="outline" disabled={!writable} onClick={() => changeOpen(true)}>
        {t("portfolio.pauseAll")}
      </Button>
      <Dialog open={open} onOpenChange={changeOpen}>
        <DialogContent className="max-h-[90dvh] w-[calc(100vw-2rem)] overflow-y-auto sm:w-full">
          <DialogTitle>{t("portfolio.pauseTitle")}</DialogTitle>
          <DialogDescription>{t("portfolio.pauseDescription")}</DialogDescription>
          {loading ? <p role="status">{t("loading")}</p> : null}
          {loadError ? (
            <div role="alert" className="mt-4 space-y-3">
              <p>{t("portfolio.loadError")}</p>
              <Button variant="outline" onClick={() => void loadPreview()}>
                {t("portfolio.retry")}
              </Button>
            </div>
          ) : null}
          {stale ? (
            <p role="status" className="mt-4">
              {t("portfolio.stale")}
            </p>
          ) : null}
          {unknown ? (
            <p role="status" className="mt-4">
              {t("portfolio.unknown")}
            </p>
          ) : null}
          {refused ? (
            <p role="alert" className="mt-4">
              {t("portfolio.refused")}
            </p>
          ) : null}
          {preview && !results ? (
            <>
              <p className="mt-4 text-sm">
                {count ? t("portfolio.requestCount", { count }) : t("portfolio.nothingRunning")}
              </p>
              {count + preview.inProgress.length > 0 && (
                <ul
                  aria-label={t("portfolio.requestList")}
                  tabIndex={0}
                  className="mt-3 max-h-[45dvh] space-y-2 overflow-y-auto rounded-md border border-border p-3"
                >
                  {preview.requests.map((request) => (
                    <li
                      key={request.id}
                      className="min-w-0 rounded border-b border-border pb-2 last:border-0 last:pb-0"
                    >
                      <p className="break-words font-medium">
                        {request.key} · {request.title}
                      </p>
                      <StatusBadge code={request.status} />
                      {request.running ? <p className="text-sm">{t("portfolio.stopsAfterStep")}</p> : null}
                    </li>
                  ))}
                  {preview.inProgress.length ? (
                    <li className="pt-2">
                      <p className="mb-2 text-sm font-semibold">{t("portfolio.finishingFirst")}</p>
                      <ul className="space-y-2">
                        {preview.inProgress.map((request) => (
                          <li key={request.id} className="min-w-0 break-words">
                            {request.key} · {request.title} · {t(`portfolio.${request.reason}`)}
                          </li>
                        ))}
                      </ul>
                    </li>
                  ) : null}
                </ul>
              )}
              {count ? (
                <div className="mt-4 flex flex-wrap justify-end gap-2">
                  <Button variant="outline" onClick={() => changeOpen(false)}>
                    {t("portfolio.cancel")}
                  </Button>
                  <Button disabled={pending || loading || !writable} onClick={() => void confirm()}>
                    {t(unknown ? "portfolio.retrySame" : "portfolio.confirmPause")}
                  </Button>
                </div>
              ) : (
                <div className="mt-4 flex justify-end">
                  <Button variant="outline" onClick={() => changeOpen(false)}>
                    {t("portfolio.close")}
                  </Button>
                </div>
              )}
            </>
          ) : null}
          {results ? (
            <div role="status" className="mt-4">
              <p>{t("portfolio.success")}</p>
              <h3 className="mt-3 font-semibold">{t("portfolio.resultTitle")}</h3>
              <ul className="mt-2 max-h-[45dvh] space-y-2 overflow-y-auto">
                {results.map((item) => (
                  <li key={item.id} className="break-words">
                    {item.key} ·{" "}
                    {item.result === "paused"
                      ? t("portfolio.paused")
                      : item.result === "pausing"
                        ? t("portfolio.pausing")
                        : t(`portfolio.${item.result}`)}
                  </li>
                ))}
              </ul>
              <div className="mt-4 flex justify-end">
                <Button variant="outline" onClick={() => changeOpen(false)}>
                  {t("portfolio.close")}
                </Button>
              </div>
            </div>
          ) : null}
        </DialogContent>
      </Dialog>
    </>
  );
}
