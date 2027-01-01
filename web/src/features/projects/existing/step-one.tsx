"use client";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useWritable } from "@/components/async-state";
import { useStudio } from "@/lib/studio-provider";
import type { Locale } from "@/lib/i18n/provider";
import type { ExistingProjectState } from "./use-existing-repository";

const text = {
  en: {
    intro: "Create a project to work with an existing GitHub repository.",
    name: "Project name",
    namePlaceholder: "Example: Shop",
    address: "Repository address",
    addressPlaceholder: "https://github.com/owner/repo",
    nameError: "Enter a project name.",
    addressError: "Enter a GitHub HTTPS address without credentials, query or fragment.",
    restored: "This project already exists. Add the repository address to continue.",
    continue: "Continue",
    projectLoad: "Could not reload this project. Check your connection and reload the page.",
    createError: "Project could not be created. Check the name and connection, then try again.",
    offline: "No connection. Reconnect before continuing.",
    noWrite: "You do not have write permission. Project creation is disabled.",
    forbidden: "You do not have permission to create a project.",
    conflict: "This project request changed in another tab. Reload the page and try again.",
  },
  vi: {
    intro: "Tạo project để làm việc với một repository GitHub đã có.",
    name: "Tên project",
    namePlaceholder: "Ví dụ: Cửa hàng",
    address: "Địa chỉ repository",
    addressPlaceholder: "https://github.com/owner/repo",
    nameError: "Nhập tên project.",
    addressError: "Nhập địa chỉ GitHub HTTPS, không kèm thông tin đăng nhập, query hay fragment.",
    restored: "Project này đã được tạo. Nhập địa chỉ repository để tiếp tục.",
    continue: "Tiếp tục",
    projectLoad: "Không tải lại được project. Kiểm tra kết nối rồi tải lại trang.",
    createError: "Chưa tạo được project. Kiểm tra tên và kết nối rồi thử lại.",
    offline: "Không có kết nối. Kết nối lại rồi tiếp tục.",
    noWrite: "Bạn không có quyền ghi. Tạo project đã bị vô hiệu hóa.",
    forbidden: "Bạn không có quyền tạo project.",
    conflict: "Yêu cầu tạo project đã đổi ở tab khác. Tải lại trang rồi thử lại.",
  },
} as const;

export function ExistingRepositoryStepOne({
  state,
  locale,
}: {
  state: ExistingProjectState;
  locale: Locale;
}) {
  const t = text[locale];
  const writable = useWritable();
  const { status } = useStudio();
  const blocked = !writable || status === "offline";
  const restoredWithoutAddress = Boolean(state.projectId && !state.address);
  const errorText =
    state.error === "load_project"
      ? t.projectLoad
      : state.error === "offline"
        ? t.offline
        : state.error === "not_found" || state.error === "not_allowed"
          ? t.forbidden
          : state.error === "idempotency_conflict"
            ? t.conflict
            : state.error
              ? t.createError
              : "";

  return (
    <section className="space-y-4" aria-labelledby="existing-step-one-title">
      <p className="text-sm text-muted-foreground">{t.intro}</p>
      {restoredWithoutAddress && <p role="status">{t.restored}</p>}
      {blocked && (
        <p role="status" className="text-sm text-warning">
          {status === "offline" ? t.offline : t.noWrite}
        </p>
      )}
      {errorText && <p role="alert">{errorText}</p>}
      <label className="flex min-w-0 flex-col gap-1.5 text-sm font-medium">
        <span>{t.name}</span>
        <Input
          value={state.name}
          placeholder={t.namePlaceholder}
          aria-invalid={state.fieldError === "name"}
          aria-describedby={state.fieldError === "name" ? "existing-name-error" : undefined}
          onChange={(event) => state.setName(event.target.value)}
          onBlur={() => {
            if (!state.name.trim()) state.setFieldError("name");
          }}
          disabled={blocked || state.busy || Boolean(state.projectId)}
        />
        {state.fieldError === "name" && (
          <span id="existing-name-error" role="alert" className="block text-danger">
            {t.nameError}
          </span>
        )}
      </label>
      <label className="flex min-w-0 flex-col gap-1.5 text-sm font-medium">
        <span>{t.address}</span>
        <Input
          type="url"
          inputMode="url"
          autoComplete="url"
          value={state.address}
          placeholder={t.addressPlaceholder}
          aria-invalid={state.fieldError === "address"}
          aria-describedby={state.fieldError === "address" ? "existing-address-error" : undefined}
          onChange={(event) => state.setAddress(event.target.value)}
          disabled={blocked || state.busy}
        />
        {state.fieldError === "address" && (
          <span id="existing-address-error" role="alert" className="block text-danger">
            {t.addressError}
          </span>
        )}
      </label>
      <Button
        type="button"
        disabled={!state.ready || blocked || state.busy}
        onClick={() => void state.continueStepOne()}
      >
        {state.busy ? "…" : t.continue}
      </Button>
    </section>
  );
}
