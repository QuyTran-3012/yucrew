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
