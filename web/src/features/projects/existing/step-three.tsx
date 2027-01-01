"use client";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import Link from "next/link";
import { useWritable } from "@/components/async-state";
import { useStudio } from "@/lib/studio-provider";
import type { Locale } from "@/lib/i18n/provider";
import type { ExistingProjectState } from "./use-existing-repository";

const text = {
  en: {
    branch: "Default branch",
    help: "YuCrew uses this branch as the base for work. You can change it later.",
    connect: "Connect repository",
    missing: "Grant read, push, and pull request permissions to connect this repository.",
    missingRead: "Missing read permission.",
    missingPush: "Missing push permission.",
    missingPr: "Missing pull request permission.",
    blocked: "You do not have write permission. This action is disabled.",
    connected: "Repository connected",
    simulated:
      "GitHub is simulated. Nothing was checked or connected. Enable real GitHub in settings to continue on your next visit.",
    enable: "Enable real GitHub",
    next: "Next: check and enable a CLI, add an account, then create your first request.",
    cli: "Go to CLI & accounts",
    edit: "Edit",
    branchRequired: "Enter a default branch.",
    failed: "Could not connect this repository. Check the branch and permissions, then try again.",
    already:
      "This repository is already connected to another project. Edit step 1 to choose another repository.",
    offline: "No connection. Reconnect before continuing.",
  },
  vi: {
    branch: "Nhánh mặc định",
    help: "YuCrew dùng nhánh này làm gốc cho công việc. Bạn có thể đổi sau.",
    connect: "Nối repository",
    missing: "Cấp quyền đọc, đẩy thay đổi và mở pull request để nối repository.",
    missingRead: "Thiếu quyền đọc repository.",
    missingPush: "Thiếu quyền đẩy thay đổi.",
    missingPr: "Thiếu quyền mở pull request.",
    blocked: "Bạn không có quyền ghi. Thao tác này đã bị vô hiệu hóa.",
    connected: "Đã nối repository",
    simulated:
      "GitHub đang ở chế độ mô phỏng. Chưa kiểm tra và chưa nối repository. Bật GitHub thật trong cài đặt để tiếp tục ở lần truy cập sau.",
    enable: "Bật GitHub thật",
    next: "Tiếp theo: kiểm và bật CLI, thêm tài khoản rồi tạo yêu cầu đầu tiên.",
    cli: "Đến CLI và tài khoản",
    edit: "Sửa",
    branchRequired: "Nhập nhánh mặc định.",
    failed: "Chưa nối được repository. Kiểm tra nhánh và quyền rồi thử lại.",
    already: "Repository này đã được nối với project khác. Sửa bước 1 để chọn repository khác.",
    offline: "Không có kết nối. Kết nối lại rồi tiếp tục.",
  },
} as const;

export function ExistingRepositoryStepThree({
  state,
  locale,
}: {
  state: ExistingProjectState;
  locale: Locale;
}) {
  const m = text[locale];
  const writable = useWritable();
  const { status } = useStudio();
  const permissions = state.check?.permissions ?? state.connected?.permissions;
  const completeAccess =
    permissions?.can_read === true && permissions.can_push === true && permissions.can_open_pr === true;
  const simulated = Boolean(state.tokenStatus?.stored && state.tokenStatus.simulated);
  const missingAccess = [
    permissions?.can_read === false ? m.missingRead : null,
    permissions?.can_push === false ? m.missingPush : null,
    permissions?.can_open_pr === false ? m.missingPr : null,
  ].filter((item) => item !== null);
  const done = Boolean(state.connected && !state.editingConnected);
  if (simulated) {
    return (
      <div className="space-y-3 rounded-md border border-warning/40 bg-warning/5 p-4 text-sm" role="status">
        <p>{m.simulated}</p>
        <a
          href="/admin/settings"
          className="inline-block text-link underline underline-offset-4 focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring"
        >
          {m.enable}
        </a>
      </div>
    );
  }
  if (done && state.connected) {
    return (
      <div className="min-w-0 space-y-4" role="status">
        <div className="space-y-2 rounded-md border border-success/40 bg-success/5 p-4">
          <strong className="block">✓ {m.connected}</strong>
          <p className="break-words text-sm">
            {state.name} · {state.connected.url} · {m.branch}: {state.connected.default_branch}
          </p>
          <p className="text-sm text-muted-foreground">{m.next}</p>
          <a
            href="/workspace/runtime"
            className="inline-block text-link underline underline-offset-4 focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring"
          >
            {m.cli}
          </a>
        </div>
        <Button type="button" variant="outline" onClick={() => state.setEditingConnected(true)}>
          {m.edit}
        </Button>
      </div>
    );
  }
  return (
    <section className="min-w-0 space-y-4" aria-labelledby="existing-step-three-title">
      <label className="flex min-w-0 flex-col gap-1.5 text-sm font-medium">
        <span>{m.branch}</span>
        <Input
          value={state.branch}
          maxLength={255}
          aria-invalid={state.fieldError === "branch"}
          aria-describedby={state.fieldError === "branch" ? "existing-branch-error" : undefined}
          onChange={(event) => state.setBranch(event.target.value)}
          disabled={state.busy || !writable}
        />
        {state.fieldError === "branch" && (
          <span id="existing-branch-error" role="alert" className="block text-danger">
            {m.branchRequired}
          </span>
        )}
      </label>
      <p className="text-sm text-muted-foreground">{m.help}</p>
      {!writable && (
        <p className="text-sm text-warning" role="status">
          {status === "offline" || state.error === "offline" ? m.offline : m.blocked}
        </p>
      )}
      {!completeAccess && (
        <div className="space-y-1 text-sm text-warning" role="status">
          <p>{m.missing}</p>
          {missingAccess.map((item) => (
            <p key={item}>{item}</p>
          ))}
        </div>
      )}
      {state.error && (
        <p className="text-sm text-danger" role="alert">
          {state.error === "offline"
            ? m.offline
            : state.error === "repository_already_bound"
              ? m.already
              : m.failed}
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
      <Button
        type="button"
        disabled={!writable || !completeAccess || state.busy}
        onClick={() => void state.connect()}
      >
        {state.busy ? "…" : m.connect}
      </Button>
    </section>
  );
}
