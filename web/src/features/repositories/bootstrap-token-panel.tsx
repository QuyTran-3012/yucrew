"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useWritable } from "@/components/async-state";
import type { BootstrapTokenStatus, StudioClient } from "@/lib/studio-client";

const copy = {
  en: {
    title: "Repository creation token",
    intro: "Used by bootstrap when YuCrew creates a new GitHub repository.",
    token: "GitHub token",
    save: "Check and save",
    replace: "Replace token",
    remove: "Remove token",
    confirm: "Confirm removal",
    cancel: "Cancel",
    stored: "Token stored",
    storedInUse: "Token stored and still in use",
    absent: "No token stored",
    storedAt: "Stored:",
    checkedAt: "Last checked:",
    lastUsed: "Last used:",
    permissions: "Permissions:",
    noData: "No data",
    unknownPermissions: "GitHub does not report the permissions of this fine-grained token.",
    checked: "Stored token check passed.",
    refused: "The new token was refused. The stored token remains in use.",
    saved: "New token saved.",
    removed: "Token removed.",
    checking: "Checking the new token…",
    removing: "Removing the token…",
    error: "The request could not be completed. Try again.",
    bootstrap_enabled: "Turn off repository creation first; it depends on this token.",
    missing_repo: "The new token is missing repository access.",
    missing_contents: "The new token is missing Contents permission.",
    missing_metadata: "The new token is missing Metadata permission.",
    invalid_token: "GitHub rejected the new token.",
    check_failed: "GitHub could not check the new token.",
    expired: "The draft expired. Enter the token again.",
    profile_busy: "A repository creation is running. Wait before changing the token.",
    draft_conflict: "Another token change is already being processed.",
    stale_profile: "Token settings changed. Reload and try again.",
    unavailable: "Could not load token status. Try again.",
    reload: "Reload status",
    state: "Latest entry:",
  },
  vi: {
    title: "Token tạo repository",
    intro: "Bootstrap dùng token này khi YuCrew tạo repository GitHub mới.",
    token: "Token GitHub",
    save: "Kiểm tra và lưu",
    replace: "Thay token",
    remove: "Xóa token",
    confirm: "Xác nhận xóa",
    cancel: "Hủy",
    stored: "Đã lưu token",
    storedInUse: "Token đã lưu vẫn đang được dùng",
    absent: "Chưa lưu token",
    storedAt: "Đã lưu:",
    checkedAt: "Kiểm tra gần nhất:",
    lastUsed: "Dùng gần nhất:",
    permissions: "Quyền:",
    noData: "Chưa có số liệu",
    unknownPermissions: "GitHub không cung cấp danh sách quyền của token giới hạn quyền này.",
    checked: "Token đã lưu vượt qua kiểm tra.",
    refused: "Token mới bị từ chối. Token đã lưu vẫn đang được dùng.",
    saved: "Đã lưu token mới.",
    removed: "Đã xóa token.",
    checking: "Đang kiểm tra token mới…",
    removing: "Đang xóa token…",
    error: "Không thực hiện được yêu cầu. Hãy thử lại.",
    bootstrap_enabled: "Hãy tắt tạo repository trước; chế độ này đang phụ thuộc vào token.",
    missing_repo: "Token mới thiếu quyền truy cập repository.",
    missing_contents: "Token mới thiếu quyền Contents.",
    missing_metadata: "Token mới thiếu quyền Metadata.",
    invalid_token: "GitHub từ chối token mới.",
    check_failed: "GitHub không kiểm tra được token mới.",
    expired: "Bản nháp đã hết hạn. Hãy nhập lại token.",
    profile_busy: "Đang có thao tác tạo repository. Hãy đợi trước khi đổi token.",
    draft_conflict: "Đang xử lý một thay đổi token khác.",
    stale_profile: "Cài đặt token đã đổi. Hãy tải lại rồi thử.",
    unavailable: "Chưa tải được trạng thái token. Hãy thử lại.",
    reload: "Tải lại trạng thái",
    state: "Lần nhập gần nhất:",
  },
} as const;

const pendingStates = new Set(["pending", "checking", "saving"]);
const draftMessage = (code: string, vi: boolean) => {
  const key = code.split(":", 1)[0] as keyof (typeof copy)["en"];
  return copy[vi ? "vi" : "en"][key] ?? (vi ? copy.vi.refused : copy.en.refused);
};
const requestMessage = (code: string, vi: boolean) => {
  const key = code.split(":", 1)[0] as keyof (typeof copy)["en"];
  return copy[vi ? "vi" : "en"][key] ?? (vi ? copy.vi.error : copy.en.error);
};

