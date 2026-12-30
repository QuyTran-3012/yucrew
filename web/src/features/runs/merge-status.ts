export const mergeReasonSentences = {
  merge_off: ["Merging is turned off.", "Đang tắt tính năng hợp nhất."],
  restore_not_rehearsed: ["A backup restore has not been rehearsed.", "Chưa diễn tập khôi phục bản sao lưu."],
  protection_unreadable: [
    "GitHub branch protection could not be read.",
    "Không đọc được bảo vệ nhánh trên GitHub.",
  ],
  protection_missing: [
    "The target branch has no required protection.",
    "Nhánh đích chưa có bảo vệ bắt buộc.",
  ],
  protection_bypassable: [
    "The GitHub token can bypass branch protection.",
    "Token GitHub có thể bỏ qua bảo vệ nhánh.",
  ],
  merge_queue_unsupported: ["This merge queue is not supported.", "Hàng đợi hợp nhất này chưa được hỗ trợ."],
  branch_not_strict: [
    "The target branch does not require an up-to-date base.",
    "Nhánh đích không yêu cầu cập nhật theo nhánh gốc.",
  ],
  required_suites: [
    "The target branch has no required checks.",
    "Nhánh đích chưa có phép kiểm bắt buộc nào.",
  ],
  branch_up_to_date: [
    "The target branch moved past the version that was checked.",
    "Nhánh đích đã đi tiếp so với bản đã được kiểm.",
  ],
  match_head_commit: [
    "The pull request is not open at the commit that was checked.",
    "Pull request không còn mở ở đúng commit đã được kiểm.",
  ],
  protected_branch: ["The target branch is not protected.", "Nhánh đích chưa được bảo vệ."],
  refused: ["GitHub refused the request.", "GitHub đã từ chối yêu cầu."],
  base_moved: [
    "The target branch moved; checks are running again.",
    "Nhánh đích đã thay đổi; các phép kiểm đang chạy lại.",
  ],
  head_changed: [
    "The pull request head changed after approval.",
    "Head của pull request đã đổi sau khi duyệt.",
  ],
  base_branch_changed: [
    "The pull request now targets a different branch.",
    "Pull request hiện nhắm tới nhánh khác.",
  ],
  repository_changed: ["The repository changed after approval.", "Kho mã đã đổi sau khi duyệt."],
  repository_unavailable: [
    "The repository is unavailable or cannot be updated.",
    "Kho mã không khả dụng hoặc không thể cập nhật.",
  ],
  pull_changed: ["The pull request changed after it was checked.", "Pull request đã đổi sau khi kiểm tra."],
  pull_closed: ["The pull request is closed.", "Pull request đã đóng."],
  pull_merged: ["The pull request is already merged.", "Pull request đã được hợp nhất."],
  merge_failed: ["GitHub refused the merge.", "GitHub đã từ chối hợp nhất."],
  forbidden: [
    "GitHub refused this action because it is not allowed.",
    "GitHub từ chối thao tác vì không được phép.",
  ],
  unknown_outcome: [
    "The result is not known yet; YuCrew will check again.",
    "Chưa rõ kết quả; YuCrew sẽ kiểm tra lại.",
  ],
} as const;

export type MergeState = "none" | "waiting" | "merging" | "unknown" | "merged";
export function mergeStatusSentence(state: MergeState, locale: "en" | "vi") {
  const en = {
    none: "No merge is waiting.",
    waiting: "Approved and waiting for GitHub to merge.",
    merging: "YuCrew is merging this pull request on GitHub.",
    unknown: "The merge result is not known yet; YuCrew will check again.",
    merged: "The pull request is merged.",
  } as const;
  const vi = {
    none: "Không có lượt hợp nhất nào đang chờ.",
    waiting: "Đã duyệt và đang chờ GitHub hợp nhất.",
    merging: "YuCrew đang hợp nhất pull request trên GitHub.",
    unknown: "Chưa rõ kết quả hợp nhất; YuCrew sẽ kiểm tra lại.",
    merged: "Pull request đã được hợp nhất.",
  } as const;
  return (locale === "vi" ? vi : en)[state];
}

export function mergeReasonText(code: string, locale: "en" | "vi") {
  const known = mergeReasonSentences[code as keyof typeof mergeReasonSentences];
  if (known) return known[locale === "vi" ? 1 : 0];
  if (code.startsWith("check_"))
    return locale === "vi"
      ? `Phép kiểm GitHub chưa đạt (${code}).`
      : `A GitHub check is not passing (${code}).`;
  return locale === "vi" ? `Chưa thể hợp nhất (mã ${code}).` : `Merge is blocked (code ${code}).`;
}
