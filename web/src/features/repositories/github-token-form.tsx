"use client";

import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";

export type TokenInput = { token: string; canRead: boolean; canPush: boolean; canOpenPr: boolean };

type Props = {
  locale: "en" | "vi";
  onSend: (input: TokenInput) => Promise<void>;
  onRemove: () => Promise<void>;
  simulated?: boolean;
  result?: string;
  stored?: boolean;
};

const messages = {
  en: {
    link: "Create a fine-grained token on GitHub",
    help: "Choose only this repository. Set Contents and Pull requests to Read and write.",
    token: "GitHub token",
    read: "Read repository",
    push: "Push changes",
    pr: "Open pull requests",
    save: "Check and save",
    replace: "Replace token",
    remove: "Remove token",
    confirm: "Confirm removal",
    cancel: "Cancel",
    error: "The request could not be completed. Try again.",
    simulated: "Simulation mode: no request is sent to GitHub.",
    profile_busy: "A push or another operation is running for this profile. Wait before removing the token.",
    checked: "Repository access and requested permissions checked.",
    removed: "Token removed.",
    no_access: "The token cannot read this repository.",
    invalid_token: "The token format is not valid.",
    check_failed: "The check failed. Try again.",
    expired: "The draft expired. Enter the token again.",
    no_repository: "Choose a GitHub repository first.",
    not_checked: "This stored token has not been checked on this page yet.",
    stale_profile: "The profile changed. Reload its status and enter the token again.",
    missing_can_read: "Missing read permission.",
    missing_can_push: "Missing push permission.",
    missing_can_open_pr: "Missing pull request permission.",
  },
  vi: {
    link: "Tạo token giới hạn quyền trên GitHub",
    help: "Chỉ chọn kho này. Đặt Contents và Pull requests thành Read and write.",
    token: "Token GitHub",
    read: "Đọc kho",
    push: "Đẩy thay đổi",
    pr: "Mở pull request",
    save: "Kiểm tra và lưu",
    replace: "Thay token",
    remove: "Xóa token",
    confirm: "Xác nhận xóa",
    cancel: "Hủy",
    error: "Không thực hiện được yêu cầu. Hãy thử lại.",
    simulated: "Chế độ mô phỏng: không gửi yêu cầu đến GitHub.",
    profile_busy: "Hồ sơ đang đẩy thay đổi hoặc có thao tác khác. Hãy đợi trước khi xóa token.",
    checked: "Đã kiểm quyền truy cập kho và các quyền đã chọn.",
    removed: "Đã xóa token.",
    no_access: "Token không đọc được kho này.",
    invalid_token: "Token không đúng định dạng.",
    check_failed: "Kiểm tra thất bại. Hãy thử lại.",
    expired: "Bản nháp đã hết hạn. Hãy nhập lại token.",
    no_repository: "Hãy chọn kho GitHub trước.",
    not_checked: "Token đã lưu chưa được kiểm tra trên trang này.",
    stale_profile: "Hồ sơ đã đổi. Hãy tải lại trạng thái và nhập lại token.",
    missing_can_read: "Thiếu quyền đọc kho.",
    missing_can_push: "Thiếu quyền đẩy thay đổi.",
    missing_can_open_pr: "Thiếu quyền mở pull request.",
  },
} as const;

export function GitHubTokenForm({ locale, onSend, onRemove, simulated, result, stored }: Props) {
  const m = messages[locale];
  const id = useId();
  const [token, setToken] = useState("");
  const [canRead, setRead] = useState(true);
  const [canPush, setPush] = useState(true);
  const [canOpenPr, setPr] = useState(true);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const resultText = result && result in m && result !== "simulated" ? m[result as keyof typeof m] : null;
  const errorText = error && error in m ? m[error as keyof typeof m] : m.error;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!token || busy) return;
    const input = { token, canRead, canPush, canOpenPr };
    setToken("");
    setBusy(true);
    setError(null);
    try {
      await onSend(input);
    } catch (error) {
      setError(error instanceof Error ? error.message : "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setToken("");
    setBusy(true);
    setError(null);
    try {
      await onRemove();
      setConfirm(false);
    } catch (error) {
      setError(error instanceof Error ? error.message : "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <a
        href="https://github.com/settings/personal-access-tokens/new"
        target="_blank"
        rel="noreferrer"
        className="underline"
      >
        {m.link}
      </a>
      <p>{m.help}</p>
      {simulated && <p role="status">{m.simulated}</p>}
      <label htmlFor={id} className="block">
        {m.token}
      </label>
      <Input
        id={id}
        type="password"
        className="w-full min-w-0"
        autoComplete="off"
        value={token}
        onChange={(event) => setToken(event.target.value)}
        disabled={busy}
        onKeyDown={(event) => {
          if (event.key === "Enter") void submit(event);
        }}
      />
      <fieldset disabled={busy} className="space-y-2">
        <label className="block">
          <Checkbox checked={canRead} onChange={(event) => setRead(event.target.checked)} /> {m.read}
        </label>
        <label className="block">
          <Checkbox checked={canPush} onChange={(event) => setPush(event.target.checked)} /> {m.push}
        </label>
        <label className="block">
          <Checkbox checked={canOpenPr} onChange={(event) => setPr(event.target.checked)} /> {m.pr}
        </label>
      </fieldset>
      {resultText && <p role="status">{resultText}</p>}
      {error && <p role="alert">{errorText}</p>}
      <div className="flex flex-wrap gap-2">
        <Button type="button" disabled={busy || !token} onClick={(event) => void submit(event)}>
          {stored ? m.replace : m.save}
        </Button>
        {stored && !confirm && (
          <Button type="button" variant="outline" disabled={busy} onClick={() => setConfirm(true)}>
            {m.remove}
          </Button>
        )}
        {confirm && (
          <>
            <Button type="button" disabled={busy} onClick={() => void remove()}>
              {m.confirm}
            </Button>
            <Button type="button" variant="outline" disabled={busy} onClick={() => setConfirm(false)}>
              {m.cancel}
            </Button>
          </>
        )}
      </div>
    </div>
  );
}
