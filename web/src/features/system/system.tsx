"use client";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/page-header";
import { StatusBadge } from "@/components/status-badge";
import { stageLabel } from "@/lib/registry";
import { duration } from "./messages";
import { useSystem } from "./use-system";
import { Services } from "./services";
import { SystemDialogs } from "./dialogs";
import { Backups } from "./backups";
import { Restore, RestoreCommands } from "./restore";

export function System() {
  const system = useSystem();
  const {
    state,
    t,
    view,
    disabled,
    reason,
    client,
    checkKey: checkKeyRef,
    watch,
    fail,
    setMessage,
    old,
    date,
    locale,
    size,
    setDialogMessage,
    key: keyRef,
    setDialog,
    loadCleanup,
    message,
  } = system;
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader
        title={t("Docker & hệ thống", "Docker & system")}
        description={t(
          "Dịch vụ của YuCrew trên máy này, sao lưu và khôi phục. Container của dự án khác không hiện ở đây.",
          "YuCrew services on this computer, backup and restore. Containers of other projects are not shown.",
        )}
        actions={
          view ? (
            <Button
              variant="outline"
              disabled={disabled}
              title={disabled ? reason : undefined}
              onClick={() => {
                if (!client) return;
                setMessage("");
                void client
                  .systemCheck(checkKeyRef.current)
                  .then((r) => {
                    checkKeyRef.current = crypto.randomUUID();
                    return watch(r.commandId);
                  })
                  .catch((error) => fail(error, "page"));
              }}
            >
              {t("Kiểm lại", "Check again")}
            </Button>
          ) : undefined
        }
      />
      {state === "not_supported" && (
        <p role="status">
          {t("Máy chủ này chưa hỗ trợ trang hệ thống.", "This server does not support the system page yet.")}
        </p>
      )}
      {state === "not_allowed" && (
        <p role="alert">{t("Bạn không có quyền xem trang này.", "You do not have access to this page.")}</p>
      )}
      <p aria-live="polite">{message}</p>
      {state === "loading" && <p>{t("Đang tải…", "Loading…")}</p>}
      {state === "error" && <p role="alert">{t("Không tải được dữ liệu.", "Could not load data.")}</p>}
      {view && (
        <>
          {(disabled || old) && (
            <p role="status" className="rounded-lg border border-border bg-muted p-4">
              {old ? t(`Không cập nhật được từ ${date(old)}.`, `Refresh failed since ${date(old)}.`) : reason}{" "}
              {view.stale &&
                view.checkedAt &&
                t(
                  `Không phản hồi từ ${date(view.checkedAt)}.`,
                  `Not responding since ${date(view.checkedAt)}.`,
                )}
            </p>
          )}
          {view.pauseReason === "restored" && (
            <Restore
              view={view}
              disabled={disabled}
              reason={reason}
              checked={system.restoreChecks}
              onChecked={(index, value) =>
                system.setRestoreChecks((current) => {
                  const next: [boolean, boolean, boolean] = [...current];
                  next[index] = value;
                  return next;
                })
              }
              onResume={system.resume}
              busy={system.restoreBusy}
              date={date}
              t={t}
            />
          )}
          <Backups
            backups={view.backups}
            storage={view.storage}
            disabled={disabled}
            reason={reason}
            busy={system.backupBusy}
            action={system.backupAction}
            retryAction={system.backupRetryAction}
            message={system.backupMessage}
            date={date}
            size={size}
            t={t}
            onBackup={() => void system.backup()}
            onCheck={() => void system.backup(true)}
          />
          <RestoreCommands t={t} />
          <Services system={system} />
          <div className="grid min-w-0 gap-4 lg:grid-cols-2">
            <section className="space-y-3 rounded-xl border border-border bg-card p-4">
              <h2 className="font-semibold">
                {t("Hộp của agent", "Agent boxes")} · {view.boxes.length} / {view.boxLimit}
              </h2>
              {view.boxes.length ? (
                view.boxes.map((box) => (
                  <div
                    key={box.runId}
                    className="flex min-w-0 items-start justify-between gap-2 border-t border-border py-2"
                  >
                    <div className="min-w-0">
                      <strong>
                        {stageLabel(box.stageId, locale)} ·{" "}
                        <Link
                          className="text-link underline"
                          href={`/runs/${encodeURIComponent(box.requestKey)}?project=${encodeURIComponent(box.projectId)}`}
                        >
                          {box.requestKey}
                        </Link>
                      </strong>
                      <p className="text-sm text-muted-foreground">
                        {box.accountLabel ?? t("Chưa có số liệu", "No data")} ·{" "}
                        {box.model ?? t("Chưa có số liệu", "No data")}
                      </p>
                    </div>
                    <span className="text-sm text-muted-foreground" title={date(box.since)}>
                      {duration(box.since, view.checkedAt, locale)}
                    </span>
                  </div>
                ))
              ) : (
                <p>{t("Chưa có số liệu", "No data")}</p>
              )}
            </section>
            <section className="space-y-3 rounded-xl border border-border bg-card p-4">
              <h2 className="font-semibold">{t("Dung lượng", "Storage")}</h2>
              <dl className="grid grid-cols-2 gap-2">
                <dt>Image</dt>
                <dd className="text-right">{size(view.storage?.imagesBytes)}</dd>
                <dt>{t("Dữ liệu", "Data")}</dt>
                <dd className="text-right">{size(view.storage?.dataBytes)}</dd>
                <dt>{t("Có thể dọn", "Can be cleaned")}</dt>
                <dd className="text-right">{size(view.storage?.cleanableBytes)}</dd>
              </dl>
              <Button
                variant="outline"
                disabled={disabled}
                title={disabled ? reason : undefined}
                onClick={() => {
                  setMessage("");
                  setDialogMessage("");
                  keyRef.current = crypto.randomUUID();
                  setDialog("cleanup");
                  void loadCleanup().catch((error) => fail(error));
                }}
              >
                {t("Xem và dọn đồ thừa", "Review and clean")}
              </Button>
            </section>
            <section className="space-y-3 rounded-xl border border-border bg-card p-4">
              <h2 className="font-semibold">{t("CLI và công cụ", "CLIs and tools")}</h2>
              {view.tools.map((tool) => (
                <div
                  key={tool.id}
                  className="flex flex-wrap items-center justify-between gap-2 border-t border-border py-2 [&>span]:max-w-full [&>span]:whitespace-normal"
                >
                  <p>
                    <strong>
                      {
                        {
                          codex: "Codex",
                          claude: "Claude Code",
                          gitleaks: t("Quét khóa bí mật", "Secret scanner"),
                          semgrep: t("Quét lỗi bảo mật", "Security scanner"),
                          browser: t("Trình duyệt kiểm thử", "Test browser"),
                        }[tool.id]
                      }
                    </strong>{" "}
                    <span className="text-muted-foreground">
                      {
                        {
                          gitleaks: "Gitleaks",
                          semgrep: "Semgrep",
                          browser: "Chrome",
                          codex: "",
                          claude: "",
                        }[tool.id]
                      }{" "}
                      {tool.version ??
                        (tool.id === "codex" || tool.id === "claude" ? t("Chưa có số liệu", "No data") : "")}
                    </span>
                  </p>
                  <StatusBadge
                    code={
                      tool.state === "ready" ? "ready" : tool.state === "outdated" ? "outdated" : "unknown"
                    }
                    label={
                      tool.state === "ready"
                        ? t("Sẵn sàng", "Ready")
                        : tool.state === "missing"
                          ? t("Chưa có", "Missing")
                          : t("Đã cũ", "Outdated")
                    }
                  />
                </div>
              ))}
            </section>
          </div>
        </>
      )}
      {view && <SystemDialogs system={system} />}
    </div>
  );
}
