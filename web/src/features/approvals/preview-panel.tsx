"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { TimeAgo } from "@/components/time-ago";
import { useT } from "@/lib/i18n/provider";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { OpenedPreview, PreviewView } from "@/lib/studio-client";
import { CommandFeedback, type Feedback } from "./command-feedback";
import { Section } from "./evidence";

export function PreviewPanel({
  projectId,
  requestId,
  available,
}: {
  projectId: string;
  requestId: string;
  available: boolean;
}) {
  const { client } = useStudio();
  const t = useT();
  const [view, setView] = useState<PreviewView | null>(null);
  const [opened, setOpened] = useState<OpenedPreview | null>(null);
  const [used, setUsed] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [busy, setBusy] = useState(false);
  const [reopen, setReopen] = useState(false);
  const lock = useRef(false);
  const lastAction = useRef<{ action: "open" | "close"; again: boolean }>({ action: "open", again: false });
  const read = useCallback(async () => {
    if (!client) return;
    try {
      setView(await client.currentPreview(projectId, requestId));
    } catch {
      setFeedback({ kind: "unknown" });
    }
  }, [client, projectId, requestId]);
  useEffect(() => {
    if (!available || !client) return;
    let active = true;
    const load = async () => {
      try {
        const value = await client.currentPreview(projectId, requestId);
        if (active) setView(value);
      } catch {
        if (active) setFeedback({ kind: "unknown" });
      }
    };
    void load();
    return () => {
      active = false;
    };
  }, [client, projectId, requestId, available]);
  useEffect(() => {
    if (!available || !["requested", "building"].includes(view?.status ?? "")) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) void read();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [available, read, view?.status]);
  const sendOpen = useCallback(
    (input: { projectId: string; requestId: string; idempotencyKey: string }) => client!.openPreview(input),
    [client],
  );
  const sendClose = useCallback(
    (input: {
      projectId: string;
      requestId: string;
      previewId: string;
      etag: string;
      idempotencyKey: string;
    }) => client!.closePreview(input),
    [client],
  );
  const open = useCommandIntent<Parameters<typeof sendOpen>[0], OpenedPreview>(sendOpen);
  const close = useCommandIntent<Parameters<typeof sendClose>[0], unknown>(sendClose);
  async function perform(action: "open" | "close", again = false) {
    if (lock.current || !client) return;
    lastAction.current = { action, again };
    lock.current = true;
    setBusy(true);
    setFeedback(null);
    try {
      if (action === "open") {
        const result = await open({ projectId, requestId });
        if (result.kind === "recorded") {
          setOpened(result.value);
          setUsed(false);
          await read();
        } else setFeedback(result);
      } else if (view?.id && view.etag) {
        const result = await close({ projectId, requestId, previewId: view.id, etag: view.etag });
        if (result.kind === "recorded") {
          setOpened(null);
          setReopen(again);
          await read();
        } else setFeedback(result);
      }
    } catch {
      setFeedback({ kind: "unknown" });
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  useEffect(() => {
    if (!reopen || busy || !available) return;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      if (view?.status === "closed") {
        setReopen(false);
        void open({ projectId, requestId })
          .then((result) => {
            if (result.kind === "recorded") {
              setOpened(result.value);
              setUsed(false);
              void read();
            } else setFeedback(result);
          })
          .catch(() => setFeedback({ kind: "unknown" }));
      } else void read();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [reopen, busy, available, view, open, projectId, requestId, read]);
  // Trình duyệt đọc href sau khi sự kiện click xong; bỏ token ngay thì link mở ra không có token.
  const dropToken = () => {
    window.setTimeout(() => {
      setUsed(true);
      setOpened((current) => current && { ...current, token: null });
    }, 0);
  };
  const id = view?.id;
  const valid =
    !!opened &&
    /^[a-z0-9]{16}$/.test(opened.id) &&
    opened.id === id &&
    opened.origin === `https://pv-${opened.id}.localhost:8444`;
  const statusKey =
    view?.status === "requested"
      ? "approvals.previewRequested"
      : view?.status === "building"
        ? "approvals.previewBuilding"
        : view?.status === "ready"
          ? "approvals.previewReady"
          : view?.status === "closed"
            ? "approvals.previewClosed"
            : "approvals.previewFailed";
  const reasonKey =
    view?.reason === "owner_closed"
      ? "approvals.previewOwnerClosed"
      : view?.reason === "source_changed"
        ? "approvals.previewSourceChanged"
        : view?.reason === "preview_build_failed"
          ? "approvals.previewBuildFailed"
          : view?.reason === "preview_build_timeout"
            ? "approvals.previewBuildTimeout"
            : view?.reason === "server_stopped"
              ? "approvals.previewServerStopped"
              : "approvals.previewReason";
  return (
    <Section title={t("approvals.previewTitle")}>
      {!available || view?.reason === "not_allowed" ? (
        <p role="status">{t("approvals.previewUnavailable")}</p>
      ) : view?.reason === "preview_disabled" ? (
        <p role="status">{t("approvals.previewOff")}</p>
      ) : (
        <>
          <div role="status">
            {view?.status && <p>{t(statusKey)}</p>}
            {view?.reason && view.reason !== "no_preview" && <p>{t(reasonKey)}</p>}
            {opened && view?.status === "ready" && !valid && <p>{t("approvals.previewUnavailable")}</p>}
          </div>
          <p>{t("approvals.previewEvidence")}</p>
          {view?.mode === "static_html" && <p>{t("approvals.previewStatic")}</p>}
          {view?.status === "ready" && view.expiresAt && (
            <p>
              {t("approvals.previewExpires")} <TimeAgo value={view.expiresAt} />
            </p>
          )}
          {view && (!view.status || view.status === "closed" || view.status === "failed") && (
            <Button
              disabled={busy || reopen || feedback?.kind === "pending" || feedback?.kind === "unknown"}
              onClick={() => void perform("open")}
            >
              {t(view.status ? "approvals.previewAgain" : "approvals.previewOpen")}
            </Button>
          )}
          {view?.status === "ready" && valid && opened && (opened.token || used) && (
            <a
              className="mr-4 text-link underline"
              href={
                used
                  ? `${opened.origin}/`
                  : `${opened.origin}/__aegisflow/open?token=${encodeURIComponent(opened.token!)}`
              }
              target="_blank"
              rel="noopener noreferrer"
              onClick={dropToken}
              onAuxClick={(event) => {
                if (event.button === 1) dropToken();
              }}
            >
              {t("approvals.previewLink")}
            </a>
          )}
          {view?.status === "ready" && (!opened || (!opened.token && !used)) && (
            <>
              <p>{t("approvals.previewMissingToken")}</p>
              <Button disabled={busy} onClick={() => void perform("close", true)}>
                {t("approvals.previewReopen")}
              </Button>
            </>
          )}
          {view?.status === "ready" && opened && (
            <Button disabled={busy} onClick={() => void perform("close")}>
              {t("approvals.previewClose")}
            </Button>
          )}
          <CommandFeedback
            result={feedback}
            onRetry={() => void perform(lastAction.current.action, lastAction.current.again)}
            onCheck={() => {
              if (feedback?.kind === "pending" && client)
                void client
                  .getCommandStatus(feedback.statusUrl)
                  .then((result) => {
                    setFeedback(result);
                    void read();
                  })
                  .catch(() => setFeedback({ kind: "unknown" }));
              else void read();
            }}
          />
        </>
      )}
    </Section>
  );
}
