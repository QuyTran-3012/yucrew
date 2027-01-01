"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { Action, Cleanup, Command, Logs, ServiceId, SystemService } from "@/lib/system";
import { useSystemRefresh } from "./use-system-refresh";
import { errorMessage } from "./messages";
export function useSystem() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const t = useCallback((v: string, e: string) => (vi ? v : e), [vi]);
  const [message, setMessage] = useState("");
  const [dialogMessage, setDialogMessage] = useState("");
  const [logState, setLogState] = useState<"loading" | "error" | "ready">("loading");
  const key = useRef(crypto.randomUUID());
  const checkKey = useRef(crypto.randomUUID());
  const logRequest = useRef(0);
  const watchers = useRef(new Set<string>());
  const completed = useRef(new Set<string>());
  const [dialog, setDialog] = useState<"action" | "logs" | "cleanup" | null>(null);
  const [service, setService] = useState<SystemService | null>(null);
  const [action, setAction] = useState<Exclude<Action, "logs">>("restart");
  const [mode, setMode] = useState<"wait" | "now">("wait");
  const [lines, setLines] = useState<200 | 500 | 1000>(200);
  const [logs, setLogs] = useState<Logs | null>(null);
  const [cleanup, setCleanup] = useState<Cleanup | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [backupBusy, setBackupBusy] = useState(false);
  const [restoreBusy, setRestoreBusy] = useState(false);
  const [backupMessage, setBackupMessage] = useState("");
  const [backupAction, setBackupAction] = useState<"backup" | "check">("backup");
  const [backupRetryAction, setBackupRetryAction] = useState<"backup" | "check" | null>(null);
  const [restoreChecks, setRestoreChecks] = useState<[boolean, boolean, boolean]>([false, false, false]);
  const backupKey = useRef(crypto.randomUUID());
  const backupIntent = useRef<{ action: "backup" | "check"; etag: string } | null>(null);
  const resumeKey = useRef(crypto.randomUUID());
  const [pending, setPending] = useState<
    Partial<Record<ServiceId, { id: string; action: Exclude<Action, "logs"> }>>
  >({});
  const onUnavailable = useCallback(() => {
    setDialog(null);
    setService(null);
    setLogs(null);
    setCleanup(null);
  }, []);
  const { view, state, old, refresh, mounted } = useSystemRefresh(client, onUnavailable);
  const date = (value: string | null) =>
    value
      ? new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value))
      : t("Chưa có số liệu", "No data");
  const size = (value: number | null | undefined) =>
    value == null
      ? t("Chưa có số liệu", "No data")
      : new Intl.NumberFormat(locale, {
          style: "unit",
          unit: value >= 1e9 ? "gigabyte" : "megabyte",
          maximumFractionDigits: 1,
        }).format(value / (value >= 1e9 ? 1e9 : 1e6));
  const names: Record<ServiceId, string> = {
    database: "Database",
    api: "API",
    web: t("Giao diện web", "Web app"),
    proxy: "Proxy",
    worker: "Worker",
    timer: t("Bộ hẹn giờ", "Timer"),
    preview: t("Bản xem trước", "Preview"),
  };
  const states = {
    running: t("Đang chạy", "Running"),
    starting: t("Đang bật", "Starting"),
    stopping: t("Đang dừng", "Stopping"),
    stopped: t("Đã dừng", "Stopped"),
    failed: t("Lỗi", "Failed"),
    missing: t("Chưa có", "Missing"),
  };
  const actions = {
    logs: "Log",
    restart: t("Khởi động lại", "Restart"),
    stop: t("Dừng", "Stop"),
    start: t("Bật", "Start"),
  };
  const reason =
    view?.install.kind === "host"
      ? t(
          "Bản cài này chạy trực tiếp trên máy và không quản lý được ở đây.",
          "This installation runs on the host and cannot be managed here.",
        )
      : view?.stale
        ? t("Bộ quản lý Docker chưa phản hồi.", "The Docker manager is not responding.")
        : t("Bản cài này chỉ cho phép xem.", "This installation is read-only.");
  const disabled = !view || view.stale || !view.install.canManage;
  const fail = (error: unknown, target: "page" | "dialog" = "dialog") => {
    const code = error instanceof Error ? error.message : "";
    (target === "page" ? setMessage : setDialogMessage)(errorMessage(code, t));
    if (code === "stale_revision") void refresh();
  };
  const watch = useCallback(
    async (
      id: string,
      serviceId?: ServiceId,
      onSettled?: () => void,
      onCommand?: (result: Command) => void,
    ) => {
      if (!client || watchers.current.has(id) || completed.current.has(id)) return false;
      watchers.current.add(id);
      let failedSince: number | null = null;
      try {
        while (mounted.current && (failedSince === null || Date.now() - failedSince < 120000)) {
          try {
            const result = await client.systemCommand(id);
            if (!mounted.current) return;
            failedSince = null;
            if (["done", "failed", "expired"].includes(result.state)) {
              onCommand?.(result);
              completed.current.add(id);
              setMessage(
                result.state === "done"
                  ? t("Đã hoàn tất.", "Completed.")
                  : errorMessage(result.code ?? (result.state === "expired" ? "expired" : ""), t),
              );
              if (serviceId)
                setPending((p) => {
                  const next = { ...p };
                  delete next[serviceId];
                  return next;
                });
              await refresh();
              return true;
            }
          } catch {
            failedSince ??= Date.now();
            if (mounted.current)
              setMessage(
                t(
                  "Dịch vụ đang khởi động lại, trang sẽ tự kết nối lại.",
                  "The service is restarting, the page reconnects by itself.",
                ),
              );
          }
          await new Promise((resolve) => setTimeout(resolve, 5000));
        }
        if (mounted.current) {
          setMessage(t("Chưa biết kết quả; hãy kiểm tra lại.", "The result is not known yet; check again."));
          if (serviceId)
            setPending((p) => {
              const next = { ...p };
              delete next[serviceId];
              return next;
            });
          await refresh();
        }
        return false;
      } finally {
        watchers.current.delete(id);
        onSettled?.();
      }
    },
    [client, refresh, t, mounted],
  );
  useEffect(() => {
    view?.services.forEach((s) => {
      if (s.pending) void watch(s.pending.id, s.id);
    });
  }, [view, watch]);
  const loadCleanup = async () => {
    if (!client) return;
    const data = await client.systemCleanup();
    setCleanup(data);
    setSelected(data.items.map((item) => item.id));
  };
  const loadLogs = async (id: ServiceId, count: 200 | 500 | 1000) => {
    if (!client) return;
    const request = ++logRequest.current;
    setLogs(null);
    setLogState("loading");
    try {
      const result = await client.systemLogs(id, count);
      if (request === logRequest.current) {
        setLogs(result);
        setLogState("ready");
      }
    } catch {
      if (request === logRequest.current) setLogState("error");
    }
  };
  const sendAction = async () => {
    if (!client || !view || !service) return;
    setBusy(true);
    try {
      const result = await client.systemAction(service.id, action, mode, view.etag, key.current);
      setPending((p) => ({ ...p, [service.id]: { id: result.commandId, action } }));
      setDialog(null);
      void watch(result.commandId, service.id);
    } catch (error) {
      fail(error);
    } finally {
      setBusy(false);
    }
  };
  const clean = async () => {
    if (!client || !cleanup) return;
    setBusy(true);
    try {
      const result = await client.systemClean(cleanup.digest, selected, key.current);
      setDialog(null);
      void watch(result.commandId);
    } catch (error) {
      if (error instanceof Error && error.message === "cleanup_changed") {
        try {
          await loadCleanup();
          key.current = crypto.randomUUID();
        } catch {
          fail(new Error("response_lost"));
          return;
        }
      }
      fail(error);
    } finally {
      setBusy(false);
    }
  };
  const backup = async (check = false) => {
    if (!client || !view) return;
    const requestedAction = check ? "check" : "backup";
    if (backupIntent.current && backupIntent.current.action !== requestedAction) return;
    backupIntent.current ??= { action: requestedAction, etag: view.etag };
    const intent = backupIntent.current;
    setBackupMessage("");
    setBackupAction(intent.action);
    setBackupBusy(true);
    try {
      const result =
        intent.action === "check"
          ? await client.systemBackupCheck(intent.etag, backupKey.current)
          : await client.systemBackup(intent.etag, backupKey.current);
      const settled = await watch(
        result.commandId,
        undefined,
        () => setBackupBusy(false),
        (command) =>
          setBackupMessage(
            command.state === "done"
              ? check
                ? t("Kiểm tra bản sao lưu hoàn tất.", "Backup verification completed.")
                : t("Sao lưu hoàn tất và kiểm đạt.", "Backup completed and verification passed.")
              : errorMessage(command.code ?? (command.state === "expired" ? "expired" : ""), t),
          ),
      );
      if (settled) {
        backupIntent.current = null;
        setBackupRetryAction(null);
        backupKey.current = crypto.randomUUID();
      } else setBackupRetryAction(intent.action);
    } catch (error) {
      setBackupBusy(false);
      const code = error instanceof Error ? error.message : "";
      setBackupMessage(errorMessage(code, t));
      if (code === "response_lost" || code === "manager_offline") {
        setBackupRetryAction(intent.action);
      } else {
        backupIntent.current = null;
        setBackupRetryAction(null);
        backupKey.current = crypto.randomUUID();
      }
      if (code === "stale_revision") await refresh();
    }
  };
  const resume = async () => {
    if (!client || !view || !restoreChecks.every(Boolean)) return;
    setRestoreBusy(true);
    try {
      await client.systemResume(view.etag, resumeKey.current, {
        dataChecked: restoreChecks[0],
        githubChecked: restoreChecks[1],
        accountsChecked: restoreChecks[2],
      });
      resumeKey.current = crypto.randomUUID();
      setRestoreChecks([false, false, false]);
      setMessage(t("Dịch vụ đã chạy lại.", "Services resumed."));
      await refresh();
    } catch (error) {
      fail(error, "page");
      if (error instanceof Error && error.message === "stale_revision") await refresh();
    } finally {
      setRestoreBusy(false);
    }
  };
  return {
    client,
    locale,
    t,
    view,
    state,
    old,
    message,
    dialogMessage,
    logState,
    key,
    checkKey,
    logRequest,
    dialog,
    setDialog,
    service,
    setService,
    action,
    setAction,
    mode,
    setMode,
    lines,
    setLines,
    logs,
    setLogs,
    cleanup,
    selected,
    setSelected,
    busy,
    pending,
    setMessage,
    setDialogMessage,
    date,
    size,
    names,
    states,
    actions,
    reason,
    disabled,
    fail,
    watch,
    loadCleanup,
    loadLogs,
    sendAction,
    clean,
    backup,
    backupBusy,
    backupAction,
    backupRetryAction,
    backupMessage,
    restoreChecks,
    setRestoreChecks,
    restoreBusy,
    resume,
  };
}