export function BootstrapTokenPanel({
  client,
  locale,
  onChanged,
}: {
  client: StudioClient;
  locale: "en" | "vi";
  onChanged?: () => Promise<void>;
}) {
  const m = copy[locale];
  const writable = useWritable();
  const [status, setStatus] = useState<BootstrapTokenStatus | null>(null);
  const [loadingError, setLoadingError] = useState(false);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const observed = useRef<string | null>(null);
  const vi = locale === "vi";
  const noData = m.noData;
  const refresh = useCallback(async () => {
    try {
      const next = await client.bootstrapTokenStatus();
      setStatus(next);
      const signature = [next.stored, next.revision, next.state, next.draftResult].join(":");
      if (observed.current !== signature) {
        observed.current = signature;
        await onChanged?.();
      }
      setLoadingError(false);
    } catch {
      setLoadingError(true);
    }
  }, [client, onChanged]);

  useEffect(() => {
    void Promise.resolve().then(refresh);
  }, [refresh]);
  useEffect(() => {
    if (!status || !pendingStates.has(status.state ?? "")) return;
    const timer = setTimeout(() => void refresh(), 1000);
    return () => clearTimeout(timer);
  }, [refresh, status]);

  const stamp = (value: string | null) =>
    value
      ? new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value))
      : noData;
  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!status || !token || busy) return;
    const secret = token;
    setToken("");
    setBusy(true);
    setError(null);
    try {
      await client.saveBootstrapToken(
        { token: secret, revision: status.revision },
        crypto.randomUUID(),
        status.etag,
      );
      await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "error");
    } finally {
      setBusy(false);
    }
  }
  async function remove() {
    if (!status || busy) return;
    setToken("");
    setBusy(true);
    setError(null);
    try {
      await client.removeBootstrapToken(status.revision, crypto.randomUUID(), status.etag);
      setConfirm(false);
      await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "error");
    } finally {
      setBusy(false);
    }
  }

  const pending = !!status && pendingStates.has(status.state ?? "");
  const failedDraft = status?.state === "failed" || status?.state === "expired";
  const result = status?.result;
  const storedChecked = result === "checked" || result?.startsWith("checked:") === true;
  return (
    <section
      id="repository-creation-token"
      aria-label={m.title}
      className="min-w-0 space-y-3 rounded-lg border border-border bg-card p-4 text-sm"
    >
      <header>
        <h3 className="font-medium">{m.title}</h3>
        <p className="text-muted-foreground">{m.intro}</p>
      </header>
      {loadingError && (
        <p role="alert">
          {m.unavailable}{" "}
          <Button type="button" variant="link" onClick={() => void refresh()}>
            {m.reload}
          </Button>
        </p>
      )}
      {status && (
        <div className="space-y-1">
          <p>{status.stored ? (failedDraft ? m.storedInUse : m.stored) : m.absent}</p>
          <p>
            {m.storedAt} {stamp(status.stored ? status.storedAt : null)}
          </p>
          <p>
            {m.checkedAt} {stamp(status.stored ? status.checkedAt : null)}
          </p>
          <p>
            {m.lastUsed} {stamp(status.lastUsedAt)}
          </p>
          <p>
            {m.permissions}{" "}
            {status.stored && status.permissions.length
              ? status.permissions.join(", ")
              : status.stored && storedChecked
                ? m.unknownPermissions
                : noData}
          </p>
          {status.stored && storedChecked && <p role="status">{m.checked}</p>}
          {status.draftId && (
            <div aria-live="polite" className="border-l-2 border-border pl-3">
              <p>{m.state}</p>
              {pending ? (
                <p>{status.draftResult === "removed" ? m.removing : m.checking}</p>
              ) : status.draftResult || failedDraft ? (
                <p role={failedDraft ? "alert" : "status"}>
                  {failedDraft
                    ? draftMessage(status.draftResult ?? "expired", vi)
                    : status.draftResult === "removed"
                      ? m.removed
                      : m.saved}
                  {failedDraft && status.stored ? ` ${m.refused}` : ""}
                </p>
              ) : null}
            </div>
          )}
        </div>
      )}
      <form onSubmit={(event) => void save(event)} className="space-y-3">
        <label htmlFor="bootstrap-github-token" className="block">
          {m.token}
        </label>
        <Input
          id="bootstrap-github-token"
          type="password"
          autoComplete="off"
          value={token}
          onChange={(event) => setToken(event.target.value)}
          disabled={busy || !status || !writable}
        />
        {error && <p role="alert">{requestMessage(error, vi)}</p>}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={busy || !status || !token || !writable}>
            {status?.stored ? m.replace : m.save}
          </Button>
          {status?.stored && !confirm && (
            <Button
              type="button"
              variant="outline"
              disabled={busy || !writable}
              onClick={() => setConfirm(true)}
            >
              {m.remove}
            </Button>
          )}
          {confirm && (
            <>
              <Button type="button" disabled={busy || !writable} onClick={() => void remove()}>
                {m.confirm}
              </Button>
              <Button type="button" variant="outline" disabled={busy} onClick={() => setConfirm(false)}>
                {m.cancel}
              </Button>
            </>
          )}
        </div>
      </form>
    </section>
  );
}
