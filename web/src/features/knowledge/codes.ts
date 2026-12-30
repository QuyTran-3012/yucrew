type Pair = [string, string];

/** Mã từ chối của `knowledge/catalog.py::Code`, của route và của client. */
export const codes: Record<string, Pair> = {
  missing: ["It no longer exists or you may not see it.", "Không còn tồn tại hoặc bạn không được xem."],
  revoked: ["It has been revoked.", "Đã bị thu hồi."],
  stale_digest: ["The text changed since you saw it.", "Nội dung đã đổi từ lúc bạn xem."],
  stale_revision: ["The state changed since you saw it.", "Trạng thái đã đổi từ lúc bạn xem."],
  not_draft: ["This version is no longer a draft.", "Bản này không còn là bản nháp."],
  not_pending: ["This version is not waiting for approval.", "Bản này không đang chờ duyệt."],
  not_approved: ["This version has not been approved.", "Bản này chưa được duyệt."],
  not_owner: ["Only the owner can do this.", "Chỉ chủ dự án làm được việc này."],
  not_measured: [
    "This version is not measured; publishing needs your separate confirmation.",
    "Bản này chưa đo; xuất bản cần bạn xác nhận riêng.",
  ],
  evaluation_not_passed: ["The measurement did not pass.", "Kết quả đo không đạt."],
  index_failed: [
    "The search index could not be built; the previous version is still served.",
    "Không dựng được chỉ mục tìm kiếm; bản trước vẫn đang được phục vụ.",
  ],
  source_exists: ["This source already exists.", "Nguồn này đã tồn tại."],
  version_exists: ["This version number already exists.", "Số bản này đã tồn tại."],
  lesson_not_shareable: ["This lesson cannot be shared.", "Bài học này không thể dùng chung."],
  already_shared: ["This version has already been shared.", "Bản này đã được dùng chung."],
  already_learned: ["This merge has already been learned from.", "Lần merge này đã được học."],
  lease_lost: ["The run lost its hold while working.", "Lượt chạy đã mất quyền giữ việc."],
  owner_required: ["Only the owner can do this.", "Chỉ chủ dự án làm được việc này."],
  idempotency_conflict: [
    "The same request key was used for something else.",
    "Khóa yêu cầu này đã dùng cho việc khác.",
  ],
  invalid_idempotency_key: ["The request key is not valid.", "Khóa yêu cầu không hợp lệ."],
  invalid_request: ["The request is not valid.", "Yêu cầu không hợp lệ."],
  not_found: ["It no longer exists or you may not see it.", "Không còn tồn tại hoặc bạn không được xem."],
  unauthorized: ["Sign in to continue.", "Hãy đăng nhập lại."],
  offline: ["You are offline.", "Bạn đang mất mạng."],
  session_required: ["Sign in to continue.", "Hãy đăng nhập lại."],
  response_lost: ["No answer came back.", "Chưa nhận được phản hồi."],
};

export function codeSentence(locale: "en" | "vi", code: string) {
  const known = Object.hasOwn(codes, code) ? codes[code] : undefined;
  if (known) return known[locale === "vi" ? 1 : 0];
  return locale === "vi" ? `Bị từ chối vì lý do khác (${code}).` : `Refused for another reason (${code}).`;
}

export const eventNames: Record<string, Pair> = {
  "knowledge.lessons_proposed": [
    "Lessons after a merge: {proposed} proposed, {repeated} repeated, {held} held, {revoked} already revoked, {omitted} left out.",
    "Bài học sau merge: {proposed} đề xuất mới, {repeated} trùng, {held} bị giữ, {revoked} đã thu hồi trước đó, {omitted} bị loại.",
  ],
  "knowledge.draft": ["A new draft was saved.", "Đã lưu một bản nháp mới."],
  "knowledge.submit": ["A version was submitted for approval.", "Đã gửi một bản đi duyệt."],
  "knowledge.approve": ["A version was approved.", "Đã duyệt một bản."],
  "knowledge.publish": ["A version was published.", "Đã xuất bản một bản."],
  "knowledge.share": ["A lesson was copied for all projects.", "Đã sao một bài học để dùng chung."],
  "knowledge.revoke_version": ["A version was revoked.", "Đã thu hồi một bản."],
  "knowledge.revoke_source": ["A source was revoked.", "Đã thu hồi một nguồn."],
};

export function eventSentence(locale: "en" | "vi", type: string, payload: Record<string, unknown>) {
  const known = Object.hasOwn(eventNames, type) ? eventNames[type] : undefined;
  if (!known) return locale === "vi" ? `Sự kiện khác (${type}).` : `Another event (${type}).`;
  const text = known[locale === "vi" ? 1 : 0].replace(/\{(\w+)\}/g, (_, key: string) =>
    typeof payload[key] === "number" ? String(payload[key]) : "—",
  );
  if (type !== "knowledge.lessons_proposed" || payload.repositoryRead !== false) return text;
  return `${text} ${locale === "vi" ? "Không đọc được repository." : "The repository could not be read."}`;
}
