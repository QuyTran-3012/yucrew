"use client";

import { GitHubTokenPanel } from "@/features/repositories/github-token-panel";
import { PermissionResult } from "@/features/repositories/permission-result";
import { Button } from "@/components/ui/button";
import Link from "next/link";
import { useWritable } from "@/components/async-state";
import { useStudio } from "@/lib/studio-provider";
import type { Locale } from "@/lib/i18n/provider";
import type { RepositoryPermissions } from "@/generated/contracts";
import type { ExistingProjectState } from "./use-existing-repository";

const text = {
  en: {
    intro:
      "Choose a fine-grained token scoped to this repository. Contents and Pull requests need Read and write. Classic tokens and SSH are not supported.",
    sent: "The token is checked before saving, cleared from the field as soon as it is sent, and never shown again.",
    simulated:
      "GitHub is simulated. Nothing was checked on GitHub and no repository was connected. The token is stored for this project until real GitHub is enabled.",
    missingRead: "Missing read permission.",
    missingPush: "Missing push permission.",
    missingPr: "Missing pull request permission.",
    check: "Checking repository access…",
    failed: "Could not check this repository. Check the address and token access, then try again.",
    notFound:
      "Repository not found or this token cannot access it. Edit the address or check the token permissions.",
    already: "This repository is already connected to another project.",
    offline: "No connection. Reconnect before continuing.",
    blocked: "The repository cannot be connected with the current permissions.",
    noWrite: "You do not have write permission. Token changes are disabled.",
  },
  vi: {
    intro:
      "Chọn fine-grained token chỉ cho repository này. Contents và Pull requests cần quyền Read and write. Không hỗ trợ token classic hoặc SSH.",
    sent: "Token được kiểm trước khi lưu, xóa khỏi ô ngay sau khi gửi và không hiện lại.",
    simulated:
      "GitHub đang ở chế độ mô phỏng. Chưa kiểm tra GitHub và chưa nối repository. Token được lưu cho project này cho đến khi bật GitHub thật.",
    missingRead: "Thiếu quyền đọc repository.",
    missingPush: "Thiếu quyền đẩy thay đổi.",
    missingPr: "Thiếu quyền mở pull request.",
    check: "Đang kiểm quyền repository…",
    failed: "Chưa kiểm tra được repository. Kiểm tra địa chỉ và quyền của token rồi thử lại.",
    notFound:
      "Không tìm thấy repository hoặc token không có quyền truy cập. Sửa địa chỉ hoặc kiểm tra quyền token.",
    already: "Repository này đã được nối với project khác.",
    offline: "Không có kết nối. Kết nối lại rồi tiếp tục.",
    blocked: "Không thể nối repository với các quyền hiện tại.",
    noWrite: "Bạn không có quyền ghi. Các thao tác với token đã bị vô hiệu hóa.",
  },
} as const;

function permissionError(permissions: RepositoryPermissions, locale: Locale) {
  const m = text[locale];
  const missing = [
    permissions.can_read === false ? m.missingRead : null,
    permissions.can_push === false ? m.missingPush : null,
    permissions.can_open_pr === false ? m.missingPr : null,
  ].filter((value) => value !== null);
  return missing;
}

function errorMessage(error: string, locale: Locale) {
  const m = text[locale];
  if (error === "offline" || error === "network_error") return m.offline;
  if (
    error.includes("already_connected") ||
    error.includes("repository_exists") ||
    error.includes("repository_already_bound")
  )
    return m.already;
  if (error.includes("not_found") || error.includes("not_allowed") || error.includes("no_access"))
    return m.notFound;
  if (error === "invalid_branch" || error === "push_required" || error === "pr_required") return m.blocked;
  return m.failed;
}

export function ExistingRepositoryStepTwo({
  state,
  locale,
}: {
  state: ExistingProjectState;
  locale: Locale;
}) {
  const m = text[locale];
  const writable = useWritable();
  const { status } = useStudio();
  const missing = state.check ? permissionError(state.check.permissions, locale) : [];
  const simulated = state.tokenStatus?.stored && state.tokenStatus.simulated;
  return (
    <section className="min-w-0 space-y-4" aria-labelledby="existing-step-two-title">
      <p className="text-sm">{m.intro}</p>
      <p className="text-sm text-muted-foreground">{m.sent}</p>
      {status === "offline" && (
        <p role="status" className="text-sm text-warning">
          {m.offline}
        </p>
      )}
      {!writable && status !== "offline" && (
        <p role="status" className="text-sm text-warning">
          {m.noWrite}
        </p>
      )}
      {state.projectId && (
        <GitHubTokenPanel
          projectId={state.projectId}
          repositoryUrl={state.address}
          profileRef="default"
          onStatusChange={state.tokenStatusChanged}
        />
      )}
      {simulated && (
        <div className="space-y-2 rounded-md border border-warning/40 bg-warning/5 p-3 text-sm" role="status">
          <p>{m.simulated}</p>
        </div>
      )}
      {state.busy && <p role="status">{m.check}</p>}
      {state.check && (
        <div className="space-y-3">
          <PermissionResult
            permissions={state.check.permissions}
            checkedAt={state.check.checkedAt}
            source={state.check.source}
          />
          {missing.length > 0 && (
            <ul className="list-inside list-disc space-y-1 text-sm text-danger" role="alert">
              {missing.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {state.error && (
        <p className="text-sm text-danger" role="alert">
          {state.alreadyConnectedProject ? m.already : errorMessage(state.error, locale)}
        </p>
      )}
      {state.alreadyConnectedProject && (
        <Link
          className="text-sm underline"
          href={`/workspace/repositories?project=${encodeURIComponent(state.alreadyConnectedProject.projectId)}`}
        >
          {state.alreadyConnectedProject.projectName}
        </Link>
      )}
      {state.error && (state.error.includes("not_found") || state.error.includes("not_allowed")) && (
        <Button type="button" variant="outline" onClick={() => state.setStep(1)}>
          {locale === "vi" ? "Sửa địa chỉ" : "Edit address"}
        </Button>
      )}
    </section>
  );
}
