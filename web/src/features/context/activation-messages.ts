export const activationMessages = {
  en: {
    approval: "Approve draft",
    check: "Check the draft first.",
    applies: "Applies to requests created after approval. Running requests keep their version.",
    reason: "Reason",
    reasonMissing: "Enter a reason of 1–500 characters.",
    share: (project: string) => `Text learned in ${project} will be used in every project.`,
    shareMissing: "Confirm sharing for every project.",
    evalConfirm: "I approve this draft without an evaluation.",
    evalMissing: "Confirm approval without an evaluation.",
    evalExplanation:
      "No one has measured how well agents work with this version; it applies only to new requests and can be rolled back in History.",
    approve: (n: number) => `Approve version ${n}`,
    library: "Library",
    noLibrary: "No library",
    libraryRevoked: "Cannot roll back: Library usage rights were withdrawn.",
    history: "History",
    empty: "No history yet.",
    revision: "Revision",
    version: "Version",
    action: "Action",
    actor: "Approved by",
    date: "Date",
    evaluation: "Evaluation",
    evaluated: "Evaluated",
    unevaluated: "Not evaluated",
    missing: "No data",
    inUse: "In use",
    unavailable: "Not available: its content is missing",
    rollback: "Roll back",
    rollbackInfo:
      "Every agent goes back to this version, not only this stage. Running requests keep their version.",
    installed: "Use the installed version",
    discard: "Approved edits stop being used.",
    installedEval: "I approve without an evaluation.",
    more: "Load more",
    cancel: "Cancel",
  },
  vi: {
    approval: "Duyệt bản nháp",
    check: "Hãy kiểm tra bản nháp trước.",
    applies: "Áp dụng cho request tạo sau khi duyệt. Request đang chạy giữ phiên bản của mình.",
    reason: "Lý do",
    reasonMissing: "Nhập lý do từ 1–500 ký tự.",
    share: (project: string) => `Văn bản học từ ${project} sẽ được dùng trong mọi project.`,
    shareMissing: "Xác nhận chia sẻ cho từng project.",
    evalConfirm: "Tôi duyệt bản nháp này khi chưa có đánh giá.",
    evalMissing: "Xác nhận duyệt khi chưa có đánh giá.",
    evalExplanation:
      "Chưa ai đo hiệu quả làm việc của agent với phiên bản này; phiên bản chỉ áp dụng cho request mới và có thể quay lại trong Lịch sử.",
    approve: (n: number) => `Duyệt phiên bản ${n}`,
    library: "Thư viện",
    noLibrary: "Chưa có thư viện",
    libraryRevoked: "Không thể quay lại: quyền sử dụng Thư viện đã thu hồi.",
    history: "Lịch sử",
    empty: "Chưa có lịch sử.",
    revision: "Revision",
    version: "Phiên bản",
    action: "Hành động",
    actor: "Người duyệt",
    date: "Ngày",
    evaluation: "Đánh giá",
    evaluated: "Đã đánh giá",
    unevaluated: "Chưa đánh giá",
    missing: "Chưa có số liệu",
    inUse: "Đang dùng",
    unavailable: "Không khả dụng: thiếu nội dung",
    rollback: "Quay lại",
    rollbackInfo:
      "Mọi agent quay lại phiên bản này, không chỉ stage này. Request đang chạy giữ phiên bản của mình.",
    installed: "Dùng phiên bản đã cài",
    discard: "Các chỉnh sửa đã duyệt sẽ ngừng được dùng.",
    installedEval: "Tôi duyệt khi chưa có đánh giá.",
    more: "Tải thêm",
    cancel: "Hủy",
  },
} as const;
const problems: Record<string, [string, string]> = {
  library_missing: [
    "The approved Library release is missing. Restore it before trying again.",
    "Thiếu bản phát hành Thư viện đã duyệt. Hãy khôi phục trước khi thử lại.",
  ],
  library_revoked: [
    "The Library release was withdrawn. Choose a release with valid usage rights.",
    "Bản phát hành Thư viện đã thu hồi. Hãy chọn bản còn quyền sử dụng.",
  ],
  base_changed: ["Review the draft on the current base.", "Hãy xem lại bản nháp trên bản gốc hiện tại."],
  check_failed: ["Fix the draft and run its checks again.", "Hãy sửa bản nháp và kiểm tra lại."],
  evaluation_missing: [
    "Evaluate the draft or confirm approval without evaluation.",
    "Hãy đánh giá bản nháp hoặc xác nhận duyệt khi chưa đánh giá.",
  ],
  evaluation_exists: [
    "Review the existing evaluation before approval.",
    "Hãy xem đánh giá hiện có trước khi duyệt.",
  ],
  evaluation_failed: [
    "Fix the failed evaluation and evaluate again.",
    "Hãy sửa lỗi đánh giá và đánh giá lại.",
  ],
  release_receipt_missing: [
    "Open Evaluations → Release to see what is missing before approval.",
    "Mở Đánh giá → Phát hành để xem còn thiếu gì trước khi duyệt.",
  ],
  share_confirmation_required: [
    "Confirm sharing for every source project.",
    "Hãy xác nhận chia sẻ cho từng project nguồn.",
  ],
  share_confirmation_stale: [
    "Review the current sources and confirm sharing again.",
    "Hãy xem nguồn hiện tại và xác nhận chia sẻ lại.",
  ],
  edited_version_active: [
    "Review the active edits before using the installed version.",
    "Hãy xem các chỉnh sửa đang dùng trước khi dùng bản đã cài.",
  ],
  version_never_active: [
    "Choose a version that was previously active.",
    "Hãy chọn phiên bản từng được sử dụng.",
  ],
  already_active: [
    "Choose a different version; this version is already in use.",
    "Hãy chọn phiên bản khác; phiên bản này đang được dùng.",
  ],
  snapshot_missing: [
    "Restore the missing snapshot before retrying.",
    "Hãy khôi phục snapshot bị thiếu trước khi thử lại.",
  ],
  snapshot_corrupt: [
    "Restore a valid snapshot before retrying.",
    "Hãy khôi phục snapshot hợp lệ trước khi thử lại.",
  ],
  snapshot_invalid: [
    "Choose a snapshot that passes the current checks.",
    "Hãy chọn snapshot đạt các kiểm tra hiện tại.",
  ],
  snapshot_incompatible: [
    "Choose a compatible snapshot before retrying.",
    "Hãy chọn snapshot tương thích trước khi thử lại.",
  ],
};
export function activationProblem(code: string, locale: "en" | "vi") {
  return (
    problems[code]?.[locale === "en" ? 0 : 1] ??
    (locale === "en" ? `Review the problem and try again (${code}).` : `Hãy xem lỗi và thử lại (${code}).`)
  );
}
export const validReason = (reason: string) =>
  reason.length <= 500 && reason.trim().length > 0 && !reason.includes("\0");
