import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import type { SystemView } from "@/lib/system";

type Text = (vi: string, en: string) => string;

export function Restore({
  view,
  disabled,
  reason,
  checked,
  onChecked,
  onResume,
  busy,
  date,
  t,
}: {
  view: SystemView;
  disabled: boolean;
  reason: string;
  checked: [boolean, boolean, boolean];
  onChecked: (index: number, value: boolean) => void;
  onResume: () => void;
  busy: boolean;
  date: (value: string | null) => string;
  t: Text;
}) {
  const [confirmationOpen, setConfirmationOpen] = useState(false);
  const returnFocus = useRef<HTMLElement | null>(null);
  const checks = [
    t("Kiểm tra project, request và dữ liệu vừa khôi phục.", "Review restored projects, requests and data."),
    t(
      "Đối soát pull request và commit trên GitHub trước khi tiếp tục.",
      "Reconcile GitHub pull requests and commits before continuing.",
    ),
    t(
      "Đăng nhập hoặc nhập key lại cho tài khoản và chạy Check.",
      "Sign in or re-enter account keys and run Check again.",
    ),
  ];
  return (
    <section className="min-w-0 space-y-3 rounded-xl border border-warning bg-warning-surface p-4">
      <div>
        <h2 className="font-semibold">
          {t(
            "Sau khôi phục: dịch vụ đang chờ, chỉ đọc",
            "After restore: services are waiting in read-only mode",
          )}
        </h2>
        <p className="text-sm">
          {t("Kiểm tra từng việc trước khi cho chạy lại.", "Review each item before resuming.")}
        </p>
        {view.restoredAt && <p className="text-sm text-muted-foreground">{date(view.restoredAt)}</p>}
      </div>
      {checks.map((label, index) => (
        <label key={label} className="flex min-w-0 items-start gap-3 border-t border-border/50 pt-3 text-sm">
          <Checkbox
            checked={checked[index]}
            onChange={(event) => onChecked(index, event.target.checked)}
            className="mt-1 shrink-0"
          />
          <span className="min-w-0 break-words">{label}</span>
        </label>
      ))}
      {view.restoreReview.requestsWithOpenPullRequests > 0 && (
        <p className="text-sm">
          {t("Pull request cần đối soát", "Pull requests to reconcile")}:{" "}
          {view.restoreReview.requestsWithOpenPullRequests}
        </p>
      )}
      {view.restoreReview.requestsWithUnfinishedGithubOperations > 0 && (
        <p className="text-sm">
          {t("Thao tác GitHub chưa xong", "Unfinished GitHub operations")}:{" "}
          {view.restoreReview.requestsWithUnfinishedGithubOperations}
        </p>
      )}
      <Button
        disabled={disabled || busy || !checked.every(Boolean)}
        title={
          disabled
            ? reason
            : !checked.every(Boolean)
              ? t("Chưa kiểm đủ ba việc sau khôi phục", "Complete all three restore checks")
              : undefined
        }
        onClick={(event) => {
          returnFocus.current = event.currentTarget;
          setConfirmationOpen(true);
        }}
      >
        {busy ? t("Đang cho chạy lại…", "Resuming…") : t("Cho chạy lại", "Resume services")}
      </Button>
      {disabled && <p className="text-sm text-muted-foreground">{reason}</p>}
      <Dialog open={confirmationOpen} onOpenChange={setConfirmationOpen}>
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
          <DialogTitle>{t("Cho dịch vụ chạy lại?", "Resume services?")}</DialogTitle>
          <DialogDescription>
            {t(
              "Ba mục đã được xác nhận. Dịch vụ sẽ tiếp tục xử lý dữ liệu đã khôi phục.",
              "All three checks are confirmed. Services will resume processing the restored data.",
            )}
          </DialogDescription>
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={() => setConfirmationOpen(false)}>
              {t("Hủy", "Cancel")}
            </Button>
            <Button
              disabled={busy}
              onClick={() => {
                setConfirmationOpen(false);
                onResume();
              }}
            >
              {busy ? t("Đang cho chạy lại…", "Resuming…") : t("Xác nhận cho chạy lại", "Confirm resume")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </section>
  );
}

export function RestoreCommands({ t }: { t: Text }) {
  const restoreCommand = "./yucrew restore <backup-name>";
  const passwordCommand = "./yucrew admin owner-recover --recovery-file <recovery-file>";
  return (
    <section className="min-w-0 space-y-4 rounded-xl border border-border bg-card p-4">
      <div>
        <h2 className="font-semibold">{t("Khôi phục dữ liệu và mật khẩu", "Restore data and password")}</h2>
        <p className="mt-1 text-sm text-muted-foreground">
          {t(
            "Hai việc này vẫn làm trong terminal vì cần quyền trực tiếp trên máy và bảo vệ quyền truy cập.",
            "These remain terminal operations because they require direct access to the machine and protected credentials.",
          )}
        </p>
      </div>
      <div className="min-w-0 space-y-2 border-t border-border pt-3">
        <strong>{t("Khôi phục dữ liệu", "Restore data")}</strong>
        <p className="text-sm">
          {t(
            "Lệnh thay dữ liệu hiện tại bằng bản sao và tạm dừng xử lý; trước tiên tạo một bản sao trạng thái hiện tại. Chọn bản phù hợp và làm theo hướng dẫn vận hành.",
            "This replaces current data with the backup and pauses processing; it first backs up the current state. Choose a suitable backup and follow the operations guide.",
          )}
        </p>
        <code className="block overflow-x-auto rounded bg-muted p-2 text-sm">{restoreCommand}</code>
        <CopyCommand
          command={restoreCommand}
          label={t("Sao chép lệnh khôi phục", "Copy restore command")}
          t={t}
        />
      </div>
      <div className="min-w-0 space-y-2 border-t border-border pt-3">
        <strong>{t("Quên mật khẩu", "Forgot password")}</strong>
        <code className="block overflow-x-auto rounded bg-muted p-2 text-sm">{passwordCommand}</code>
        <CopyCommand
          command={passwordCommand}
          label={t("Sao chép lệnh mật khẩu", "Copy password command")}
          t={t}
        />
      </div>
      <p className="text-sm text-muted-foreground">
        {t(
          "Diễn tập khôi phục và ghi nhận vẫn thực hiện theo hướng dẫn trong terminal.",
          "Restore rehearsal and recording still follow the terminal instructions.",
        )}
      </p>
    </section>
  );
}

function CopyCommand({ command, label, t }: { command: string; label: string; t: Text }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      variant="outline"
      size="sm"
      onClick={() =>
        void navigator.clipboard
          .writeText(command)
          .then(() => setCopied(true))
          .catch(() => setCopied(false))
      }
    >
      {copied ? t("Đã chép.", "Copied.") : label}
    </Button>
  );
}
