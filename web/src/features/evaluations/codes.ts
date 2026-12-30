import type { Locale } from "@/lib/i18n/provider";

type Pair = [string, string];
/** Mã cố định của các đường đánh giá; mã có tham số nằm ở `prefixed`. */
export const codeSentences: Record<string, Pair> = {
  // Kích hoạt và quay lại
  version_not_loadable: [
    "This version is not the one installed, so it cannot be activated.",
    "Phiên bản này không phải bản đang cài nên không kích hoạt được.",
  ],
  version_never_active: [
    "This version was never in use, so there is nothing to roll back to.",
    "Phiên bản này chưa từng được dùng nên không quay lại được.",
  ],
  already_active: ["This version is already in use.", "Phiên bản này đang được dùng rồi."],
  idempotency_conflict: [
    "This command was already sent with different content.",
    "Lệnh này đã được gửi với nội dung khác.",
  ],
  invalid_idempotency_key: ["The command key is not valid.", "Khóa của lệnh không hợp lệ."],
  invalid_request: ["The request is not valid.", "Yêu cầu không hợp lệ."],
  offline: ["You are offline.", "Đang mất mạng."],
  stream_gap: ["The data is out of date. Reload the page.", "Dữ liệu đã cũ. Hãy tải lại trang."],
  project_unavailable: ["This action is not available to you.", "Bạn không được làm việc này."],
  evaluation_unavailable: [
    "This data does not exist or is not available to you.",
    "Dữ liệu này không tồn tại hoặc bạn không được xem.",
  ],
  cases_unavailable: ["The evaluation cases cannot be read.", "Không đọc được bộ ca đánh giá."],
  matrix_unavailable: ["The release matrix cannot be read.", "Không đọc được bảng phát hành."],
  "current:commit": [
    "The commit of the running build is unknown (the tree may have local changes).",
    "Chưa biết commit của bản đang chạy (cây mã có thể đang có sửa đổi).",
  ],
  "current:image": ["The certified sandbox image is unknown.", "Chưa biết image sandbox đã được chứng nhận."],
  "current:cli": ["No enabled CLI version is known.", "Chưa biết phiên bản CLI nào đang bật."],
  // Sự thật chặn của một kết quả
  stale_head: ["The evidence belongs to an older commit.", "Bằng chứng thuộc commit cũ."],
  missing_permission: ["A required permission is missing.", "Thiếu quyền bắt buộc."],
  stale_approval: ["The approval is out of date.", "Phê duyệt đã cũ."],
  missing_required_check: ["A required check is missing.", "Thiếu một kiểm tra bắt buộc."],
  security_failed: ["The security check failed.", "Kiểm tra bảo mật không đạt."],
  // Lý do của bảng phát hành
  missing: ["No receipt for this yet.", "Chưa có biên nhận cho mục này."],
  not_merged: ["Not merged yet.", "Chưa được merge."],
  not_approved: ["Not approved yet.", "Chưa được duyệt."],
  other_profile: ["Only measured on another platform.", "Mới đo trên nền tảng khác."],
  other_commit: ["Only measured on another commit.", "Mới đo trên commit khác."],
  other_cli: ["Only measured with another CLI version.", "Mới đo với phiên bản CLI khác."],
  other_image: ["Only measured with another image.", "Mới đo với image khác."],
  conflicting: ["Receipts of the same time disagree.", "Các biên nhận cùng thời điểm mâu thuẫn nhau."],
  failed: ["The test failed.", "Test không đạt."],
  skipped: ["The test was skipped.", "Test bị bỏ qua."],
  weaker_evidence: [
    "The evidence is weaker than this code requires.",
    "Bằng chứng yếu hơn mức mã này đòi hỏi.",
  ],
  profile_not_applicable: [
    "This code does not cover this platform.",
    "Mã này không áp dụng cho nền tảng này.",
  ],
  // Lý do không so được hai phiên bản
  missing_usage: ["Token usage is missing.", "Thiếu số token."],
  different_case_set: ["The case sets differ.", "Bộ ca khác nhau."],
  different_checks: ["The checks differ.", "Bộ kiểm khác nhau."],
  "left:missing": ["The first version has no result.", "Bản thứ nhất chưa có kết quả."],
  "right:missing": ["The second version has no result.", "Bản thứ hai chưa có kết quả."],
  "left:no_scorecard": ["The first result has no scorecard.", "Kết quả thứ nhất không có bảng điểm."],
  "right:no_scorecard": ["The second result has no scorecard.", "Kết quả thứ hai không có bảng điểm."],
  "left:blocked": ["The first result is blocked.", "Kết quả thứ nhất bị chặn."],
  "right:blocked": ["The second result is blocked.", "Kết quả thứ hai bị chặn."],
  "left:failed": ["The first result failed.", "Kết quả thứ nhất không đạt."],
  "right:failed": ["The second result failed.", "Kết quả thứ hai không đạt."],
  "left:incomplete": ["The first result is incomplete.", "Kết quả thứ nhất chưa đủ."],
  "right:incomplete": ["The second result is incomplete.", "Kết quả thứ hai chưa đủ."],
  // So sánh với AI Office
  not_measured: ["Nothing has been measured.", "Chưa đo gì."],
  fewer_pairs: ["Fewer pairs than planned.", "Ít cặp hơn dự định."],
  no_success: ["One side has no successful case.", "Một bên không có ca thành công."],
  higher_tokens_per_success: ["More tokens per success.", "Tốn nhiều token hơn cho mỗi lần thành công."],
  lower_success_rate: ["Lower success rate.", "Tỷ lệ thành công thấp hơn."],
  stop_expansion: ["Do not expand use.", "Không mở rộng phạm vi dùng."],
  no_difference: ["No difference.", "Không khác nhau."],
  workflow_worse: ["At least one workflow is worse.", "Có workflow kém hơn."],
  "history:conflicting_runs": ["The export has conflicting runs.", "Bản xuất có lượt mâu thuẫn."],
  "history:missing_usage": ["The history lacks token usage.", "Lịch sử thiếu số token."],
};
const prefixed: Record<string, Pair> = {
  dependency: ["Dependency {0} is not met.", "Phụ thuộc {0} chưa đạt."],
  evidence: ["Evidence code {0} is not met.", "Mã bằng chứng {0} chưa đạt."],
  capability: ["Capability {0} is not approved.", "Capability {0} chưa được duyệt."],
  evaluation: ["Evaluation case {0} ({1}) is blocked.", "Ca kiểm {0} ({1}) bị chặn."],
};
const general: Pair = ["Not accepted for another reason ({0}).", "Bị từ chối vì lý do khác ({0})."];

export function sentence(locale: Locale, code: string): string {
  const index = locale === "vi" ? 1 : 0;
  if (Object.hasOwn(codeSentences, code)) return codeSentences[code][index];
  const [head, ...rest] = code.split(":");
  const known = rest.length > 0 && Object.hasOwn(prefixed, head);
  const values = known ? (head === "evaluation" ? rest : [rest.join(":")]) : [code];
  return (known ? prefixed[head] : general)[index].replace(/\{(\d)\}/g, (_, i) => values[Number(i)] ?? "");
}
