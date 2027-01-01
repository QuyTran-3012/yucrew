export function errorMessage(code: string, t: (vi: string, en: string) => string) {
  const messages: Record<string, string> = {
    owner_required: t("Chỉ chủ sở hữu được thực hiện.", "Only the owner can do this."),
    not_supported: t("Thao tác này chưa được hỗ trợ.", "This action is not supported."),
    not_found: t("Không tìm thấy lệnh.", "The command was not found."),
    precondition_required: t("Cần tải lại trạng thái trước.", "Refresh the state first."),
    idempotency_conflict: t(
      "Khóa lệnh đã được dùng cho yêu cầu khác.",
      "This command key was used for another request.",
    ),
    cleanup_changed: t("Danh sách đã thay đổi, đã tải lại.", "The list changed and was reloaded."),
    stale_revision: t("Trạng thái đã thay đổi, hãy xem lại.", "The state changed, please look again."),
    manager_offline: t("Bộ quản lý Docker đang ngoại tuyến.", "The Docker manager is offline."),
    already_running: t("Một lệnh đang chạy.", "A command is already running."),
    expired: t("Lệnh đã hết hạn.", "The command expired."),
    docker_error: t("Docker không thực hiện được lệnh.", "Docker could not complete the command."),
    certify_image_missing: t(
      "Chưa có image kiểm CLI. Hãy cập nhật bản cài rồi thử lại.",
      "The image that checks the CLI is missing. Update the installation and try again.",
    ),
    certification_stopped: t("Đã dừng kiểm CLI.", "The CLI check was stopped."),
    certification_failed: t("Kiểm CLI không đạt.", "The CLI check failed."),
    backup_no_space: t(
      "Không đủ dung lượng để tạo bản sao lưu. Hãy giải phóng dung lượng rồi thử lại.",
      "There is not enough free space to create a backup. Free space and try again.",
    ),
    backup_failed: t(
      "Sao lưu thất bại. Các bản sao lưu cũ vẫn được giữ; hãy kiểm tra dung lượng rồi thử lại.",
      "Backup failed. Existing backups are retained; check disk space and try again.",
    ),
    backup_check_failed: t(
      "Kiểm tra bản sao lưu thất bại. Hãy kiểm tra lại bản sao lưu.",
      "Backup verification failed. Check the backup again.",
    ),
    timer_offline: t(
      "Bộ hẹn giờ sao lưu chưa phản hồi. Hãy kiểm tra dịch vụ rồi thử lại.",
      "The backup timer has not responded. Check the service and try again.",
    ),
    restore_checks_required: t(
      "Hãy hoàn tất cả ba xác nhận sau khôi phục.",
      "Complete all three restore confirmations.",
    ),
    restore_failed: t("Khôi phục thất bại.", "Restore failed."),
    restore_not_found: t("Không tìm thấy bản sao lưu.", "The backup was not found."),
    timer_interrupted: t(
      "Bộ hẹn giờ bị gián đoạn khi thực hiện lệnh. Hãy kiểm tra trạng thái rồi thử lại.",
      "The timer was interrupted while running the command. Check the status before trying again.",
    ),
    missing_blob: t(
      "Thiếu dữ liệu của bản sao lưu. Hãy chọn bản khác hoặc kiểm tra ổ lưu trữ.",
      "Backup data is missing. Choose another backup or check the storage disk.",
    ),
    key_file_unreadable: t(
      "Không đọc được tệp khóa khôi phục. Hãy kiểm tra quyền truy cập rồi thử lại.",
      "The recovery key file could not be read. Check its permissions and try again.",
    ),
    reconciliation_required: t(
      "Cần đối soát các thao tác GitHub còn dang dở trước khi cho dịch vụ chạy lại.",
      "Reconcile unfinished GitHub operations before resuming services.",
    ),
    schema_revision_mismatch: t(
      "Bản sao lưu dùng phiên bản dữ liệu không tương thích với bản cài này.",
      "The backup uses a data version that is incompatible with this installation.",
    ),
    response_lost: t(
      "Chưa nhận được kết quả. Hãy kiểm tra trạng thái trước khi gửi lại.",
      "The result was not received. Check the status before trying again.",
    ),
  };
  return (
    messages[code] ??
    t("Không thể hoàn tất. Hãy thử lại.", "Could not complete the request. Please try again.")
  );
}
export function duration(since: string, checkedAt: string | null, locale: string) {
  const minutes = Math.floor(
    Math.max(0, new Date(checkedAt ?? new Date()).getTime() - new Date(since).getTime()) / 60000,
  );
  const hours = Math.floor(minutes / 60);
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit: hours ? "hour" : "minute",
    unitDisplay: hours || locale === "vi" ? "long" : "short",
  }).format(hours || minutes);
}
