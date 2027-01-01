import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { StatusBadge } from "@/components/status-badge";
import type { SystemBackup, SystemView } from "@/lib/system";

type Text = (vi: string, en: string) => string;

export function Backups({
  backups,
  storage,
  disabled,
  reason,
  busy,
  action,
  retryAction,
  message,
  date,
  size,
  t,
  onBackup,
  onCheck,
}: {
  backups: SystemBackup[];
  storage: SystemView["storage"];
  disabled: boolean;
  reason: string;
  busy: boolean;
  action: "backup" | "check";
  retryAction: "backup" | "check" | null;
  message: string;
  date: (value: string | null) => string;
  size: (value: number | null | undefined) => string;
  t: Text;
  onBackup: () => void;
  onCheck: () => void;
}) {
  const [confirmation, setConfirmation] = useState<"backup" | "check" | null>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const nearlyFull =
    storage?.freeBytes != null &&
    storage.backupEstimateBytes != null &&
    storage.freeBytes < storage.backupEstimateBytes;
  return (
    <section className="min-w-0 space-y-4 rounded-xl border border-border bg-card p-4">
      {nearlyFull && (
        <div className="rounded-lg border border-warning bg-warning-surface p-3" role="status">
          <strong>{t("Ổ lưu bản sao gần đầy", "Backup disk nearly full")}</strong>
          <p className="mt-1 text-sm">
            {t(
              "Giải phóng dung lượng trước khi sao lưu. Trên máy, có thể xóa thủ công bản sao cũ sau khi xác nhận còn bản sao ngoài máy đã kiểm đạt; giữ bản trước cập nhật cho tới khi đã kiểm xong.",
              "Free space before backing up. On the machine, older backups may be deleted manually after confirming a verified off-machine copy exists; keep the pre-update backup until review is complete.",
            )}
          </p>
        </div>
      )}
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 className="font-semibold">{t("Bản sao lưu", "Backups")}</h2>
          <p className="text-sm text-muted-foreground">
            {t("Nên giữ một bản trên ổ đĩa khác.", "Keep a copy on a separate disk.")}
          </p>
        </div>
        <Button
          variant="outline"
          disabled={disabled || busy || (retryAction !== null && retryAction !== "backup")}
          title={
            disabled
              ? reason
              : retryAction === "check"
                ? t("Hoàn tất lệnh kiểm tra đang chờ trước.", "Retry the pending verification command first.")
                : undefined
          }
          onClick={(event) => {
            returnFocus.current = event.currentTarget;
            setConfirmation("backup");
          }}
        >
          {retryAction === "backup"
            ? t("Gửi lại lệnh sao lưu", "Retry backup command")
            : t("Sao lưu ngay", "Back up now")}
        </Button>
      </div>
      {disabled && <p className="text-sm text-muted-foreground">{reason}</p>}
      {busy ? (
        <div className="space-y-2 rounded-lg border border-border p-3" role="status" aria-live="polite">
          <strong>
            {action === "check"
              ? t("Đang kiểm tra bản sao lưu", "Checking backups")
              : t("Đang sao lưu", "Backup in progress")}
          </strong>
          <p className="text-sm text-muted-foreground">
            {t(
              action === "check"
                ? "Đọc từng bản sao → kiểm dữ liệu → ghi kết quả"
                : "Chuẩn bị → sao lưu dữ liệu → kiểm bản sao → ghi kết quả",
              action === "check"
                ? "Read each backup → verify data → record results"
                : "Prepare → back up data → verify backup → record result",
            )}
          </p>
          <div className="h-2 overflow-hidden rounded bg-muted">
            <div className="h-full w-2/3 animate-pulse rounded bg-primary" />
          </div>
        </div>
      ) : message ? (
        <p className="text-sm" role="status">
          {message}
        </p>
      ) : null}
      {backups.length === 0 ? (
        <p className="border-t border-border pt-3 text-sm text-muted-foreground">
          {t("Chưa có bản sao lưu.", "No backups yet.")}
        </p>
      ) : (
        <div className="min-w-0 space-y-2">
          {backups.map((backup) => (
            <div
              key={backup.name}
              className="grid min-w-0 gap-3 border-t border-border pt-3 sm:grid-cols-[minmax(0,1.4fr)_minmax(5rem,.8fr)_minmax(4rem,.5fr)_minmax(7rem,.8fr)_auto] sm:items-center"
            >
              <div className="min-w-0">
                <span className="text-xs text-muted-foreground">{t("Ngày", "Date")}</span>
                <p className="break-words">{date(backup.createdAt)}</p>
              </div>
              <div className="min-w-0">
                <span className="text-xs text-muted-foreground">{t("Kích thước", "Size")}</span>
                <p>{size(backup.sizeBytes)}</p>
              </div>
              <div className="min-w-0">
                <span className="text-xs text-muted-foreground">{t("Phiên bản", "Version")}</span>
                <p className="break-words">
                  {backup.productVersion ?? backup.schemaRevision ?? t("Chưa có số liệu", "No data")}
                </p>
              </div>
              <div className="min-w-0 space-y-1">
                <span className="text-xs text-muted-foreground">{t("Kết quả kiểm", "Check result")}</span>
                <StatusBadge
                  code={backup.result === "ok" ? "ready" : backup.result === "failed" ? "failed" : "unknown"}
                  label={
                    backup.result === "ok"
                      ? t("Kiểm đạt", "Passed")
                      : backup.result === "failed"
                        ? t("Kiểm thất bại", "Failed")
                        : t("Chưa kiểm", "Not checked")
                  }
                />
                {backup.result === "failed" && (
                  <p className="text-sm text-destructive">
                    {t("Không đọc được bản sao.", "Backup could not be read.")}
                  </p>
                )}
              </div>
              <Button
                variant="outline"
                size="sm"
                disabled={disabled || busy || (retryAction !== null && retryAction !== "check")}
                title={
                  disabled
                    ? reason
                    : retryAction === "backup"
                      ? t("Hoàn tất lệnh sao lưu đang chờ trước.", "Retry the pending backup command first.")
                      : undefined
                }
                onClick={(event) => {
                  returnFocus.current = event.currentTarget;
                  setConfirmation("check");
                }}
              >
                {t("Kiểm lại", "Check again")}
              </Button>
            </div>
          ))}
        </div>
      )}
      <Dialog
        open={confirmation !== null}
        onOpenChange={(open) => {
          if (!open) {
            setConfirmation(null);
            window.setTimeout(() => returnFocus.current?.focus(), 0);
          }
        }}
      >
        <DialogContent
          className="max-w-lg"
          onCloseAutoFocus={(event) => {
            const target = returnFocus.current;
            if (target?.isConnected) {
              event.preventDefault();
              target.focus();
            }
          }}
        >
          <DialogTitle>
            {confirmation === "check"
              ? t("Kiểm tra bản sao lưu", "Verify backups")
              : t("Sao lưu ngay", "Back up now")}
          </DialogTitle>
          <DialogDescription>
            {confirmation === "check"
              ? t("Kiểm tra lại các bản sao lưu đã lưu.", "Verify the saved backups again.")
              : t(
                  "Tạo bản sao lưu và kiểm tra bản sao trước khi ghi kết quả.",
                  "Create a backup and verify it before recording the result.",
                )}
          </DialogDescription>
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={() => setConfirmation(null)}>
              {t("Hủy", "Cancel")}
            </Button>
            <Button
              onClick={() => {
                const action = confirmation;
                setConfirmation(null);
                if (action === "check") onCheck();
                else if (action === "backup") onBackup();
              }}
            >
              {confirmation === "check" ? t("Kiểm lại", "Check again") : t("Sao lưu ngay", "Back up now")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </section>
  );
}
